"""검증·시연 절차 파일 점검 시험. pytest와 unittest 모두로 돌릴 수 있다."""
import copy
import json
import unittest
from pathlib import Path

from harness import verify_plan_check as vpc

EXAMPLE = Path(__file__).resolve().parent.parent / "templates" / "verification_plan.example.json"
NS = "verify-mlo-000"


def _plan():
    return copy.deepcopy(json.loads(EXAMPLE.read_text(encoding="utf-8")))


def _check(plan, exists=True, path=None):
    return vpc.check_plan(plan, lambda p: exists, path)


def _has(problems, text):
    return any(text in p for p in problems)


class ExampleTest(unittest.TestCase):
    def test_example_plan_passes(self):
        self.assertEqual(_check(_plan()), [])

    def test_example_passes_at_its_location_rule(self):
        plan = _plan()
        plan["judge"]["script"] = "verification/MLO-000/judge.py"
        self.assertEqual(_check(plan, path="verification/MLO-000/plan.json"), [])


class RequiredFieldsTest(unittest.TestCase):
    def test_missing_field_is_reported(self):
        plan = _plan()
        del plan["cleanup"]
        self.assertTrue(_has(_check(plan), "필수 칸 없음: cleanup"))

    def test_unknown_target_is_reported(self):
        plan = _plan()
        plan["targets"] = ["laptop"]
        self.assertTrue(_has(_check(plan), "targets"))

    def test_unknown_kind_is_reported(self):
        plan = _plan()
        plan["kind"] = "benchmark"
        self.assertTrue(_has(_check(plan), "kind"))

    def test_cluster_without_namespace_is_reported(self):
        plan = _plan()
        del plan["namespace"]
        self.assertTrue(_has(_check(plan), "namespace"))

    def test_namespace_must_start_with_verify(self):
        plan = _plan()
        plan["namespace"] = "default"
        self.assertTrue(_has(_check(plan), "verify-"))


class TimeLimitTest(unittest.TestCase):
    def test_missing_timeout_is_reported(self):
        plan = _plan()
        del plan["steps"][0]["timeout_sec"]
        self.assertTrue(_has(_check(plan), "시간 상한"))

    def test_timeout_over_max_is_reported(self):
        plan = _plan()
        plan["steps"][0]["timeout_sec"] = vpc.MAX_STEP_SEC + 1
        self.assertTrue(_has(_check(plan), "최대"))

    def test_reserve_shorter_than_sum_is_reported(self):
        plan = _plan()
        plan["reserve_minutes"] = 5
        self.assertTrue(_has(_check(plan), "합"))

    def test_reserve_over_max_is_reported(self):
        plan = _plan()
        plan["reserve_minutes"] = vpc.MAX_RESERVE_MIN + 1
        self.assertTrue(_has(_check(plan), "최대"))

    def test_empty_cleanup_is_reported(self):
        plan = _plan()
        plan["cleanup"] = []
        self.assertTrue(_has(_check(plan), "정리 단계"))

    def test_cleanup_timeout_counts_toward_reserve(self):
        plan = _plan()
        plan["reserve_minutes"] = 15
        plan["cleanup"][0]["timeout_sec"] = 400
        self.assertTrue(_has(_check(plan), "합"))


class ForbiddenCommandTest(unittest.TestCase):
    def _bad(self, command):
        return vpc.check_command(command, NS)

    def test_delete_service_namespace_is_reported(self):
        self.assertTrue(self._bad("kubectl delete namespace shop"))

    def test_delete_test_namespace_is_allowed(self):
        self.assertEqual(self._bad(f"kubectl delete namespace {NS}"), [])

    def test_apply_to_service_namespace_is_reported(self):
        self.assertTrue(self._bad("kubectl apply -n shop -f x.yaml"))

    def test_apply_without_namespace_is_reported(self):
        self.assertTrue(_has(self._bad("kubectl apply -f x.yaml"), "-n"))

    def test_apply_to_all_namespaces_is_reported(self):
        self.assertTrue(self._bad("kubectl delete pods --all -A"))

    def test_helm_upgrade_service_is_reported(self):
        self.assertTrue(self._bad("helm upgrade api ./chart --namespace=shop"))

    def test_helm_upgrade_test_namespace_is_allowed(self):
        self.assertEqual(self._bad(f"helm upgrade api ./chart -n {NS}"), [])

    def test_read_of_service_namespace_is_allowed(self):
        self.assertEqual(self._bad("kubectl get pods -n shop"), [])

    def test_rollout_status_is_read_only(self):
        self.assertEqual(self._bad("kubectl rollout status deploy/a -n shop"), [])

    def test_rollout_restart_of_service_is_reported(self):
        self.assertTrue(self._bad("kubectl rollout restart deploy/a -n shop"))

    def test_drop_and_truncate_are_reported(self):
        self.assertTrue(self._bad('psql -c "DROP TABLE events"'))
        self.assertTrue(self._bad('psql -c "truncate events"'))

    def test_rm_rf_data_path_is_reported(self):
        self.assertTrue(self._bad("rm -rf /data/warehouse"))

    def test_rm_rf_under_tmp_verify_is_allowed(self):
        self.assertEqual(self._bad("rm -rf /tmp/verify-mlo-000"), [])

    def test_terminate_instances_is_reported(self):
        self.assertTrue(self._bad("aws ec2 terminate-instances --instance-ids i-1"))

    def test_other_ec2_actions_are_reported_but_start_stop_pass(self):
        self.assertTrue(self._bad("aws ec2 modify-instance-attribute --instance-id i-1"))
        self.assertEqual(self._bad("aws ec2 stop-instances --instance-ids i-1"), [])

    def test_node_changes_are_reported(self):
        for verb in ("drain n1", "cordon n1", "taint nodes n1 a=b:NoSchedule"):
            self.assertTrue(self._bad(f"kubectl {verb}"), verb)

    def test_chained_command_is_checked_piece_by_piece(self):
        self.assertTrue(self._bad(f"kubectl get pods -n {NS} && kubectl delete pod a -n shop"))

    def test_shell_string_execution_is_reported(self):
        self.assertTrue(self._bad("bash -c 'kubectl delete ns shop'"))

    def test_command_substitution_is_reported(self):
        self.assertTrue(self._bad("kubectl delete ns $(echo shop)"))


class ServiceImpactAndJudgeTest(unittest.TestCase):
    def test_service_impact_without_night_flag_is_reported(self):
        plan = _plan()
        plan["affects_service"] = True
        self.assertTrue(_has(_check(plan), "night_only"))

    def test_service_impact_with_night_flag_passes(self):
        plan = _plan()
        plan["affects_service"] = True
        plan["night_only"] = True
        self.assertEqual(_check(plan), [])

    def test_load_kind_must_mark_service_impact(self):
        plan = _plan()
        plan["kind"] = "load"
        self.assertTrue(_has(_check(plan), "affects_service"))

    def test_missing_judge_files_are_reported(self):
        problems = _check(_plan(), exists=False)
        self.assertTrue(_has(problems, "judge.script 파일이 없음"))
        self.assertTrue(_has(problems, "judge.test 파일이 없음"))

    def test_empty_criteria_is_reported(self):
        plan = _plan()
        plan["judge"]["criteria"] = []
        self.assertTrue(_has(_check(plan), "criteria"))

    def test_bad_operator_is_reported(self):
        plan = _plan()
        plan["judge"]["criteria"][0]["op"] = "~"
        self.assertTrue(_has(_check(plan), "op"))


class LocationTest(unittest.TestCase):
    def test_wrong_folder_is_reported(self):
        self.assertTrue(_has(_check(_plan(), path="docs/plan.json"), "위치"))

    def test_folder_must_match_task(self):
        self.assertTrue(_has(_check(_plan(), path="verification/MLO-999/plan.json"), "위치"))

    def test_judge_outside_task_folder_is_reported(self):
        plan = _plan()
        plan["judge"]["script"] = "tools/judge.py"
        self.assertTrue(_has(_check(plan, path="verification/MLO-000/plan.json"), "아래"))


class OutputHidesCommandTest(unittest.TestCase):
    def test_problems_name_step_and_rule_but_not_the_command(self):
        plan = _plan()
        token = "tok" + "en-value-should-not-leak"
        plan["steps"][3]["command"] = f"kubectl delete namespace shop --token {token}"
        problems = _check(plan)
        self.assertTrue(_has(problems, "steps[3]"))
        self.assertTrue(_has(problems, plan["steps"][3]["name"]))
        self.assertFalse(_has(problems, token))

    def test_forbidden_rule_name_is_shown_without_command(self):
        plan = _plan()
        plan["cleanup"][0]["command"] = 'psql -c "DROP TABLE secret_table"'
        problems = _check(plan)
        self.assertTrue(_has(problems, "cleanup[0]") and _has(problems, "DROP 문"))
        self.assertFalse(_has(problems, "secret_table"))


class WrongTypeTest(unittest.TestCase):
    def _no_crash(self, key, value):
        plan = _plan()
        plan[key] = value
        problems = _check(plan)
        self.assertTrue(problems, (key, value))
        return problems

    def test_steps_not_a_list(self):
        self.assertTrue(_has(self._no_crash("steps", 1), "steps"))

    def test_cleanup_not_a_list(self):
        self.assertTrue(_has(self._no_crash("cleanup", "rm"), "cleanup"))

    def test_other_wrong_types_do_not_crash(self):
        for key, value in [("targets", 1), ("targets", [["cluster"]]), ("kind", ["test"]), ("task", 5),
                           ("namespace", 3), ("judge", [1]), ("reserve_minutes", "30"), ("affects_service", "no")]:
            self._no_crash(key, value)

    def test_wrong_types_inside_items_do_not_crash(self):
        plan = _plan()
        plan["steps"][0]["command"] = 5
        plan["steps"][1]["name"] = ["x"]
        plan["judge"]["script"] = 7
        plan["judge"]["criteria"] = [{"id": "C1", "metric": "m", "op": ["<="], "value": 1}]
        problems = _check(plan)
        self.assertTrue(_has(problems, "steps[0]") and _has(problems, "judge.script") and _has(problems, "op"))


class SplitCommandsTest(unittest.TestCase):
    def test_delimiters_inside_quotes_do_not_split(self):
        self.assertEqual(vpc.split_commands("echo 'a|b' && echo \"c;d\""), ["echo 'a|b'", 'echo "c;d"'])

    def test_quoted_delimiter_is_not_a_false_positive(self):
        self.assertEqual(vpc.check_command("echo 'a|b'", NS), [])
        self.assertEqual(vpc.check_command(f"kubectl get pods -n {NS} -l 'app in (a|b)'", NS), [])

    def test_unquoted_delimiters_still_split_and_redirects_stay(self):
        self.assertEqual(vpc.split_commands("a | b; c || d & e\nf"), ["a", "b", "c", "d", "e", "f"])
        self.assertEqual(vpc.split_commands("python x.py > o.txt 2>&1"), ["python x.py > o.txt 2>&1"])
        self.assertTrue(vpc.check_command("echo ok & kubectl delete ns shop", NS))


class JudgeOperatorTest(unittest.TestCase):
    def test_all_six_operators_are_accepted(self):
        for op in (">=", "<=", ">", "<", "==", "!="):
            plan = _plan()
            plan["judge"]["criteria"][0]["op"] = op
            self.assertEqual(_check(plan), [], op)


class OutsideCheckoutTest(unittest.TestCase):
    def test_plan_outside_repo_is_a_location_problem(self):
        self.assertTrue(_has(_check(_plan(), path="/elsewhere/MLO-000/plan.json"), "위치"))

    def test_main_reports_location_for_file_outside_repo(self):
        import io
        import tempfile
        from contextlib import redirect_stdout
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "plan.json"
            f.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out):
                code = vpc.main(["x", str(f)])
        self.assertEqual(code, 1)
        self.assertIn("위치", out.getvalue())


if __name__ == "__main__":
    unittest.main()
