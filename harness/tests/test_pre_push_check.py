import subprocess
import sys
from pathlib import Path

import pytest

from harness import pre_push_check as pp

SCRIPT = Path(pp.__file__).resolve()
# 시험용 가짜 값은 조각을 이어 붙여 만든다(이 파일 자체가 비밀값 점검에 걸리지 않게).
AWS = "AKIA" + "ABCDEFGH12345678"
GHP = "ghp" + "_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
SLACK_HOOK = "https://hooks.slack" + ".com/services/" + "T01234567/B01234567/abcdefghijklmnop12"
DISCORD_HOOK = "https://discord" + ".com/api/webhooks/" + "123456789012345678/AbCdEfGh-ijkl_MNOP"
PRIV = "-----BEGIN RSA " + "PRIVATE KEY-----"
OPENAI = "sk" + "-" + "abcdefghij1234567890KLMN"
ANTHROPIC = "sk-ant" + "-" + "abcdefghij1234567890KLMN"
GOOGLE = "AIza" + "SyA1234567890abcdefghijklmnopqrstuv"
# 이름과 값 사이도 이어 붙여, 대입문 모양 그대로 이 파일에 적히지 않게 한다.
PW = "pass" + "word"
SEC = "sec" + "ret"
TOK = "TOK" + "EN"
APIK = "API" + "_KEY"
TEAM = "https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM.git"


# ---- 순수 함수 ----

@pytest.mark.parametrize("line", [
    f"key = {AWS}", f"t={GHP}", "x " + SLACK_HOOK, "u=" + DISCORD_HOOK, PRIV, "k=" + OPENAI,
    "k=" + ANTHROPIC, "k=" + GOOGLE, "xox" + "b-1234567890-abcdefghij",
    PW + ' = "hunter2hunter2"', APIK + "=abcd1234efgh", f"'{SEC}': 'abcdefgh1234'", f'DB_{TOK} = "zzzzzzzz9"',
])
def test_secret_shapes_are_found(line):
    assert pp.find_secrets("a.py", line)


@pytest.mark.parametrize("line", [
    'password = "changeme123"', "password=<your-password>", "token=${GITHUB_TOKEN}", "api_key=os.environ['K']",
    "password=os.environ.get('P')", "token = settings.api_token", "password=short", "token_count = 123456789",
    "if token == 'abcdefghij':", "secret = dummy_value_1", "x = AKIAIOSFODNN7EXAMPLE", "password=password_hash",
    "api_key = get_key('abc')", ': "${JWT_SECRET:?missing JWT secret}"', "DJANGO_SECRET_KEY = 'storefront-ci-only'",
])
def test_placeholders_and_code_references_pass(line):
    assert pp.find_secrets("a.py", line) == []


def test_example_files_are_skipped():
    for path in [".env.example", "web/config.example", "web/.env.example"]:
        assert pp.find_secrets(path, f"K={AWS}") == []


def test_found_value_is_masked_to_four_chars():
    (_, masked), = pp.find_secrets("a.py", "k=" + AWS)
    assert masked == "AKIA****" and AWS not in masked
    problems = pp.scan_added_lines([("a.py", "k=" + AWS), ("a.py", "k=" + AWS)])
    assert len(problems) == 1 and AWS not in problems[0]


def test_overlapping_patterns_report_once():
    assert len(pp.find_secrets("a.py", "token=" + ANTHROPIC)) == 1


@pytest.mark.parametrize("path,expected", [
    (".env", True), ("web/.env", True), (".env.example", False), (".env.local", True), ("a/b.pem", True),
    ("c.KEY", True), ("x.p12", True), ("x.pfx", True), ("id_rsa", True), ("id_rsa.pub", True),
    ("my_secrets.txt", True), ("aws_credentials.json", True), ("secret-key-2026.csv", True),
    ("keyboard.py", False), ("web/app.py", False), ("docs/env.md", False),
])
def test_sensitive_filenames(path, expected):
    assert pp.is_sensitive_filename(path) is expected


def test_file_count_limit():
    assert pp.file_count_problems(100, 100) == []
    assert pp.file_count_problems(101, 100)


@pytest.mark.parametrize("url", [
    TEAM, "https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM", "git@github.com:encore-ai-campus/MLO01-FINAL-5TEAM.git",
    "ssh://git@github.com/encore-ai-campus/mlo01-final-5team.git", "HTTPS://GitHub.com/Encore-AI-Campus/MLO01-FINAL-5TEAM/",
    "https://user:pw@github.com/encore-ai-campus/MLO01-FINAL-5TEAM.git",
])
def test_team_remote_forms_are_allowed(url):
    assert pp.remote_problems(url, pp.allowed_remotes([])) == []


@pytest.mark.parametrize("url", [
    "https://github.com/someone/MLO01-FINAL-5TEAM.git", "git@github.com:encore-ai-campus/other.git",
    "https://gitlab.com/encore-ai-campus/MLO01-FINAL-5TEAM.git", "https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM-fork",
])
def test_other_remotes_are_rejected_and_extra_allow_works(url):
    assert pp.remote_problems(url, pp.allowed_remotes([]))
    assert pp.remote_problems(url, pp.allowed_remotes([url])) == []


def test_remote_problem_hides_url_credentials():
    msg = pp.remote_problems("https://user:pw@github.com/a/b.git", pp.allowed_remotes([]))[0]
    assert "pw" not in msg


# ---- git 연동(임시 저장소, bare 원격, 실제 push) ----

def git(cwd, *args, check=True):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=check)


@pytest.fixture
def repos(tmp_path):
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    git(tmp_path, "init", "--bare", "-b", "main", str(remote))
    git(tmp_path, "init", "-b", "main", str(work))
    for k, v in [("user.email", "a@b.c"), ("user.name", "t"), ("commit.gpgsign", "false")]:
        git(work, "config", k, v)
    git(work, "remote", "add", "origin", str(remote))
    (work / "README.md").write_text("hi\n")
    git(work, "add", "-A")
    git(work, "commit", "-m", "init")
    # 훅은 저장소 안의 스크립트를 부르므로 스크립트를 복사해 둔다. 허용 주소는 환경 변수 대신 훅 설치 뒤 설정 파일 없이 인자로 넣는다.
    (work / "harness").mkdir()
    (work / "harness" / "pre_push_check.py").write_text(SCRIPT.read_text(encoding="utf-8"), encoding="utf-8")
    (work / "harness" / "__init__.py").write_text("")
    return work, remote


def push(work, remote, *extra, env_allow=True):
    import os
    env = dict(os.environ, PRE_PUSH_ALLOWED_REMOTES=str(remote) if env_allow else "")
    git_env_cmd = ["git", "push", "origin", *extra]
    return subprocess.run(git_env_cmd, cwd=work, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)


def install(work):
    return subprocess.run([sys.executable, str(work / "harness" / "pre_push_check.py"), "--install"], cwd=work,
                          capture_output=True, text=True, encoding="utf-8", errors="replace")


def commit(work, files: dict, msg="c"):
    for name, text in files.items():
        p = work / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    git(work, "add", "-A")
    git(work, "commit", "-m", msg)


def test_install_check_and_refuse_to_overwrite(repos):
    work, _ = repos
    assert subprocess.run([sys.executable, str(work / "harness/pre_push_check.py"), "--check-installed"], cwd=work).returncode == 1
    assert install(work).returncode == 0
    assert subprocess.run([sys.executable, str(work / "harness/pre_push_check.py"), "--check-installed"], cwd=work).returncode == 0
    assert install(work).returncode == 0  # 다시 설치해도 됨
    hook = work / ".git" / "hooks" / "pre-push"
    hook.write_text("#!/bin/sh\nexit 0\n")
    result = install(work)
    assert result.returncode == 1 and hook.read_text() == "#!/bin/sh\nexit 0\n"
    assert subprocess.run([sys.executable, str(work / "harness/pre_push_check.py"), "--check-installed"], cwd=work).returncode == 1


def test_clean_push_new_branch_goes_through(repos):
    work, remote = repos
    install(work)
    git(work, "checkout", "-b", "agent/x")
    commit(work, {"web/app.py": "print(1)\n"})
    result = push(work, remote, "agent/x")
    assert result.returncode == 0, result.stderr
    assert "agent/x" in git(remote, "branch").stdout


def test_secret_in_added_line_blocks_push_and_masks(repos):
    work, remote = repos
    install(work)
    git(work, "checkout", "-b", "agent/x")
    commit(work, {"web/app.py": f"KEY = '{AWS}'\n"})
    result = push(work, remote, "agent/x")
    assert result.returncode != 0
    assert "AKIA****" in result.stderr and AWS not in result.stderr + result.stdout
    assert "agent/x" not in git(remote, "branch").stdout


def test_sensitive_file_blocks_even_if_removed_by_later_commit(repos):
    work, remote = repos
    install(work)
    git(work, "checkout", "-b", "agent/x")
    commit(work, {".env": "A=1\n"})
    assert push(work, remote, "agent/x").returncode != 0
    git(work, "rm", "-q", ".env")
    git(work, "commit", "-m", "rm")
    # 지우는 커밋은 문제 없지만, 올라가는 기록에 .env를 추가한 커밋이 남아 있어 계속 막힌다
    assert push(work, remote, "agent/x").returncode != 0


def test_file_count_limit_blocks(repos):
    work, remote = repos
    install(work)
    git(work, "checkout", "-b", "agent/x")
    commit(work, {f"d/f{i}.txt": "x\n" for i in range(101)})
    assert push(work, remote, "agent/x").returncode != 0


def test_second_push_checks_only_new_commits(repos):
    work, remote = repos
    git(work, "checkout", "-b", "agent/x")
    commit(work, {"web/a.py": f"K = '{AWS}'\n"})
    assert push(work, remote, "agent/x").returncode == 0  # 훅 없이 먼저 올림(점검 대상 아님)
    install(work)
    commit(work, {"web/b.py": "print(2)\n"})
    assert push(work, remote, "agent/x").returncode == 0  # 새 커밋만 본다
    commit(work, {"web/c.py": f"T = '{GHP}'\n"})
    assert push(work, remote, "agent/x").returncode != 0


def test_secret_added_while_resolving_merge_conflict_blocks(repos):
    work, remote = repos
    commit(work, {"web/conf.py": "A = 1\n"})
    git(work, "checkout", "-b", "side")
    commit(work, {"web/conf.py": "A = 2\n"})
    git(work, "checkout", "-b", "agent/x", "main")
    commit(work, {"web/conf.py": "A = 3\n"})
    install(work)
    git(work, "merge", "side", check=False)  # 충돌
    (work / "web/conf.py").write_text(f"A = 3\nKEY = '{AWS}'\n", encoding="utf-8")
    git(work, "add", "-A")
    git(work, "commit", "--no-edit")
    result = push(work, remote, "agent/x")
    assert result.returncode != 0 and "AKIA****" in result.stderr


def test_merged_commits_already_on_remote_are_not_rechecked(repos):
    work, remote = repos
    git(work, "checkout", "-b", "agent/x")
    commit(work, {"web/a.py": "print(1)\n"})
    assert push(work, remote, "agent/x").returncode == 0
    git(work, "checkout", "-q", "main")
    commit(work, {f"d/f{i}.txt": "x\n" for i in range(101)}, "main grows")
    assert push(work, remote, "main").returncode == 0  # 훅 없이 먼저 올림
    install(work)
    git(work, "checkout", "-q", "agent/x")
    git(work, "merge", "--no-edit", "main")
    assert push(work, remote, "agent/x").returncode == 0, push(work, remote, "agent/x").stderr


def git_env(remote):
    import os
    return dict(os.environ, PRE_PUSH_ALLOWED_REMOTES=str(remote))


def test_commits_fetched_from_another_remote_are_still_checked(repos, tmp_path):
    work, remote = repos
    other = tmp_path / "other.git"
    git(tmp_path, "init", "--bare", "-b", "main", str(other))
    git(work, "remote", "add", "other", str(other))
    git(work, "checkout", "-b", "agent/x")
    commit(work, {"web/a.py": f"K = '{AWS}'\n"})
    git(work, "push", "other", "agent/x")  # 팀 저장소가 아닌 곳에는 이미 올라가 있음(훅 없음)
    install(work)
    result = push(work, remote, "agent/x")
    assert result.returncode != 0 and "AKIA****" in result.stderr


def test_push_by_url_does_not_exclude_any_tracking_branch(repos):
    work, remote = repos
    git(work, "checkout", "-b", "agent/x")
    commit(work, {"web/a.py": f"K = '{AWS}'\n"})
    git(work, "push", "origin", "agent/x")  # 훅 없이 먼저 올려 원격 추적 브랜치를 만든다
    install(work)
    result = subprocess.run(["git", "push", str(remote), "agent/x:refs/heads/copy"], cwd=work, capture_output=True,
                            text=True, encoding="utf-8", errors="replace", env=git_env(remote))
    assert result.returncode != 0 and "AKIA****" in result.stderr


def test_file_limit_counts_union_of_all_refs_in_one_push(repos):
    work, remote = repos
    install(work)
    git(work, "add", "-A")
    git(work, "commit", "-m", "harness")  # 스크립트가 모든 브랜치에 있게 main에 먼저 담는다
    for name in ("a", "b"):
        git(work, "checkout", "-q", "-b", name, "main")
        commit(work, {f"d/{name}{i}.txt": "x\n" for i in range(55)})
    assert push(work, remote, "a").returncode == 0  # 하나씩은 상한 안
    assert push(work, remote, "b").returncode == 0
    git(work, "checkout", "-q", "-b", "c", "main")
    commit(work, {f"e/c{i}.txt": "x\n" for i in range(55)})
    git(work, "checkout", "-q", "-b", "d", "main")
    commit(work, {f"e/d{i}.txt": "x\n" for i in range(55)})
    assert push(work, remote, "c", "d").returncode != 0  # 합치면 110개


def test_hook_skips_with_warning_when_script_is_missing(repos):
    work, remote = repos
    install(work)
    git(work, "checkout", "-b", "agent/x")
    commit(work, {"web/a.py": f"K = '{AWS}'\n"})
    (work / "harness" / "pre_push_check.py").unlink()
    git(work, "add", "-A")
    git(work, "commit", "-m", "옛 브랜치처럼 스크립트 없음")
    result = push(work, remote, "agent/x")
    assert result.returncode == 0 and "점검 스크립트가 없어 건너뜀" in result.stderr


def test_wrong_remote_blocks_and_branch_delete_passes(repos):
    work, remote = repos
    install(work)
    git(work, "checkout", "-b", "agent/x")
    commit(work, {"web/app.py": "print(1)\n"})
    assert push(work, remote, "agent/x", env_allow=False).returncode != 0
    assert push(work, remote, "agent/x").returncode == 0
    assert push(work, remote, "--delete", "agent/x").returncode == 0


def test_main_reports_in_korean_with_exit_code(repos, capsys):
    work, remote = repos
    commit(work, {"a.py": f"K = '{AWS}'\n"})
    sha = git(work, "rev-parse", "HEAD").stdout.strip()
    import os
    old = os.getcwd()
    os.chdir(work)
    try:
        code = pp.main(["origin", "https://example.org/x.git"], stdin_text=f"refs/heads/b {sha} refs/heads/b {'0' * 40}\n")
    finally:
        os.chdir(old)
    err = capsys.readouterr().err
    assert code == 1 and "[차단]" in err and "팀 저장소와 다름" in err and "AKIA****" in err
