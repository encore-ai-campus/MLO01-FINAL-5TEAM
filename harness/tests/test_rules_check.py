from harness.rules_check import (
    COMMON_LIMIT, FILE_LIMIT, broken_rule_links, code_folders, folders_without_claude, folders_without_rules, missing_paths,
    referenced_paths, size_problems,
)

TEXT = "읽기: `harness/AGENTS.md`, 명령 `python -m pytest`, 파일 `ruff.toml`, 가짜 `docs/없는.md`, 패턴 `test_*.py`, 주소 `http://a/b`, 앵커 `harness/README.md#x`"


def test_referenced_paths_picks_only_path_like_tokens():
    assert referenced_paths(TEXT) == ["harness/AGENTS.md", "ruff.toml", "docs/없는.md", "harness/README.md"]


def test_missing_path_is_reported_and_existing_or_known_name_passes():
    existing = {"harness/AGENTS.md", "harness/README.md"}
    problems = missing_paths("ml/AGENTS.md", TEXT, lambda p: p in existing, frozenset({"ruff.toml"}))
    assert problems == ["ml/AGENTS.md: 적힌 경로 `docs/없는.md`가 저장소에 없다"]


def test_path_relative_to_the_document_folder_passes():
    assert missing_paths("ml/AGENTS.md", "`rec_model/x.py`", lambda p: p == "ml/rec_model/x.py") == []


def test_code_folders_group_web_by_service_and_skip_root_files():
    files = ["a.py", "ml/a.py", "ml/b/c.py", "web/manage.py", "web/store/v.py", "web/tests/t.py"]
    assert code_folders(files) == ["ml", "web/store", "web/tests"]


def test_folder_without_agents_is_reported():
    problems = folders_without_rules(["ml/a.py", "libs/b.py", "web/store/c.py"], ["ml/AGENTS.md"])
    assert [p.split(":")[0] for p in problems] == ["libs", "web/store"]
    assert folders_without_rules(["ml/a.py"], ["ml/AGENTS.md"]) == []


def test_size_limits_per_file_and_for_common_pair():
    ok = {"harness/AGENTS.md": 10_000, "harness/context.md": 9_000, "ml/AGENTS.md": FILE_LIMIT}
    assert size_problems(ok) == []
    assert len(size_problems({**ok, "ml/AGENTS.md": FILE_LIMIT + 1})) == 1
    big = {"harness/AGENTS.md": FILE_LIMIT, "harness/context.md": COMMON_LIMIT - FILE_LIMIT + 1}
    problems = size_problems(big)
    assert len(problems) == 1 and "합" in problems[0]


def test_antigravity_rule_link_to_missing_file_is_reported():
    text = "---\ntrigger: always_on\n---\n\n@[규칙](../../web/store/AGENTS.md)\n@[맥락](../../harness/context.md)\n"
    problems = broken_rule_links(".agents/rules/web-store.md", text, lambda p: p == "harness/context.md")
    assert problems == [".agents/rules/web-store.md: 불러오는 파일 `web/store/AGENTS.md`가 저장소에 없다"]


def test_rules_folder_without_claude_file_is_reported():
    agents = ["ml/AGENTS.md", "web/store/AGENTS.md"]
    assert folders_without_claude(agents, ["ml/CLAUDE.md"]) == [
        "web/store: AGENTS.md는 있지만 Claude Code가 읽는 CLAUDE.md가 없다"]
