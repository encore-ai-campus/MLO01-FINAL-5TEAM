import subprocess
from pathlib import Path

from harness.session_sync import changed_rule_files, removed_rule_files, render, run


def test_only_rule_files_on_dev_are_compared_common_first():
    remote = ["web/AGENTS.md", "harness/context.md", "README.md", "harness/AGENTS.md", "ml/x.py"]
    changed = changed_rule_files(remote, remote, lambda p: True)
    assert changed == ["harness/AGENTS.md", "harness/context.md", "web/AGENTS.md"]


def test_rule_file_missing_on_this_pc_counts_as_changed():
    assert changed_rule_files([], ["harness/AGENTS.md"], lambda p: False) == ["harness/AGENTS.md"]


def test_same_rules_print_one_line():
    assert render("origin/dev", [], lambda p: "") == "규칙 확인: 이 PC의 규칙 파일이 origin/dev 최신판과 같다."


def test_changed_rules_print_latest_text():
    out = render("origin/dev", ["harness/AGENTS.md"], lambda p: "새 규칙\n")
    assert "최신판을 이 PC의 파일보다 먼저 따른다" in out
    assert "===== origin/dev:harness/AGENTS.md =====\n새 규칙" in out


def test_output_stays_under_the_context_limit():
    changed = [f"f{i}/AGENTS.md" for i in range(8)]
    out = render("origin/dev", changed, lambda p: "가" * 2000)
    assert len(out) <= 7300
    assert "길어서 싣지 않은 파일:" in out and "f7/AGENTS.md" in out


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          capture_output=True, check=True, text=True).stdout.strip()


def _setup(tmp_path: Path):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "dev", str(remote)], check=True)
    work = tmp_path / "work"
    subprocess.run(["git", "clone", "-q", str(remote), str(work)], check=True, capture_output=True)
    _git(work, "checkout", "-q", "-b", "dev")
    (work / "harness").mkdir()
    (work / "harness" / "AGENTS.md").write_text("규칙 1\n", encoding="utf-8")
    (work / "harness" / "context.md").write_text("맥락\n", encoding="utf-8")
    _git(work, "add", ".")
    _git(work, "commit", "-q", "-m", "rules")
    _git(work, "push", "-q", "origin", "dev")
    return remote, work


def test_up_to_date_clone_reports_same(tmp_path):
    _, work = _setup(tmp_path)
    assert "최신판과 같다" in run(work, "origin", "dev")


def test_rule_merged_on_dev_after_clone_is_shown(tmp_path):
    remote, work = _setup(tmp_path)
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", "-b", "dev", str(remote), str(other)], check=True, capture_output=True)
    (other / "harness" / "AGENTS.md").write_text("규칙 2\n", encoding="utf-8")
    _git(other, "commit", "-q", "-am", "new rule")
    _git(other, "push", "-q", "origin", "dev")
    out = run(work, "origin", "dev")
    assert "최신판과 다르다" in out and "규칙 2" in out
    assert (work / "harness" / "AGENTS.md").read_text(encoding="utf-8") == "규칙 1\n"  # 파일은 바꾸지 않는다


def test_dev_without_rules_says_so(tmp_path):
    remote, work = _setup(tmp_path)
    _git(work, "rm", "-q", "-r", "harness")
    _git(work, "commit", "-q", "-m", "drop")
    _git(work, "push", "-q", "origin", "dev")
    assert "공통 규칙(harness/AGENTS.md)이 아직 없다" in run(work, "origin", "dev")


def test_unreachable_remote_does_not_block(tmp_path):
    _, work = _setup(tmp_path)
    _git(work, "remote", "set-url", "origin", str(tmp_path / "missing.git"))
    assert "받아 오지 못했다" in run(work, "origin", "dev")


def test_rule_files_tracked_here_but_missing_on_dev_are_listed():
    local = ["harness/AGENTS.md", "old/AGENTS.md", "web/AGENTS.md", "README.md", "x/old.py"]
    assert removed_rule_files(local, ["harness/AGENTS.md", "web/AGENTS.md"]) == ["old/AGENTS.md"]


def test_removed_rules_alone_are_not_reported_as_same_and_keep_the_limit():
    out = render("origin/dev", [], lambda p: "", ["old/AGENTS.md"])
    assert "최신판과 다르다" in out and "origin/dev에서 지워진 규칙 파일: old/AGENTS.md. 이 파일은 따르지 않는다." in out
    many = render("origin/dev", [f"f{i}/AGENTS.md" for i in range(8)], lambda p: "가" * 2000, ["old/AGENTS.md"])
    assert len(many) <= 7300 and "지워진 규칙 파일" in many


def test_folder_rule_deleted_on_dev_but_still_on_this_pc_is_reported(tmp_path):
    _, work = _setup(tmp_path)
    (work / "web").mkdir()
    (work / "web" / "AGENTS.md").write_text("웹 규칙\n", encoding="utf-8")
    _git(work, "add", ".")
    _git(work, "commit", "-q", "-m", "web rules")
    _git(work, "push", "-q", "origin", "dev")
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", "-b", "dev", str(tmp_path / "remote.git"), str(other)], check=True, capture_output=True)
    _git(other, "rm", "-q", "web/AGENTS.md")
    _git(other, "commit", "-q", "-m", "drop web rules")
    _git(other, "push", "-q", "origin", "dev")
    out = run(work, "origin", "dev")
    assert "최신판과 같다" not in out and "지워진 규칙 파일: web/AGENTS.md" in out
