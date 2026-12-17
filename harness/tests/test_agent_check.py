import argparse
import json
import subprocess
import sys
from pathlib import Path

from harness.agent_check import (
    PROTECTED, case_key, drop_existing, first_commit_problems, in_scope, judge_green, judge_red, junit_cases, locked_problems, main, matches_any,
    merge_edit_problems, node_cases, source_case_keys, protected_problems, red_plan, role_scopes, safe_line, scope_problems,
)

ROLES = {"roles": {"backend": ["web"], "ml": ["ml", "mlops"]}, "members": {"Alice": ["backend"], "bob": ["ml", "x"]}}


def test_harness_settings_and_dependency_lists_are_protected_in_any_folder():
    for path in ["pytest.ini", "web/pytest.ini", "tox.ini", "web/tox.ini", ".pytest.ini", "web/pytest.toml",
                 "web/.pytest.toml", "conftest.py", "web/tests/conftest.py", ".github/workflows/x.yml",
                 "harness/roles.json", "web/AGENTS.md", "ml/CLAUDE.md", ".agents/rules/a.md", "web/ruff.toml",
                 "web/requirements.txt", "requirements-dev.txt", "web/.gitattributes", "WEB/Pytest.ini",
                 "tox.toml", "web/tox.toml", ".tox.toml", "web/.tox.toml"]:
        assert matches_any(path, PROTECTED), path


def test_ordinary_code_and_test_files_are_not_protected():
    for path in ["web/tests/test_a.py", "web/recommendation_api/app.py", "ml/rec_model/x.py", "docs/a.md"]:
        assert not matches_any(path, PROTECTED), path


def test_protected_problem_names_each_file():
    assert [p.split(":")[0] for p in protected_problems(["web/app.py", "harness/AGENTS.md"])] == ["harness/AGENTS.md"]


def test_scope_is_same_folder_or_below_and_not_a_prefix_match():
    assert in_scope("web/a.py", ["web"]) and in_scope("web/a.py", ["web/"])
    assert not in_scope("web2/a.py", ["web"])
    assert not in_scope("web", [""])


def test_scope_compare_is_case_sensitive_like_linux():
    assert not in_scope("Web/a.py", ["web"])


def test_role_lookup_ignores_login_case():
    assert role_scopes("alice", ROLES) == (["web"], None)


def test_unknown_login_and_unknown_role_are_reported():
    assert "역할이" in role_scopes("carol", ROLES)[1]
    assert "없는 역할 이름: x" in role_scopes("bob", ROLES)[1]


def test_file_outside_role_folders_is_reported_but_protected_file_is_not_counted_twice():
    problems = scope_problems(["web/a.py", "ml/b.py", "harness/c.py"], ["web"])
    assert [p.split(":")[0] for p in problems] == ["ml/b.py"]


def test_first_commit_must_hold_only_runnable_tests():
    assert first_commit_problems(["web/recommendation_api/test_a.py", "web/tests/fixtures.json"]) == []
    problems = first_commit_problems(["web/recommendation_api/test_a.py", "web/recommendation_api/app.py"])
    assert problems == ["web/recommendation_api/app.py: 첫 커밋에 테스트가 아닌 파일이 있다. 첫 커밋에는 완료 기준 테스트만 넣는다"]


def test_first_commit_with_conftest_or_without_runnable_test_is_reported():
    assert len(first_commit_problems(["web/tests/conftest.py"])) == 2
    assert first_commit_problems([]) != []


def test_later_commit_that_touches_a_locked_test_is_reported():
    later = [("a" * 40, ["web/app.py"]), ("b" * 40, ["web/app.py", "Web/Test_a.py"])]
    assert locked_problems(later, ["web/test_a.py"]) == ["Web/Test_a.py: 잠긴 테스트를 커밋 bbbbbbb에서 다시 바꿨다"]


def test_red_plan_runs_each_file_alone_and_lists_unsupported_but_not_helpers():
    plan = red_plan(["web/recommendation_api/test_a.py", "ml/rec_model/tests/test_b.py", "web/store/tests/test_c.py",
                     "web/tests/a.test.cjs", "docs/x.test.cjs", "ml/rec_model/tests/helpers.py", "web/recommendation_api/tests/fixtures.json"])
    assert [(r["cwd"], r["files"]) for r in plan["runs"]] == [
        ("web/recommendation_api", ["test_a.py"]), ("", ["ml/rec_model/tests/test_b.py"]),
        ("web", ["store/tests/test_c.py"]), ("web", ["tests/a.test.cjs"])]
    assert plan["groups"] == ["data", "recommendation_api", "store"]
    assert [u.split(":")[0] for u in plan["unsupported"]] == ["docs/x.test.cjs"]


def test_store_plan_uses_django_settings_for_python_and_node_for_screen_tests():
    plan = red_plan(["web/store/test_a.py", "web/cartsite/test_b.py", "web/tests/screen.test.cjs", "web/static/x.test.js"])
    by_path = {r["path"]: r for r in plan["runs"]}
    assert plan["groups"] == ["store"] and plan["unsupported"] == []
    assert by_path["web/store/test_a.py"]["tool"] == "pytest"
    assert by_path["web/store/test_a.py"]["env"] == {"DJANGO_SETTINGS_MODULE": "cartsite.settings"}
    assert by_path["web/cartsite/test_b.py"]["files"] == ["cartsite/test_b.py"]
    assert by_path["web/tests/screen.test.cjs"]["tool"] == "node" and by_path["web/tests/screen.test.cjs"]["env"] == {}
    assert by_path["web/static/x.test.js"]["files"] == ["static/x.test.js"]


NODE_XML = """<?xml version="1.0"?><testsuites>
<testsuite name="g"><testcase name="a" classname="g" file="/r/web/tests/x.test.cjs"><failure type="testCodeFailure" message="m"/></testcase>
<testcase name="b" classname="g" file="/r/web/tests/x.test.cjs"><skipped type="skipped"/></testcase>
<testcase name="c" classname="g" file="/r/web/tests/x.test.cjs"/></testsuite></testsuites>"""
NODE_LOAD_ERROR_XML = """<testsuites><testcase name="/r/web/tests/x.test.cjs" classname="test" file="/r/web/tests/x.test.cjs"><failure type="testCodeFailure" message="test failed"/></testcase></testsuites>"""
NODE_EMPTY_XML = """<testsuites><testcase name="/r/web/tests/x.test.cjs" classname="test" file="/r/web/tests/x.test.cjs"/></testsuites>"""


def test_node_junit_results_are_split_into_failed_skipped_passed():
    cases, load_error = node_cases(NODE_XML)
    assert cases == [("g::a", "failed"), ("g::b", "skipped"), ("g::c", "passed")] and not load_error
    assert "이미 통과" in judge_red(1, cases, "x")[0]


def test_node_file_that_dies_while_loading_is_a_load_error_not_a_failure():
    cases, load_error = node_cases(NODE_LOAD_ERROR_XML)
    assert cases == [] and load_error
    assert "불러오지 못했다" in judge_red(2, cases, "x")[0]


def test_node_file_without_tests_is_reported_as_no_tests():
    cases, load_error = node_cases(NODE_EMPTY_XML)
    assert cases == [] and not load_error
    assert "돌린 테스트가 없다" in judge_red(0, cases, "x")[0]


def test_django_setup_error_is_not_accepted_as_red():
    xml = """<testsuites><testcase classname="store.test_a.T" name="test_x"><error message="connection refused"/></testcase></testsuites>"""
    assert "준비 단계" in judge_red(1, junit_cases(xml), "x")[0]


def test_run_red_splits_store_group_by_option(monkeypatch, tmp_path):
    from harness import agent_check
    plan = {"unsupported": ["docs/a_test.py: x"], "groups": ["data", "store"], "runs": [
        {"group": "data", "path": "a", "tool": "pytest"}, {"group": "store", "path": "b", "tool": "pytest"},
        {"group": "store", "path": "c", "tool": "node"}]}
    f = tmp_path / "plan.json"
    f.write_text(json.dumps(plan), encoding="utf-8")
    seen = []
    monkeypatch.setattr(agent_check, "_run_pytest", lambda repo, e: seen.append(("py", e["path"])) or (1, [("t::a", "failed")]))
    monkeypatch.setattr(agent_check, "_run_node", lambda repo, e: seen.append(("node", e["path"])) or (1, [("t::a", "failed")]))
    ns = lambda **kw: argparse.Namespace(**{"plan": str(f), "repo": str(tmp_path), "only_store": False, "skip_store": False, **kw})
    assert agent_check.run_red(ns()) == ["확인 못 함: docs/a_test.py: x"] and len(seen) == 3
    seen.clear()
    assert agent_check.run_red(ns(only_store=True)) == [] and seen == [("py", "b"), ("node", "c")]
    seen.clear()
    assert len(agent_check.run_red(ns(skip_store=True))) == 1 and seen == [("py", "a")]


def test_merge_result_that_matches_no_parent_is_an_edit_of_the_locked_test():
    merges = [("a" * 40, "web/test_a.py", "x", ["x", "y"]), ("b" * 40, "web/test_a.py", "z", ["x", "y"])]
    assert merge_edit_problems(merges) == ["web/test_a.py: 잠긴 테스트를 병합 커밋 bbbbbbb에서 고쳤다(충돌 해결 중 수정)"]


def test_file_names_cannot_start_a_runner_command_on_a_new_line():
    assert safe_line("a\n::error::x\r") == "a\\x0a::error::x\\x0d"


def test_red_judgement():
    assert judge_red(1, [("t::a", "failed"), ("t::b", "failed")], "g") == []
    assert "이미 통과" in judge_red(1, [("t::a", "failed"), ("t::b", "passed")], "g")[0]
    assert "이미 통과" in judge_red(0, [("t::a", "passed")], "g")[0]
    assert "불러오지 못했다" in judge_red(2, [], "g")[0]
    assert "돌린 테스트가 없다" in judge_red(5, [], "g")[0]
    assert "건너뛰어졌다" in judge_red(1, [("t::a", "failed"), ("t::b", "skipped")], "g")[0]


def test_junit_setup_error_is_kept_apart_from_failure():
    xml = ('<testsuites><testsuite><testcase classname="m" name="a"><failure/></testcase>'
           '<testcase classname="m" name="b"><error/></testcase><testcase classname="m" name="c"/>'
           '<testcase classname="m" name="d"><skipped/></testcase></testsuite></testsuites>')
    assert junit_cases(xml) == [("m::a", "failed"), ("m::b", "error"), ("m::c", "passed"), ("m::d", "skipped")]


def test_junit_failure_with_teardown_error_counts_as_failure():
    xml = '<testsuite><testcase classname="m" name="a"><failure/><error/></testcase></testsuite>'
    assert junit_cases(xml) == [("m::a", "failed")]


def test_setup_error_is_not_accepted_as_red():
    problems = judge_red(1, [("t::a", "failed"), ("t::b", "error")], "g")
    assert len(problems) == 1 and "준비 단계에서 오류" in problems[0]


# ---- 실제 git 기록으로 시험 ----

def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          capture_output=True, check=True, text=True).stdout.strip()


def _commit(repo: Path, files: dict[str, str], message: str) -> str:
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "dev")
    base = _commit(repo, {"web/recommendation_api/app.py": "def f():\n    return 0\n"}, "base")
    _git(repo, "checkout", "-q", "-b", "agent/T-1")
    return repo, base


def _check(repo: Path, base: str, roles: Path, capsys, author: str = "alice", branch: str = "agent/T-1") -> tuple[int, str]:
    rc = main(["check", "--repo", str(repo), "--base", base, "--head", _git(repo, "rev-parse", "HEAD"),
               "--author", author, "--branch", branch, "--roles", str(roles)])
    return rc, capsys.readouterr().out


def _roles(tmp_path: Path) -> Path:
    path = tmp_path / "roles.json"
    path.write_text(json.dumps({"roles": {"backend": ["web"]}, "members": {"alice": ["backend"]}}), encoding="utf-8")
    return path


def test_git_history_that_follows_the_rules_passes(tmp_path, capsys):
    repo, base = _repo(tmp_path)
    _commit(repo, {"web/recommendation_api/test_f.py": "from app import f\n\ndef test_f():\n    assert f() == 1\n"}, "test")
    _commit(repo, {"web/recommendation_api/app.py": "def f():\n    return 1\n"}, "code")
    rc, out = _check(repo, base, _roles(tmp_path), capsys)
    assert rc == 0, out


def test_git_history_that_edits_locked_test_protected_file_and_outside_scope_fails(tmp_path, capsys):
    repo, base = _repo(tmp_path)
    _commit(repo, {"web/recommendation_api/test_f.py": "def test_f():\n    assert False\n"}, "test")
    _commit(repo, {"web/recommendation_api/test_f.py": "def test_f():\n    assert True\n",
                   "web/recommendation_api/pytest.ini": "[pytest]\n", "ml/x.py": "X = 1\n"}, "code")
    rc, out = _check(repo, base, _roles(tmp_path), capsys)
    assert rc == 1
    assert "잠긴 테스트" in out and "보호 파일" in out and "ml/x.py: 역할 폴더" in out


def test_first_commit_with_code_fails_and_human_branch_is_skipped(tmp_path, capsys):
    repo, base = _repo(tmp_path)
    _commit(repo, {"web/recommendation_api/test_f.py": "def test_f():\n    pass\n",
                   "web/recommendation_api/app.py": "def f():\n    return 1\n"}, "both")
    rc, out = _check(repo, base, _roles(tmp_path), capsys)
    assert rc == 1 and "첫 커밋에 테스트가 아닌 파일" in out
    rc, out = _check(repo, base, _roles(tmp_path), capsys, branch="feat/T-1")
    assert rc == 0 and "에이전트 PR이 아니다" in out


def test_merge_from_base_branch_does_not_count_as_change(tmp_path, capsys):
    repo, base = _repo(tmp_path)
    _commit(repo, {"web/recommendation_api/test_f.py": "def test_f():\n    assert False\n"}, "test")
    _git(repo, "checkout", "-q", "dev")
    new_base = _commit(repo, {"ml/y.py": "Y = 1\n", "harness/z.md": "z\n"}, "other work on dev")
    _git(repo, "checkout", "-q", "agent/T-1")
    _git(repo, "-c", "user.name=t", "merge", "-q", "--no-edit", "dev")
    rc, out = _check(repo, new_base, _roles(tmp_path), capsys)
    assert rc == 0, out


def test_merge_commit_that_rewrites_a_locked_test_during_conflict_fails(tmp_path, capsys):
    repo, base = _repo(tmp_path)
    _commit(repo, {"web/recommendation_api/test_f.py": "def test_f():\n    assert False\n"}, "test")
    _git(repo, "checkout", "-q", "dev")
    new_base = _commit(repo, {"web/recommendation_api/test_f.py": "def test_f():\n    assert 0\n"}, "dev edit")
    _git(repo, "checkout", "-q", "agent/T-1")
    subprocess.run(["git", "-C", str(repo), "merge", "-q", "dev"], capture_output=True)
    (repo / "web/recommendation_api/test_f.py").write_text("def test_f():\n    assert True\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--no-edit")
    rc, out = _check(repo, new_base, _roles(tmp_path), capsys)
    assert rc == 1 and "병합 커밋" in out


def test_red_run_flags_a_file_without_tests_even_when_another_file_fails(tmp_path, capsys):
    repo, base = _repo(tmp_path)
    _commit(repo, {"web/recommendation_api/test_f.py": "def test_f():\n    assert False\n",
                   "web/recommendation_api/test_empty.py": "X = 1\n"}, "test")
    head = _git(repo, "rev-parse", "HEAD")
    main(["red-plan", "--repo", str(repo), "--base", base, "--head", head])
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(capsys.readouterr().out, encoding="utf-8")
    rc = main(["red-run", "--repo", str(repo), "--plan", str(plan_path)])
    out = capsys.readouterr().out
    problems = [line for line in out.splitlines() if line.startswith("문제")]
    assert rc == 1
    assert any("test_empty.py: 돌린 테스트가 없다" in line for line in problems)
    assert not any("test_f.py:" in line for line in problems)


def test_red_run_on_first_commit_flags_test_that_already_passes(tmp_path, capsys):
    repo, base = _repo(tmp_path)
    _commit(repo, {"web/recommendation_api/test_f.py":
                   "def test_new():\n    from app import g\n    assert g() == 1\n\n"
                   "def test_old():\n    from app import f\n    assert f() == 0\n"}, "test")
    head = _git(repo, "rev-parse", "HEAD")
    assert main(["red-plan", "--repo", str(repo), "--base", base, "--head", head]) == 0
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(capsys.readouterr().out, encoding="utf-8")
    rc = main(["red-run", "--repo", str(repo), "--plan", str(plan_path)])
    out = capsys.readouterr().out
    assert rc == 1 and "test_old`이 구현 전인데 이미 통과" in out and "test_new" not in out.split("문제")[-1]


def test_red_run_reports_collection_error_separately(tmp_path, capsys):
    repo, base = _repo(tmp_path)
    _commit(repo, {"web/recommendation_api/test_f.py": "from app import g\n\ndef test_g():\n    assert g()\n"}, "test")
    head = _git(repo, "rev-parse", "HEAD")
    main(["red-plan", "--repo", str(repo), "--base", base, "--head", head])
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(capsys.readouterr().out, encoding="utf-8")
    rc = main(["red-run", "--repo", str(repo), "--plan", str(plan_path)])
    assert rc == 1 and "불러오지 못했다" in capsys.readouterr().out


def test_cli_runs_as_a_script_from_another_folder(tmp_path):
    script = Path(__file__).resolve().parents[1] / "agent_check.py"
    result = subprocess.run([sys.executable, str(script), "check", "--base", "x", "--head", "y", "--author", "a",
                             "--branch", "main"], cwd=tmp_path, capture_output=True, text=True, encoding="utf-8")
    assert result.returncode == 0 and "에이전트 PR이 아니다" in result.stdout


def test_agent_rules_job_fails_from_the_start_without_warning_period():
    import pytest
    yaml = pytest.importorskip("yaml")
    path = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "agent-rules.yml"
    workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
    job = workflow["jobs"]["agent-rules"]
    assert job["name"] == "에이전트 규칙 검사"
    assert "continue-on-error" not in job
    assert all("continue-on-error" not in step for step in job["steps"])
    assert "WARN_ONLY" not in path.read_text(encoding="utf-8")


def test_agent_red_test_jobs_fail_from_the_start():
    import yaml
    wf = yaml.safe_load((Path(__file__).resolve().parents[2] / ".github/workflows/harness-check.yml").read_text(encoding="utf-8"))
    for name in ("agent-red-tests", "agent-red-store"):
        job = wf["jobs"][name]
        assert job["env"]["WARN_ONLY"] == "false", name
        assert "continue-on-error" not in job, name



# ---- 교차검토 지적 반영 ----

def test_first_commit_with_only_node_tests_is_accepted():
    assert first_commit_problems(["web/tests/screen.test.cjs"]) == []
    assert first_commit_problems(["web/static/x.test.js"]) == []
    assert "*.test.cjs" in first_commit_problems(["web/tests/helper.py"])[-1]


def test_libs_and_scripts_tests_have_a_run_group_with_repo_root_on_the_path():
    plan = red_plan(["libs/tests/test_a.py", "scripts/tests/test_b.py"])
    assert plan["unsupported"] == [] and plan["groups"] == ["data"]
    for run in plan["runs"]:
        assert run["cwd"] == "" and "" in run["pythonpath"]


def test_source_case_keys_for_python_and_node():
    py = ("def test_a(): pass\n\ndef helper(): pass\n\nclass TestC:\n    def test_b(self): pass\n"
          "    def other(self): pass\n")
    assert source_case_keys("t/test_x.py", py) == ["TestC.test_b", "test_a"]
    assert source_case_keys("t/test_x.py", "def broken(:\n") == []
    js = "test('one', () => {});\ndescribe('s', () => { it(\"two\", () => {}); it.skip('three', () => {}); });\n"
    assert source_case_keys("web/tests/x.test.cjs", js) == ["one", "three", "two"]


def test_case_key_matches_junit_names_to_source_keys():
    assert case_key("t/test_x.py", "t.test_x::test_a[1-2]") == "test_a"
    assert case_key("t/test_x.py", "t.test_x.TestC::test_b") == "TestC.test_b"
    assert case_key("web/tests/x.test.cjs", "suite::two") == "two"


def test_existing_cases_are_regression_tests_and_only_new_cases_must_fail():
    entry = {"path": "t/test_x.py", "existing": ["test_old"]}
    cases, dropped = drop_existing([("t.test_x::test_old", "passed"), ("t.test_x::test_new", "failed")], entry)
    assert dropped == 1 and judge_red(1, cases, "x", dropped) == []
    cases, dropped = drop_existing([("t.test_x::test_old", "passed"), ("t.test_x::test_new", "passed")], entry)
    assert "test_new`이 구현 전인데 이미 통과" in judge_red(0, cases, "x", dropped)[0]
    cases, dropped = drop_existing([("t.test_x::test_old", "passed")], entry)
    assert "새 완료 기준 테스트가 없다" in judge_red(0, cases, "x", dropped)[0]


def test_red_run_ignores_cases_that_existed_at_the_fork_point(tmp_path, capsys):
    repo, base = _repo(tmp_path)
    _git(repo, "checkout", "-q", "dev")
    base = _commit(repo, {"web/recommendation_api/test_f.py": "def test_old():\n    assert True\n"}, "old test on dev")
    _git(repo, "checkout", "-q", "-B", "agent/T-1")
    _commit(repo, {"web/recommendation_api/test_f.py":
                   "def test_old():\n    assert True\n\ndef test_new():\n    from app import g\n    assert g() == 1\n"}, "test")
    head = _git(repo, "rev-parse", "HEAD")
    main(["red-plan", "--repo", str(repo), "--base", base, "--head", head])
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(capsys.readouterr().out, encoding="utf-8")
    assert json.loads(plan_path.read_text(encoding="utf-8"))["runs"][0]["existing"] == ["test_old"]
    rc = main(["red-run", "--repo", str(repo), "--plan", str(plan_path)])
    assert rc == 0, capsys.readouterr().out


def test_green_judgement_requires_every_case_to_pass():
    assert judge_green(0, [("t::a", "passed")], "x") == []
    assert "수집된 테스트가 없다" in judge_green(5, [], "x")[0]
    assert "불러오지 못했다" in judge_green(2, [], "x")[0]
    assert "실패한다" in judge_green(1, [("t::a", "passed"), ("t::b", "failed")], "x")[0]
    assert "건너뛰어졌다" in judge_green(0, [("t::a", "skipped")], "x")[0]
    assert "준비 단계 오류" in judge_green(1, [("t::a", "error")], "x")[0]


def test_green_run_runs_whole_locked_files_at_head_and_catches_failures(tmp_path, capsys):
    repo, base = _repo(tmp_path)
    _commit(repo, {"web/recommendation_api/test_f.py": "from app import f\n\ndef test_f():\n    assert f() == 1\n"}, "test")
    head = _git(repo, "rev-parse", "HEAD")
    main(["red-plan", "--repo", str(repo), "--base", base, "--head", head])
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(capsys.readouterr().out, encoding="utf-8")
    assert main(["green-run", "--repo", str(repo), "--plan", str(plan_path)]) == 1  # 구현 전이라 통과하지 못한다
    assert "최종 코드에서 실패한다" in capsys.readouterr().out
    _commit(repo, {"web/recommendation_api/app.py": "def f():\n    return 1\n"}, "code")
    assert main(["green-run", "--repo", str(repo), "--plan", str(plan_path)]) == 0
    capsys.readouterr()


def test_node_hook_failure_and_cancel_are_errors_not_failures():
    xml = """<testsuites>
<testcase name="a" classname="s" file="/r/x.test.cjs"><failure type="hookFailed" message="m"/></testcase>
<testcase name="b" classname="s" file="/r/x.test.cjs"><failure type="cancelledByParent" message="m"/></testcase>
<testcase name="c" classname="s" file="/r/x.test.cjs"><failure type="testTimeoutFailure" message="m"/></testcase>
<testcase name="d" classname="s" file="/r/x.test.cjs"><failure type="testCodeFailure" message="m"/></testcase></testsuites>"""
    cases, _ = node_cases(xml)
    assert [r for _, r in cases] == ["error", "error", "failed", "failed"]
    assert len(judge_red(1, cases, "x")) == 2 and "준비 단계" in judge_red(1, cases, "x")[0]


def test_node_load_error_is_detected_when_name_is_only_the_file_name():
    xml = """<testsuites><testcase name="b.test.cjs" classname="test" file="/r/web/tests/b.test.cjs"><failure type="testCodeFailure" message="test failed"/></testcase></testsuites>"""
    assert node_cases(xml) == ([], True)


def test_locked_test_change_brought_by_merging_another_branch_is_caught(tmp_path, capsys):
    repo, base = _repo(tmp_path)
    _commit(repo, {"web/recommendation_api/test_f.py": "def test_f():\n    assert False\n"}, "test")
    _git(repo, "checkout", "-q", "-b", "agent/side", base)
    _commit(repo, {"web/recommendation_api/test_f.py": "def test_f():\n    assert True\n"}, "side edits the same test")
    _git(repo, "checkout", "-q", "agent/T-1")
    _git(repo, "merge", "-q", "--no-edit", "-X", "theirs", "agent/side")
    rc, out = _check(repo, base, _roles(tmp_path), capsys)
    assert rc == 1 and "잠긴 테스트" in out


def test_dev_merged_into_branch_still_does_not_count_even_after_side_commits(tmp_path, capsys):
    repo, base = _repo(tmp_path)
    _commit(repo, {"web/recommendation_api/test_f.py": "def test_f():\n    assert False\n"}, "test")
    _git(repo, "checkout", "-q", "dev")
    new_base = _commit(repo, {"ml/y.py": "Y = 1\n"}, "dev work")
    _git(repo, "checkout", "-q", "agent/T-1")
    _git(repo, "merge", "-q", "--no-edit", "dev")
    _commit(repo, {"web/recommendation_api/app.py": "def f():\n    return 1\n"}, "code")
    rc, out = _check(repo, new_base, _roles(tmp_path), capsys)
    assert rc == 0, out


def test_workflow_runs_green_check_in_both_agent_jobs():
    import yaml
    wf = yaml.safe_load((Path(__file__).resolve().parents[2] / ".github/workflows/harness-check.yml").read_text(encoding="utf-8"))
    for name, flag in (("agent-red-tests", "--skip-store"), ("agent-red-store", "--only-store")):
        runs = " ".join(str(step.get("run", "")) for step in wf["jobs"][name]["steps"])
        assert f"green-run {flag}" in runs, name
