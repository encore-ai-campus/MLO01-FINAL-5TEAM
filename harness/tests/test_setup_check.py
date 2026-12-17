from pathlib import Path

from harness import setup_check as sc


def make_env(tools=(), rc=None, files=(), texts=None, environ=None):
    rc = rc or {}
    texts = texts or {}
    calls = []

    def run(args):
        calls.append(args)
        key = " ".join(Path(a).name if i == 0 else a for i, a in enumerate(args))
        for pat, val in rc.items():
            if pat in key:
                return val
        return (None, "")

    env = sc.Env(
        root=Path("/repo"),
        environ=environ or {},
        which=lambda n: f"/bin/{n}" if n in tools else None,
        run=run,
        exists=lambda p: p.as_posix() in files,
        read_text=lambda p: texts[p.as_posix()],
    )
    return env, calls


def by_name(results):
    return {r.name: r for r in results}


def test_remote_forms_are_recognized_without_echoing_credentials():
    for url in ("https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM.git",
                "git@github.com:encore-ai-campus/MLO01-FINAL-5TEAM.git",
                "https://user:tok@github.com/encore-ai-campus/mlo01-final-5team"):
        assert sc.check_remote(url).status == sc.PASS
    bad = sc.check_remote("https://user:secret@github.com/someone/fork.git")
    assert bad.status == sc.FAIL and "secret" not in bad.detail
    assert sc.check_remote(None).status == sc.FAIL


def test_pre_push_missing_script_is_unknown_and_exit_codes_map():
    assert sc.check_pre_push(False, None).status == sc.UNKNOWN
    assert sc.check_pre_push(True, 0).status == sc.PASS
    assert sc.check_pre_push(True, 1).status == sc.FAIL
    assert sc.check_pre_push(True, None).status == sc.UNKNOWN


def test_keys_report_missing_names_but_never_values():
    r = sc.check_keys("x", ("A_KEY", "B_KEY"), {"A_KEY"}, "넣는다")
    assert r.status == sc.FAIL and "B_KEY" in r.detail and "A_KEY" not in r.detail
    assert sc.check_keys("x", ("A_KEY",), {"A_KEY"}, "").status == sc.PASS


def test_parse_env_keys_skips_empty_values_and_comments():
    text = "# c\nDISCORD_BOT_TO" + "KEN=abc\nEMPTY=\nexport PLANE_API_KEY='k'\nQUOTED=''\n"
    assert sc.parse_env_keys(text) == {"DISCORD_BOT_TOKEN", "PLANE_API_KEY"}


def test_discord_keys_match_install_guide_and_missing_channel_keys_fail():
    guide = (Path(sc.__file__).parent / "INSTALL.md").read_text(encoding="utf-8")
    # 토큰은 hermes gateway setup이 넣으므로 안내서에는 직접 채우는 세 이름만 적혀 있다.
    for k in ("DISCORD_ALLOWED_USERS", "DISCORD_ALLOWED_CHANNELS", "DISCORD_HOME_CHANNEL"):
        assert k in guide and k in sc.DISCORD_KEYS
    env, _ = make_env(environ={"DISCORD_BOT_TOKEN": "x", "DISCORD_ALLOWED_USERS": "1"})
    r = by_name(sc.run_checks(env))["Discord 설정"]
    assert r.status == sc.FAIL and "DISCORD_ALLOWED_CHANNELS" in r.detail and "DISCORD_HOME_CHANNEL" in r.detail


def test_agent_login_states():
    assert sc.check_agent_logins({}).status == sc.UNKNOWN
    assert sc.check_agent_logins({"claude": False, "codex": True}).status == sc.PASS
    assert sc.check_agent_logins({"claude": False}).status == sc.FAIL
    assert sc.check_agent_logins({"claude": None}).status == sc.UNKNOWN


def test_exit_code_is_one_only_when_something_failed():
    ok = [sc.Result("a", sc.PASS, ""), sc.Result("b", sc.UNKNOWN, "")]
    assert sc.exit_code(ok) == 0
    assert sc.exit_code(ok + [sc.Result("c", sc.FAIL, "")]) == 1


def test_run_checks_on_empty_pc_fails_commands_and_never_prints_values():
    env, _ = make_env()
    results = by_name(sc.run_checks(env))
    assert results["명령 git"].status == sc.FAIL
    assert results["명령 claude 또는 codex"].status == sc.FAIL
    assert results["Hermes 점검(hermes doctor)"].status == sc.UNKNOWN
    assert sc.exit_code(list(results.values())) == 1


def test_run_checks_on_ready_pc_passes_and_secret_values_stay_out_of_output():
    secret = "TOP-" + "SECRET-VALUE-123"
    home_env = "/home/u/.hermes/.env"
    env, calls = make_env(
        tools={"git", "python", "hermes", "claude"},
        rc={"remote get-url": (0, "https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM.git\n"),
            "--check-installed": (0, ""), "hermes doctor": (0, ""), "claude auth status": (0, "")},
        files={"/repo/harness/pre_push_check.py", "/repo/.claude/settings.json", "/repo/.codex/hooks.json", home_env},
        texts={home_env: f"DISCORD_BOT_TOKEN={secret}\nDISCORD_ALLOWED_USERS=1\nDISCORD_ALLOWED_CHANNELS=2\nDISCORD_HOME_CHANNEL=2\n"},
        environ={"HOME": "/home/u", "PLANE_API_KEY": secret, "PLANE_BASE_URL": "https://plane.example"},
    )
    results = sc.run_checks(env)
    named = by_name(results)
    assert all(r.status != sc.FAIL for r in results), [r for r in results if r.status == sc.FAIL]
    assert named["Discord 설정"].status == sc.PASS
    assert named["Plane 접속 정보"].status == sc.PASS
    assert sc.exit_code(results) == 0
    assert secret not in sc.format_results(results)
    assert ["codex", "login", "status"] not in calls  # 설치되지 않은 에이전트는 묻지 않는다


def test_codex_login_uses_login_status_command():
    env, calls = make_env(tools={"codex"}, rc={"codex login status": (1, "")})
    named = by_name(sc.run_checks(env))
    assert ["codex", "login", "status"] in calls
    assert named["코딩 에이전트 로그인"].status == sc.FAIL


def test_format_mentions_install_doc_only_when_failed():
    assert "INSTALL.md" in sc.format_results([sc.Result("a", sc.FAIL, "x")])
    assert "INSTALL.md" not in sc.format_results([sc.Result("a", sc.PASS, "x")])
