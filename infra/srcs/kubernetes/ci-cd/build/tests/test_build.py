"""Build graph, local-only execution, and dispatcher contract checks."""
import json
import runpy
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build_selected as builder
from detect_changes import load_rules, plan


SHA = "fedcba98" * 5
RULES = load_rules()
K8S = builder.HERE.parents[1]


def selection(*paths):
    return {"head": SHA, **plan(paths, RULES)}


class BuildSelectionTests(unittest.TestCase):
    def test_selected_jobs_share_a_single_commit(self):
        changes = selection("web/store/views.py", "web/recommendation_api/main.py", "web/templates/item.html")
        with patch.object(builder, "git", side_effect=[b"", SHA.encode()]):
            command = builder.selected_command(changes, build=True)
        self.assertEqual(command[2:], ["build", SHA, "backend", "frontend"])

    def test_no_build_on_config_docs_or_tests(self):
        for path in ("docs/setup.md", "infra/srcs/kubernetes/frontend/deployment.yaml",
                     "web/store/test_item.py", "infra/srcs/kubernetes/ci-cd/build/build.sh"):
            self.assertEqual(builder.selected_command(selection(path), build=True), [])

    def test_uncertain_diff_is_preview_only(self):
        for change in (selection("unclassified/main.py"), {"head": SHA, **plan([], RULES, bootstrap=True)}):
            self.assertEqual(builder.selected_command(change, build=False)[2:],
                             ["print", SHA, *sorted(RULES["pipelines"])])
            with self.assertRaisesRegex(ValueError, "Review"):
                builder.selected_command(change, build=True)

    def test_reject_dirty_or_moved_checkout(self):
        for answers in ([b" M web/store/views.py"], [b"", b"0" * 40]):
            with patch.object(builder, "git", side_effect=answers), self.assertRaises(ValueError):
                builder.selected_command(selection("web/store/views.py"), build=True)

    def test_arguments_cannot_enable_push_or_build_internal_targets(self):
        prefix = builder.selected_command(selection("web/store/views.py"), build=False)[:2]
        for args in (["push", SHA, "backend"], ["print", SHA, "--push"], ["print", SHA, "ml-base"],
                     ["print", SHA[:7], "frontend"], ["print", "z" * 40, "frontend"]):
            result = subprocess.run(prefix + args, cwd=builder.ROOT, capture_output=True)
            self.assertEqual(result.returncode, 2, args)

    def test_build_script_is_the_only_entrypoint_in_existing_jobs(self):
        for script, job in (("frontend/browser/run.sh", "frontend"),
                            ("backend/build-and-check-image.sh", "backend"), ("dispatcher/build-image.sh", r'"\$target"')):
            content = (builder.HERE.parent / script).read_text(encoding="utf-8")
            self.assertRegex(content, r'build/build.sh"?' + r' build "[^"]+" ' + job)
            self.assertNotIn("docker build --platform", content)
        for job in ("frontend", "backend", "ml"):
            entry = (builder.HERE.parent / job / "Jenkinsfile").read_text(encoding="utf8")
            self.assertIn("dispatcher/build-image.sh " + job, entry)
        compose = (builder.HERE.parent / "frontend/browser/compose.yaml").read_text()
        self.assertIn("pull_policy: never", compose)
        self.assertIn("STOREFRONT_TEST_IMAGE", compose)

    def test_chat_image_inputs_select_consumers(self):
        dockerfile = builder.ROOT / "web/recommendation_api/Dockerfile.chat"
        sources = [src for line in dockerfile.read_text(encoding="utf8").splitlines()
                   if line.startswith("COPY ") for src in line.split()[1:-1]]
        self.assertIn("web/preview323/chat_route.py", sources)
        changed = [f"infra/srcs/kubernetes/ci-cd/{path}" for path in (
            "backend/check-image-http.py", "backend/run-tests.sh", "build/docker-bake.hcl",
            "build/tests/test_build.py", "dispatcher/services.yaml")]
        self.assertEqual(selection(*changed)["ci"]["builds"], {"backend": "api"})
        daily = selection("web/preview323/test_daily323.py")["ci"]
        self.assertIn("backend", daily["checks"])
        self.assertFalse(daily["builds"])
        for pattern in sources + ["web/recommendation_api/Dockerfile.chat",
                                  "web/recommendation_api/Dockerfile.chat.dockerignore"]:
            paths = list(builder.ROOT.glob(pattern))
            self.assertTrue(paths, pattern)
            for path in paths:
                name = path.relative_to(builder.ROOT).as_posix()
                self.assertIn("backend", selection(name)["ci"]["builds"], name)
        self.assertIn("frontend", selection("web/preview323/web_auth323.py")["ci"]["builds"])
        self.assertNotIn("backend", selection("web/preview323/prepare.py")["ci"]["builds"])

    def test_local_named_context_copies_select_consumers(self):
        # Only local Bake contexts. team_model is a pinned Git stage, not a checkout input.
        api = builder.ROOT / "web/recommendation_api/Dockerfile"
        for dockerfile, context, root, job in (
            (api, "recommendation_model", "ml/rec_model", "backend"),
            (api, "feature_reader", "data-pipeline/data06", "backend"),
            (K8S / "day-close/Dockerfile", "team-dev", ".", "day-close"),
        ):
            self.assert_context_inputs(dockerfile, context, root, job)

    def assert_context_inputs(self, dockerfile, context, root, job):
        lines = dockerfile.read_text(encoding="utf8").splitlines()
        sources = [src for line in lines if line.startswith(f"COPY --from={context} ")
                   for src in line.split()[2:-1]]
        self.assertTrue(sources, context)
        for src in sources:
            path = builder.ROOT / root / src.lstrip("/")
            self.assertTrue(path.exists(), src)
            for item in sorted(path.rglob("*.py")) if path.is_dir() else [path]:
                rel = item.relative_to(builder.ROOT).as_posix()
                if item.name.startswith("test_") or "tests" in item.relative_to(builder.ROOT).parts:
                    continue
                with self.subTest(job=job, path=rel):
                    result = selection(rel)
                    self.assertFalse(result["review_required"])
                    self.assertIn(job, result["ci"]["builds"])

    def test_control_copy_inputs_and_change_rules_are_in_sync(self):
        root = K8S / "airflow"
        content = (root / "Dockerfile.control").read_text(encoding="utf8")
        allowed = (root / "Dockerfile.control.dockerignore").read_text(encoding="utf8").splitlines()
        self.assertEqual(allowed[0], "**")
        files = {line[1:] for line in allowed if line.startswith("!") and not line.endswith("/")}
        copied = {path for line in content.splitlines() if line.startswith("COPY ")
                  for path in line.split()[1:-1]}
        self.assertIn("FROM airflow_runtime", content)
        self.assertIn("mlops/retraining_dag.py", copied)
        self.assertEqual(files, copied)
        self.assertEqual(copied, {s for s in RULES["pipelines"]["airflow"]["shared"] if not s.endswith("/")})
        for source in copied:
            with self.subTest(source=source):
                self.assertTrue((builder.ROOT / source).is_file())
                self.assertTrue({"ml", "airflow"}.issubset(selection(source)["ci"]["builds"]))
        self.assertFalse(any(s.startswith(("ml/rec_model/", "ml/conversion_model/")) for s in copied))

    def test_daily_control_image_tracks_its_own_allowlist(self):
        root = K8S / "airflow"
        content = (root / "Dockerfile.task").read_text(encoding="utf8")
        rows = (root / "Dockerfile.task.dockerignore").read_text(encoding="utf8").splitlines()
        allowed = {line[1:] for line in rows if line.startswith("!") and not line.endswith("/")}
        copied = {src for line in content.splitlines() if line.startswith("COPY ")
                  for src in line.split()[1:-1]}
        self.assertEqual(rows[0], "**")
        self.assertEqual(allowed, copied)
        self.assertIn("mlops/replay_daily.py", copied)
        self.assertNotIn("mlops/replay_training.py", copied)
        self.assertIn("mlops/replay_daily.py", (builder.ROOT / "mlops/deploy/airflow/Dockerfile.dockerignore")
                      .read_text(encoding="utf8").splitlines())
        for path in copied:
            self.assertTrue((builder.ROOT / path).is_file())
            self.assertIn("airflow-task", selection(path)["ci"]["builds"])
        self.assertFalse(any(path.startswith(("ml/rec_model/", "ml/conversion_model/")) for path in copied))

    def test_shared_quality_contract_drives_both_builds(self):
        checker = runpy.run_path(str(builder.ROOT / "ml/retraining/parquet_quality.py"))
        directory = builder.ROOT / "mlops/deploy/airflow"
        dockerfile = (directory / "Dockerfile").read_text(encoding="utf-8")
        included = (directory / "Dockerfile.dockerignore").read_text(encoding="utf-8").splitlines()
        for name in checker["CHECKER_FILES"]:
            source = "data-pipeline/" + name
            with self.subTest(source=source):
                self.assertIn(source, dockerfile.split())
                self.assertIn("!" + source, included)
                result = selection(source)
                self.assertFalse(result["review_required"])
                jobs = {"airflow", "ml", "day-close"}
                if name.startswith("data06/"):
                    jobs.update({"redis-consumer", "spark"})
                self.assertEqual(set(result["ci"]["builds"]), jobs)

    def test_data_helpers_are_packaged_in_the_correct_stage(self):
        dockerfile = (builder.ROOT / "data-pipeline/data06/Dockerfile").read_text()
        runtime, consumer = dockerfile.split("FROM data_runtime AS consumer")
        self.assertIn("feedback_storage.py", runtime)
        for path in ("exploration_collector.py", "recommendation_metrics.py", "bandit_counts.py", "redis_lag.py"):
            self.assertIn(path, consumer)
            self.assertNotIn(path, runtime)
        self.assertNotIn("table-paths.patch", (K8S / "delta/Dockerfile").read_text())


@unittest.skipUnless(shutil.which("docker"), "Docker Buildx required for --print")
class BakeTests(unittest.TestCase):
    @staticmethod
    def bake(*jobs):
        args = builder.selected_command(selection("web/store/views.py"), build=False)[:4]
        output = subprocess.check_output([*args, *jobs], cwd=builder.ROOT,
                                         env={**os.environ, "CI_IMAGE_REPO": "team5-ci-test"})
        return json.loads(output)["target"]

    def test_all_service_tags_and_revisions_match_the_dispatcher(self):
        targets = self.bake(*RULES["pipelines"])
        self.assertEqual({name for name, task in targets.items() if task.get("tags")}, set(RULES["pipelines"]))
        for job, rule in RULES["pipelines"].items():
            task = targets[job]
            suffix = SHA if job == "ml" else SHA[:7]
            self.assertEqual(task["tags"], [f"team5-ci-test:{rule['image']}-sha-{suffix}"])
            self.assertEqual(task["labels"]["org.opencontainers.image.revision"], SHA)
            self.assertEqual(task["platforms"], ["linux/amd64"])
            self.assertFalse(task.get("output"))
        for task in targets.values():
            self.assertTrue((builder.ROOT / task["context"] / task.get("dockerfile", "Dockerfile")).is_file())

    def test_dedicated_conversion_worker(self):
        target = self.bake("conversion-worker")["conversion-worker"]
        self.assertEqual(target["context"], "web/recommendation_api")
        self.assertEqual(target["dockerfile"], "Dockerfile.worker")
        self.assertFalse(target.get("contexts"))
        root = builder.ROOT / target["context"]
        self.assertNotIn("conversion_request_worker.py", (root / "Dockerfile").read_text(encoding="utf8"))
        worker = (root / target["dockerfile"]).read_text(encoding="utf8")
        self.assertIn("COPY conversion_request_worker.py ./", worker)
        self.assertIn(next(x for x in (root / "requirements.txt").read_text().splitlines()
                           if x.startswith("confluent-kafka==")), worker)

    def test_dependencies_and_named_build_contexts(self):
        targets = self.bake("backend", "day-close", "airflow", "ml")
        self.assertNotIn("frontend", targets)
        self.assertNotIn("redis-consumer", targets)
        self.assertEqual(targets["backend"]["dockerfile"], "web/recommendation_api/Dockerfile.chat")
        self.assertEqual(targets["backend"]["args"]["API_IMAGE"], "api-base")
        self.assertEqual(targets["backend"]["contexts"], {"api-base": "target:api-base"})
        self.assertFalse(targets["api-base"].get("tags"))
        self.assertEqual(targets["api-base"]["contexts"], {
            "feature_reader": "data-pipeline/data06", "recommendation_model": "ml/rec_model"})
        self.assertEqual(targets["day-close"]["contexts"], {"spark_runtime": "target:spark", "team-dev": "."})
        self.assertEqual(targets["spark"]["contexts"]["data_runtime"], "target:data-runtime")
        self.assertEqual(targets["airflow"]["contexts"], {"airflow_runtime": "target:airflow-runtime"})
        self.assertEqual(targets["ml"]["contexts"]["ml_base"], "target:ml-base")
        self.assertEqual(targets["ml-base"]["contexts"]["airflow_runtime"], "target:airflow-runtime")

    def test_control_and_worker_do_not_pull_each_other_into_bake(self):
        self.assertEqual(set(self.bake("airflow-task")), {"airflow-task", "airflow-runtime"})
        self.assertEqual(set(self.bake("airflow")), {"airflow", "airflow-runtime"})
        self.assertEqual(set(self.bake("ml")), {"ml", "ml-base", "airflow-runtime"})
