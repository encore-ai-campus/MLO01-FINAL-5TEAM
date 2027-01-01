"""Unit tests and real Git history tests. No Jenkins or cluster required."""

import contextlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import detect_changes as detector


RULES = detector.load_rules()
K8S = detector.K8S


class SelectionTests(unittest.TestCase):
    def select(self, *paths):
        result = detector.plan(paths, RULES)
        self.assertFalse(result["review_required"], result["unmapped"])
        return result

    def test_llm_questions_check_only(self):
        files = ("verification/llm-questions/check.py", "verification/llm-questions/model_selection.json",
                 "verification/llm-questions/final_evaluation.json", "verification/llm-questions/training.json")
        for path in files:
            result = self.select(path)
            self.assertEqual(result["ci"]["checks"], ["llm-questions"])
            self.assertFalse(result["ci"]["builds"])
            self.assertFalse(any(result["cd_candidates"].values()))
        mixed = self.select(*files, "web/store/views.py")
        self.assertEqual(mixed["ci"]["builds"], {"frontend": "web"})
        self.assertIn("llm-questions", mixed["ci"]["checks"])
        unknown = detector.plan(["verification/llm-questions/new.json"], RULES)
        self.assertTrue(unknown["review_required"])
        self.assertFalse(any(unknown["cd_candidates"].values()))

    def test_coupon_simulation_builds_nothing(self):
        result = self.select("verification/coupon-bandit/simulation.py", "verification/coupon-bandit/results/policies.csv")
        self.assertEqual(result["ci"]["checks"], ["coupon-bandit"])
        self.assertFalse(result["ci"]["builds"])
        self.assertFalse(any(result["cd_candidates"].values()))

    def test_llm_questions_validate_files(self):
        import checks

        with patch.object(checks, "python"), patch.object(
            checks, "validate_llm_questions", wraps=checks.validate_llm_questions
        ) as validate:
            checks.run_suites({"llm-questions"}, gitops=True)
            validate.assert_called_once_with()
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            script = folder / "check.py"
            script.write_text("raise RuntimeError('must not run')", encoding="utf8")
            with self.assertRaises(FileNotFoundError):
                checks.validate_llm_questions(folder)
            data = folder / "model_selection.json"
            source = Path("verification/llm-questions/model_selection.json")
            rows = json.loads(source.read_text(encoding="utf8"))["questions"]
            follow = next(row for row in rows if row["kind"] == "follow_up")
            for broken in ([], rows + rows[:1], [dict(rows[0], human_checked=False)],
                           [dict(rows[0], kind="bad")], [dict(follow, previous_question="")]):
                data.write_text(json.dumps({"questions": broken}), encoding="utf8")
                with self.assertRaises(ValueError):
                    checks.validate_llm_questions(folder)
            data.write_bytes(source.read_bytes())
            with self.assertRaises(FileNotFoundError):
                checks.validate_llm_questions(folder)
            for name in ("final_evaluation.json", "training.json"):
                shutil.copyfile(source.parent / name, folder / name)
            checks.validate_llm_questions(folder)
            script.write_text("if :", encoding="utf8")
            with self.assertRaises(SyntaxError):
                checks.validate_llm_questions(folder)

    def test_question_sets_stay_separate(self):
        import checks

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name in ("check.py", "model_selection.json", "final_evaluation.json", "training.json"):
                shutil.copyfile(checks.QUESTIONS / name, folder / name)
            training = folder / "training.json"
            data = json.loads(training.read_text(encoding="utf8"))
            row = data["questions"][0]
            row["human_checked"] = False
            training.write_text(json.dumps(data), encoding="utf8")
            checks.validate_llm_questions(folder)
            selected = json.loads((folder / "model_selection.json").read_text(encoding="utf8"))["questions"][0]
            for field, value in (("id", selected["id"]), ("question", " ".join(selected["question"])),
                                 ("expected", {"intent": "situation"}), ("kind", "compare")):
                with patch.dict(row, {field: value}):
                    training.write_text(json.dumps(data), encoding="utf8")
                    self.assertRaises(ValueError, checks.validate_llm_questions, folder)
            data["questions"].pop()
            training.write_text(json.dumps(data), encoding="utf8")
            with self.assertRaisesRegex(ValueError, "counts"):
                checks.validate_llm_questions(folder)

    def test_evaluation_requires_review_and_correct_purpose(self):
        import checks

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name in ("check.py", "model_selection.json", "final_evaluation.json"):
                shutil.copyfile(checks.QUESTIONS / name, folder / name)
            with self.assertRaises(FileNotFoundError):
                checks.validate_llm_questions(folder)
            final = folder / "final_evaluation.json"
            data = json.loads(final.read_text(encoding="utf8"))
            data["questions"][0]["human_checked"] = False
            final.write_text(json.dumps(data), encoding="utf8")
            with self.assertRaisesRegex(ValueError, "Unchecked"):
                checks.validate_llm_questions(folder)
            data["purpose"] = "training"
            final.write_text(json.dumps(data), encoding="utf8")
            with self.assertRaisesRegex(ValueError, "Unexpected LLM question file"):
                checks.validate_llm_questions(folder)

    def test_coupon_suite_runs_only_when_selected(self):
        import checks

        folder = Path("verification/coupon-bandit")
        mixed = self.select((folder / "simulation.py").as_posix(), "web/store/views.py")
        self.assertEqual(mixed["ci"]["builds"], {"frontend": "web"})
        self.assertIn("coupon-bandit", mixed["ci"]["checks"])
        with patch.object(checks, "python") as invoke, patch.object(checks, "require_file", side_effect=lambda p: p):
            checks.run_suites(set(), gitops=True)
            self.assertFalse(any(folder in c.args for c in invoke.call_args_list))
            checks.run_suites({"coupon-bandit"}, gitops=True)
            invoke.assert_any_call("-m", "unittest", "discover", "-s", folder, "-p", "test_simulation.py")
            self.assertEqual(sum("numpy==2.3.5" in c.args for c in invoke.call_args_list), 1)

    def test_replay_grant_changes_run_policy_tests_without_images(self):
        import checks

        modules = ("airflow_replay", "replay_grants")
        for name in modules:
            for path in (f"infra/test/{name}_test.py", f"infra/srcs/support/rustfs/{name}.py"):
                with self.subTest(path=path):
                    result = self.select(path)
                    self.assertIn("replay-policy", result["ci"]["checks"])
                    self.assertFalse(result["ci"]["builds"])
                    self.assertFalse(any(result["cd_candidates"].values()))
        with patch.object(checks, "python") as invoke, patch.object(checks, "service_suites"):
            checks.run_suites({"replay-policy"}, core=True)
        for module in ("replay_policy_prepare", *modules):
            invoke.assert_any_call("-m", "unittest", f"infra.test.{module}_test")

    def test_replay_policy_checks(self):
        import checks

        test = "infra/test/replay_policy_prepare_test.py"
        result = self.select(test)
        self.assertEqual(result["ci"]["checks"], ["replay-policy"])
        self.assertFalse(result["ci"]["builds"])
        self.assertFalse(any(result["cd_candidates"].values()))
        with patch.object(checks, "python") as invoke:
            checks.run_suites(set(result["ci"]["checks"]))
        invoke.assert_any_call("-m", "unittest", "infra.test.replay_policy_prepare_test")

        for source in (K8S + "replay/start.py", "infra/srcs/support/rustfs/fallback_read_policy.py"):
            self.assertIn("replay-policy", self.select(source)["ci"]["checks"])
        web = "web/store/catalog_history.py"
        self.assertEqual(self.select(test, web)["cd_candidates"], self.select(web)["cd_candidates"])
        unknown = detector.plan([test, web, "infra/test/unregistered_test.py"], RULES)
        self.assertTrue(unknown["review_required"])
        self.assertFalse(any(unknown["cd_candidates"].values()))

    def test_docs_only(self):
        result = self.select("README.md", "infra/docs/운영.md", "docs/images/map.png",
                             "web/README.md", "data-pipeline/docs/sample.txt")
        self.assertEqual(result["files"], result["ignored"])
        self.assertFalse(any(result["ci"].values()))
        self.assertFalse(any(result["cd_candidates"].values()))

    def test_release_tools_only_select_checks(self):
        for path, group in (
            (K8S + "ci-cd/argocd/config-review/Jenkinsfile", "argocd"),
            (K8S + "ci-cd/argocd/container-policy.json", "argocd"),
            (K8S + "ci-cd/argocd/runtime-sources/redis-saved-restart-211-3c0737ca8f39/partitioned_restart.py.txt", "argocd"),
            (K8S + "ci-cd/argocd/runtime-sources/redis-saved-restart-211-3c0737ca8f39/verify-saved-restart.py.txt", "argocd"),
            ("infra/srcs/support/stream-release/compose.yaml", "data-pipeline"),
            ("infra/srcs/support/stream-release/verify_resume.py", "data-pipeline"),
        ):
            with self.subTest(path=path):
                result = self.select(path)
                self.assertEqual(result["ci"]["checks"], [group])
                self.assertFalse(result["ci"]["builds"])
                self.assertFalse(any(result["cd_candidates"].values()))

        result = self.select("web/Dockerfile", "infra/srcs/support/stream-release/verify_resume.py")
        self.assertEqual(result["ci"]["builds"], {"frontend": "web"})
        unknown = detector.plan(["infra/srcs/support/stream-release/unknown.py"], RULES)
        self.assertTrue(unknown["review_required"])
        self.assertFalse(any(unknown["cd_candidates"].values()))

    def test_operational_checks_do_not_create_images(self):
        result = self.select(".gitignore", "mlops/checks/check_airflow.py",
                             "mlops/checks/test_replay_dag.py", "data-pipeline/data09/test_collector.py",
                             "data-pipeline/scripts/feedback_backup/export_runtime.py",
                             K8S + "ci-cd/argocd/deploy-image.sh")
        self.assertEqual(result["ci"]["checks"], ["airflow", "argocd", "data-pipeline", "day-close"])
        self.assertFalse(result["ci"]["builds"])
        self.assertFalse(any(result["cd_candidates"].values()))

    def test_frontend_build_once_and_share(self):
        result = self.select("web/templates/store_home.html", "web/store/views.py",
                             "web/static/storefront.js", "web/Dockerfile")
        self.assertEqual(result["ci"]["checks"], ["frontend"])
        self.assertEqual(result["ci"]["builds"], {"frontend": "web"})
        self.assertEqual(result["cd_candidates"]["images"], {"web": ["frontend", "cart-worker"]})

    def test_dedicated_worker(self):
        for name in ("conversion_request_worker.py", "Dockerfile.worker"):
            plan = self.select("web/recommendation_api/" + name)
            self.assertEqual(plan["ci"]["builds"], {"conversion-worker": "conversion-worker"})
            self.assertEqual(plan["cd_candidates"]["images"], {"conversion-worker": ["conversion-request-worker"]})
        self.assertFalse(self.select("web/recommendation_api/test_conversion_request_worker.py")["ci"]["builds"])

    def test_api_nested_in_web(self):
        result = self.select("web/recommendation_api/main.py")
        self.assertEqual(result["ci"]["checks"], ["backend"])
        self.assertEqual(result["ci"]["builds"], {"backend": "api"})
        self.assertEqual(result["cd_candidates"]["images"], {"api": ["backend"]})

    def test_model_build_context_and_pinned_inputs(self):
        for file in ("inference.py", "serving_selection.py", "exploration.py"):
            with self.subTest(file=file):
                result = self.select("ml/rec_model/" + file)
                self.assertEqual(result["ci"]["builds"], {"backend": "api", "ml": "ml-train"})
                self.assertEqual(result["cd_candidates"]["images"],
                                 {"api": ["backend"], "ml-train": ["airflow-worker-release"]})
        result = self.select("ml/rec_model/price_policy.py", "ml/conversion_model/storage.py")
        self.assertIn("backend", result["ci"]["checks"])
        self.assertEqual(result["ci"]["builds"], {"ml": "ml-train"})

    def test_new_training_module_and_daily_task_stay_separate(self):
        result = self.select("mlops/new_training_input.py")
        self.assertEqual(result["ci"]["builds"], {"ml": "ml-train"})
        self.assertEqual(result["cd_candidates"]["images"], {"ml-train": ["airflow-worker-release"]})
        self.assertEqual(self.select("mlops/replay_daily.py")["ci"]["builds"], {"airflow-task": "airflow-task"})
        self.assertFalse(self.select("mlops/test_training_input.py")["ci"]["builds"])
        self.assertTrue(detector.plan(["mlops/unregistered/module.py"], RULES)["review_required"])

    def test_training_changes_only_release_the_task_image(self):
        for path in ("ml/rec_model/ranking_training.py", "ml/rec_model/handoff_training.py",
                     "ml/conversion_model/models/lightgbm/training/fit.py",
                     "ml/conversion_model/requirements-training.txt",
                     "ml/retraining/recommendation_worker.py", "ml/retraining/conversion_worker.py",
                     "ml/retraining/recommendation_stages.py", "mlops/replay_training.py",
                     "mlops/deploy/airflow/Dockerfile", "mlops/deploy/airflow/Dockerfile.dockerignore"):
            with self.subTest(path=path):
                result = self.select(path)
                self.assertEqual(result["ci"]["builds"], {"ml": "ml-train"})
                self.assertEqual(result["cd_candidates"], {
                    "images": {"ml-train": ["airflow-worker-release"]}, "manifests": []})

    def test_mixed_training_and_api_change_keeps_control_unchanged(self):
        result = self.select("ml/rec_model/ranking_training.py", "ml/rec_model/inference.py")
        self.assertEqual(result["ci"]["builds"], {"backend": "api", "ml": "ml-train"})
        self.assertEqual(result["ci"]["checks"], ["backend", "ml"])

    def test_dag_config_only_validates_manifest(self):
        result = self.select(K8S + "airflow/dags/common_model_retraining.py")
        self.assertEqual(result["ci"], {"checks": ["airflow"], "builds": {},
                                        "validate_manifests": ["airflow"]})

    def test_live_decision_consumer_only(self):
        live = "data-pipeline/data06/live_decision.py"
        recovery = "data-pipeline/data06/live_recovery.py"
        for paths in ((live,), (recovery,), (live, recovery), (live, "data-pipeline/tests/test_live_recovery.py")):
            with self.subTest(paths=paths):
                self.assertEqual(self.select(*paths)["ci"]["builds"], {"redis-consumer": "data06"})
        for shared in ("spark_decision.py", "Dockerfile", "verify_image_runtime.py", "refined.py"):
            builds = self.select(live, recovery, "data-pipeline/data06/" + shared)["ci"]["builds"]
            self.assertTrue({"redis-consumer", "spark", "day-close"} <= set(builds), shared)

    def test_shared_features(self):
        result = self.select("libs/features/recommendation_interest.py")
        self.assertEqual(result["ci"]["checks"], ["backend", "day-close", "ml", "redis-consumer", "spark"])
        self.assertEqual(set(result["ci"]["builds"]), {"day-close", "ml", "redis-consumer", "spark"})

    def test_retraining_export_scope(self):
        for name in ("prepare_retraining", "export_retraining", "collect_retraining", "retraining_boundary",
                     "split_retraining"):
            result = self.select(f"data-pipeline/data06/{name}.py")
            self.assertEqual(result["ci"]["builds"], {"ml": "ml-train"})
        for name in ("verify_retraining_export", "test_retraining_boundaries", "test_retraining_sources",
                     "test_retraining_collection", "test_retraining_publisher", "test_retraining_pair"):
            result = self.select(f"data-pipeline/tests/retraining/{name}.py")
            self.assertIn("ml", result["ci"]["checks"])
            self.assertFalse(result["ci"]["builds"])

    def test_data06_build_inputs(self):
        result = self.select("data-pipeline/data06/online_features/interest.py")
        self.assertEqual(set(result["ci"]["builds"]), {"backend", "day-close", "redis-consumer", "spark"})
        self.assertEqual(result["cd_candidates"]["images"]["spark-stream"], ["spark", "delta"])
        result = self.select("data-pipeline/data06/redis_connection.py")
        self.assertIn("ml", result["ci"]["builds"])

    def test_tests_and_pipeline_checks_do_not_publish(self):
        result = self.select("web/store/test_accounts.py", "web/tests/cart.test.cjs",
                             "web/recommendation_api/test_screen_state.py",
                             "ml/rec_model/tests/test_training.py",
                             K8S + "ci-cd/dispatcher/services.yaml", K8S + "ci-cd/frontend/Jenkinsfile")
        self.assertEqual(result["ci"]["checks"], ["backend", "dispatcher", "frontend", "ml"])
        self.assertFalse(result["ci"]["builds"])
        self.assertFalse(any(result["cd_candidates"].values()))

    def test_collectors_only_change_the_consumer_image(self):
        for path in (
            K8S + "prometheus/redis_lag.py", "data-pipeline/data09/exploration_collector.py",
            "data-pipeline/data09/bandit_counts.py", "data-pipeline/data09/recommendation_metrics.py",
        ):
            with self.subTest(path=path):
                result = self.select(path)
                self.assertEqual(result["ci"]["builds"], {"redis-consumer": "data06"})
                self.assertEqual(result["cd_candidates"]["images"], {"data06": ["redis-consumer", "replay"]})
        test = self.select("infra/test/redis_lag_test.py")
        self.assertEqual(test["ci"]["checks"], ["monitoring"])
        self.assertFalse(test["ci"]["builds"])
        manifest = self.select(K8S + "prometheus/components.yaml")
        self.assertEqual(manifest["ci"]["validate_manifests"], ["monitoring"])

    def test_cloud_overlays_only_select_infrastructure_checks(self):
        for name in (
            "frontend/kustomization.yaml",
            "frontend/proxy.yaml",
            "frontend/service-nodeport.yaml",
            "live-decision.yaml",
            "live-redis-consumer.yaml",
            "prometheus-storage.yaml",
        ):
            with self.subTest(name=name):
                result = self.select(K8S + "overlays/cloud/" + name)
                self.assertEqual(result["ci"]["checks"], ["infrastructure"])
                self.assertFalse(result["ci"]["builds"])
                self.assertFalse(result["ci"]["validate_manifests"])
                self.assertFalse(any(result["cd_candidates"].values()))

    def test_unknown_cloud_overlay_still_requires_review(self):
        unknown = K8S + "overlays/cloud/frontend/new.yaml"
        result = detector.plan([unknown, "web/store/cart.py"], RULES)
        self.assertEqual(result["unmapped"], [unknown])
        self.assertTrue(result["review_required"])
        self.assertFalse(any(result["cd_candidates"].values()))

    def test_prometheus_alerts_and_purchase_are_check_only(self):
        files = {
            "data-alerts": ("components.yaml", "kustomization.yaml", "dispatch.py", "submit.py",
                            "alert_policy.py", "drift_monitor.py", "quality_summary.py",
                            "alert-policy.local.json", "local-limits.json", "required_event_checks.txt"),
            "purchase": ("components.yaml", "kustomization.yaml", "exporter.py"),
        }
        for folder, names in files.items():
            for name in names:
                with self.subTest(folder=folder, name=name):
                    result = self.select(K8S + f"prometheus/{folder}/{name}")
                    self.assertEqual(result["ci"]["checks"], ["monitoring"])
                    self.assertFalse(result["ci"]["builds"])
                    self.assertFalse(any(result["cd_candidates"].values()))

    def test_monitoring_input_does_not_expand_or_block_web_release(self):
        web = "web/store/cart.py"
        result = self.select(web, K8S + "prometheus/data-alerts/dispatch.py",
                             K8S + "prometheus/purchase/components.yaml")
        self.assertEqual(result["ci"]["checks"], ["frontend", "monitoring"])
        self.assertEqual(result["ci"]["builds"], {"frontend": "web"})
        self.assertEqual(result["cd_candidates"], self.select(web)["cd_candidates"])

    def test_unknown_prometheus_input_still_blocks_release(self):
        unknown = K8S + "prometheus/purchase/unreviewed.py"
        result = detector.plan(["web/store/cart.py", unknown], RULES)
        self.assertEqual(result["unmapped"], [unknown])
        self.assertTrue(result["review_required"])
        self.assertFalse(any(result["cd_candidates"].values()))

    def test_config_change_does_not_rebuild_service_images(self):
        code = self.select(K8S + 'ci-cd/config/check.py', K8S + 'ci-cd/config/contracts.yaml',
                           K8S + 'ci-cd/argocd/airflow_release.py')
        self.assertEqual(code['ci']['checks'], ['argocd', 'configuration'])
        self.assertFalse(code['ci']['builds'])
        self.assertFalse(any(code['cd_candidates'].values()))
        config = self.select(K8S + 'onprem/pipeline-config.yaml', K8S + 'onprem/redis-consumer-run.yaml')
        self.assertEqual(config['ci']['checks'], ['configuration'])
        self.assertFalse(config['ci']['builds'])
        self.assertEqual(config['cd_candidates']['manifests'], ['onprem'])

    def test_deployment_env_change_needs_no_build(self):
        result = self.select(K8S + "frontend/deployment.yaml", K8S + "backend/deployment.yaml")
        self.assertEqual(result["ci"]["validate_manifests"], ["backend", "frontend"])
        self.assertFalse(result["ci"]["builds"])
        self.assertEqual(result["cd_candidates"], {"images": {}, "manifests": ["backend", "frontend"]})

    def test_yaml_and_gateway_config_only(self):
        result = self.select(K8S + "conversion-request-worker/deployment.yaml",
                             K8S + "frontend/nginx-config.yaml", K8S + "grafana/dashboards/aws.json",
                             K8S + "airflow/dags/replay_automation.py", K8S + "cloudflared/deployment.yaml")
        targets = ["airflow", "cloudflared", "conversion-request-worker", "frontend", "monitoring"]
        self.assertEqual(result["ci"]["validate_manifests"], targets)
        self.assertEqual(result["cd_candidates"]["manifests"], targets)
        self.assertEqual(result["ci"]["checks"], ["airflow", "frontend"])
        self.assertFalse(result["ci"]["builds"])

    def test_operator_manifests_and_boundary_tools_are_not_image_inputs(self):
        result = self.select(K8S + "spark-operator/streaming/decision.yaml",
                             K8S + "spark-operator/test/pi.yaml", "infra/test/spark_operator_test.py",
                             K8S + "day-close/boundary_runner.py", "infra/test/day_close_boundary_test.py")
        self.assertEqual(result["ci"]["checks"], ["day-close", "spark-operator"])
        self.assertEqual(result["ci"]["validate_manifests"], ["spark-decision"])
        self.assertFalse(result["ci"]["builds"])

    def test_service_specific_images(self):
        for path, image in [
            ("data-pipeline/data09/run.py", "daily-batch"),
            ("data-pipeline/data09/boundary_coverage.py", "daily-batch"),
            ("data-pipeline/data09/boundary_evidence.py", "daily-batch"),
            ("data-pipeline/data09/boundary_publish.py", "daily-batch"),
            ("data-pipeline/data09/online_commit.py", "daily-batch"),
            (K8S + "airflow/Dockerfile.task", "airflow-task"),
            ("mlops/replay_daily.py", "airflow-task"),
            ("data-pipeline/data09/fallback_popularity.py", "daily-batch"),
            (K8S + "airflow/Dockerfile.control", "airflow-control"),
            (K8S + "overlays/spark-nov-full/decision.patch", "spark-decision"),
            ("mlops/deploy/mlflow/Dockerfile", "mlflow"),
            (K8S + "ci-cd/ml/Dockerfile", "ml-train"),
        ]:
            with self.subTest(path=path):
                self.assertEqual(list(self.select(path)["ci"]["builds"].values()), [image])

    def test_downstream_images_follow_actual_parent_stages(self):
        delta = self.select(K8S + "delta/Dockerfile")
        self.assertEqual(set(delta["ci"]["builds"]), {"spark", "day-close"})
        for path in ("mlops/retraining_dag.py", "ml/retraining/airflow_tasks.py"):
            self.assertEqual(set(self.select(path)["ci"]["builds"]), {"ml", "airflow"})
        for path in ("ml/retraining/steps.py",
                     "ml/retraining/targets.json", "infra/srcs/support/compatibility/airflow/requirements.txt"):
            self.assertEqual(set(self.select(path)["ci"]["builds"]), {"ml", "airflow", "airflow-task"})
        legacy = self.select(K8S + "delta/table-paths.patch", K8S + "airflow/Dockerfile")
        self.assertFalse(legacy["ci"]["builds"])

    def test_unknown_code_expands_ci_but_never_authorizes_deployment(self):
        result = detector.plan(["web/storefront-new/core.py", "web/static/foo.css"], RULES)
        self.assertEqual(result["unmapped"], ["web/storefront-new/core.py"])
        self.assertTrue(result["review_required"])
        self.assertEqual(set(result["ci"]["builds"]), set(RULES["pipelines"]))
        self.assertFalse(any(result["cd_candidates"].values()))


class HistoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.git("init", "-q")
        self.original = "web/templates/한글 상품.html"
        self.write(self.original)
        self.write("ml/retraining/steps.py")
        self.commit()

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
             "-c", "commit.gpgsign=false", *args], cwd=self.repo, stderr=subprocess.PIPE,
        )

    def write(self, name):
        file = self.repo / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(name, encoding="utf-8")

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "fixture")

    def test_no_baseline_and_repeated_head(self):
        first = detector.detect(self.repo, None, "HEAD", RULES)
        self.assertTrue(first["review_required"])
        self.assertEqual(set(first["ci"]["builds"]), set(RULES["pipelines"]))
        self.assertFalse(any(first["cd_candidates"].values()))
        repeat = detector.detect(self.repo, first["head"], "HEAD", RULES)
        self.assertEqual(repeat["files"], [])
        self.assertFalse(any(repeat["ci"].values()))

    def test_multi_commit_move_delete_and_uncommitted_files(self):
        new = "web/recommendation_api/item.py"
        (self.repo / new).parent.mkdir()
        (self.repo / self.original).rename(self.repo / new)
        self.commit()
        (self.repo / "ml/retraining/steps.py").unlink()
        self.commit()
        self.write("unexpected.py")
        result = detector.detect(self.repo, "HEAD~2", "HEAD", RULES)
        self.assertEqual(set(result["files"]), {self.original, new, "ml/retraining/steps.py"})
        self.assertEqual(set(result["ci"]["builds"]), {"frontend", "backend", "ml", "airflow", "airflow-task"})
        self.assertEqual(result["head"], self.git("rev-parse", "HEAD").decode().strip())
        self.assertFalse(result["review_required"])

    def test_bad_base_is_an_error_not_an_empty_diff(self):
        with self.assertRaises(subprocess.CalledProcessError):
            detector.detect(self.repo, "no-such-revision", "HEAD", RULES)

    def test_cli_outputs_machine_readable_plan(self):
        self.write("web/store/views.py")
        self.commit()
        with patch.object(sys, "argv", ["detect_changes.py", "--repo", str(self.repo), "--base", "HEAD^"]):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                detector.main()
        self.assertEqual(json.loads(output.getvalue())["ci"]["builds"], {"frontend": "web"})


if __name__ == "__main__":
    unittest.main()
