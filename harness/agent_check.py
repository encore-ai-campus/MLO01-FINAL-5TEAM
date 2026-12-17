"""에이전트 규칙 검사: 에이전트가 올린 PR(머리 브랜치가 `agent/`로 시작)이 작업 규칙을 지켰는지 git 기록으로 본다.

저장소 루트에서 쓴다. 표준 라이브러리만 쓴다.
  python harness/agent_check.py check --repo <PR 저장소> --base <기준 SHA> --head <머리 SHA> --author <로그인> --branch <브랜치>
      ① 보호 파일(규칙, 검사 설정, 워크플로, 의존성 목록)을 바꾸지 않았다
      ② 바꾼 파일이 PR 작성자 역할의 폴더 안이다(`harness/roles.json`)
      ③ 첫 커밋은 테스트 파일만 바꿨고, 그 뒤 커밋은 첫 커밋이 바꾼 테스트를 다시 바꾸지 않았다
  python harness/agent_check.py red-plan --repo <PR 저장소> --base <기준 SHA> --head <머리 SHA>
      첫 커밋의 테스트를 어느 시험 묶음으로 돌릴지 JSON으로 출력한다
  python harness/agent_check.py red-run --repo <첫 커밋 시점의 저장소> --plan <plan.json>
      ④ 첫 커밋 시점에서 그 테스트가 모두 실패하는지 본다(구현 전이므로 실패해야 한다).
         기준 브랜치 시점에 이미 있던 케이스는 회귀 테스트로 보고 판정에서 뺀다
  python harness/agent_check.py green-run --repo <PR 머리 시점의 저장소> --plan <plan.json>
      ⑤ 같은 계획의 테스트를 최종 코드에서 다시 돌려 모두 통과하는지 본다
문제가 하나라도 있으면 종료 코드 1이다. 에이전트 PR이 아니면 검사하지 않고 0으로 끝난다.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath

AGENT_BRANCH_PREFIX = "agent/"
ROLES_FILE = Path(__file__).resolve().parent / "roles.json"

# 바꾸면 하네스를 스스로 무력화할 수 있는 파일. 에이전트 규칙(harness/AGENTS.md 1장)과 같은 범위다.
PROTECTED = (
    "AGENTS.md", "**/AGENTS.md", "CLAUDE.md", "**/CLAUDE.md",
    ".claude/**", ".codex/**", ".agents/**", ".agent/**",
    "harness/**", ".github/**", ".pre-commit-config.yaml",
    "ruff.toml", "**/ruff.toml", ".ruff.toml", "**/.ruff.toml",
    ".gitattributes", "**/.gitattributes", ".gitmodules",
    "pyproject.toml", "**/pyproject.toml", "setup.py", "**/setup.py", "setup.cfg", "**/setup.cfg",
    "requirements*.txt", "**/requirements*.txt", "uv.lock", "**/uv.lock", "uv.toml", "**/uv.toml",
    "poetry.lock", "**/poetry.lock", "Pipfile", "**/Pipfile", "Pipfile.lock", "**/Pipfile.lock",
    "package.json", "**/package.json", "package-lock.json", "**/package-lock.json",
    "yarn.lock", "**/yarn.lock", "pnpm-lock.yaml", "**/pnpm-lock.yaml",
    ".importlinter", "**/.lint-baseline.json",
    "**/conftest.py", "pytest.ini", "**/pytest.ini", "tox.ini", "**/tox.ini",
    "tox.toml", "**/tox.toml", ".tox.toml", "**/.tox.toml",
    ".pytest.ini", "**/.pytest.ini", "pytest.toml", "**/pytest.toml", ".pytest.toml", "**/.pytest.toml",
)
TEST_GLOBS = ("**/tests/**", "**/test_*.py", "**/*_test.py", "**/*.test.cjs", "**/*.test.js")
_RUNNABLE = re.compile(r"(^|/)(test_[^/]*|[^/]*_test)\.py$")
_NODE_TEST = re.compile(r"\.test\.c?js$")  # Node 내장 시험 실행기로 돌리는 화면 JavaScript 테스트
_NODE_CASE = re.compile(r"""\b(?:it|test)(?:\.\w+)?\(\s*(['"`])((?:(?!\1).)*)\1""")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

# 첫 커밋 테스트를 돌리는 시험 묶음. 폴더 테스트 작업과 같은 위치·불러오기 경로를 쓴다.
# (묶음 이름, 경로 접두사, 실행 폴더, PYTHONPATH에 넣을 저장소 기준 폴더)
RED_GROUPS = (
    ("recommendation_api", "web/recommendation_api/", "web/recommendation_api",
     ("", "data-pipeline", "data-pipeline/data06", "web")),
    ("data", "data-pipeline/", "data-pipeline", ("data-pipeline",)),
    ("data", "ml/", "", ("data-pipeline",)),
    ("data", "mlops/", "", ()),
    # 공용 폴더. 다른 폴더가 `from libs.features... import`로 불러 쓰므로 저장소 루트를 불러오기 경로에 둔다.
    # 이 폴더들에는 기존 시험이 없어, 역할이 common뿐인 사람의 완료 기준 테스트는 libs/tests, scripts/tests 등에 둔다.
    ("data", "libs/", "", ("", "data-pipeline")),
    ("data", "scripts/", "", ("", "data-pipeline")),
    # 상점 웹. Django 테스트는 pytest-django로, 화면 JavaScript 테스트는 Node로 돈다.
    # 이 묶음만 시험용 PostgreSQL이 붙은 작업(agent-red-store)에서 돌린다.
    ("store", "web/store/", "web", ("web",)),
    ("store", "web/cartsite/", "web", ("web",)),
    ("store", "web/static/", "web", ("web",)),
    ("store", "web/templates/", "web", ("web",)),
    ("store", "web/tests/", "web", ("web",)),
)
STORE_GROUP = "store"
STORE_ENV = {"DJANGO_SETTINGS_MODULE": "cartsite.settings"}


# ---- 판단 (외부 호출 없음) ----

def glob_to_regex(glob: str) -> re.Pattern:
    """`**`(폴더 여러 단계)와 `*`(한 단계 안)만 아는 글롭을 정규식으로 바꾼다. 대소문자는 가리지 않는다."""
    out, i = "", 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif glob.startswith("**", i):
            out, i = out + ".*", i + 2
        elif glob[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif glob[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(glob[i]), i + 1
    return re.compile(f"^{out}$", re.IGNORECASE)


def matches_any(path: str, globs) -> bool:
    return any(glob_to_regex(g).match(path) for g in globs)


def in_scope(path: str, scopes) -> bool:
    """경로가 범위 폴더와 같거나 그 아래인지 본다(web 과 web2 는 다르다).
    대소문자를 가린다. PR 검사가 도는 Linux에서는 Web/과 web/이 다른 폴더이기 때문이다."""
    p = path
    for scope in scopes:
        s = scope.strip("/")
        if s and (p == s or p.startswith(f"{s}/")):
            return True
    return False


def is_test_file(path: str) -> bool:
    return matches_any(path, TEST_GLOBS) and not matches_any(path, PROTECTED)


def protected_problems(changed) -> list[str]:
    return [f"{p}: 보호 파일(규칙·검사 설정·워크플로·의존성 목록)은 에이전트가 바꿀 수 없다"
            for p in changed if matches_any(p, PROTECTED)]


def role_scopes(author: str, roles: dict) -> tuple[list[str], str | None]:
    """PR 작성자 로그인으로 바꿀 수 있는 폴더 목록을 찾는다. 찾지 못하면 (빈 목록, 이유)."""
    members = {k.lower(): v for k, v in roles.get("members", {}).items()}
    names = members.get(author.lower())
    if not names:
        return [], f"PR 작성자 `{author}`의 역할이 `harness/roles.json`에 없다. 범위를 확인할 수 없다"
    scopes, unknown = [], []
    for name in names:
        if name in roles.get("roles", {}):
            scopes += roles["roles"][name]
        else:
            unknown.append(name)
    if unknown:
        return [], f"`harness/roles.json`에 없는 역할 이름: {', '.join(unknown)}"
    return scopes, None


def scope_problems(changed, scopes) -> list[str]:
    return [f"{p}: 역할 폴더({', '.join(scopes)}) 밖의 파일이다"
            for p in changed if not matches_any(p, PROTECTED) and not in_scope(p, scopes)]


def first_commit_problems(first_changed) -> list[str]:
    if not first_changed:
        return ["첫 커밋이 바꾼 파일이 없다. 첫 커밋에는 완료 기준 테스트만 넣는다"]
    problems = [f"{p}: 첫 커밋에 테스트가 아닌 파일이 있다. 첫 커밋에는 완료 기준 테스트만 넣는다"
                for p in first_changed if not is_test_file(p)]
    if not any(_RUNNABLE.search(p) or _NODE_TEST.search(p) for p in first_changed):
        problems.append("첫 커밋에 돌릴 수 있는 테스트 파일(test_*.py, *_test.py, *.test.cjs, *.test.js)이 없다")
    return problems


def locked_problems(later_commits, locked) -> list[str]:
    """later_commits: [(SHA, 바꾼 파일 목록)]. 첫 커밋이 바꾼 파일(잠긴 테스트)을 다시 바꾸면 문제다."""
    lock = {p.lower() for p in locked}
    return [f"{p}: 잠긴 테스트를 커밋 {sha[:7]}에서 다시 바꿨다"
            for sha, changed in later_commits for p in changed if p.lower() in lock]


def merge_edit_problems(merges) -> list[str]:
    """merges: [(병합 커밋 SHA, 경로, 병합 결과 내용 id, [부모마다의 내용 id])].
    병합 결과가 어느 부모와도 다르면 병합(충돌 해결) 중에 잠긴 테스트를 고친 것이다."""
    return [f"{path}: 잠긴 테스트를 병합 커밋 {sha[:7]}에서 고쳤다(충돌 해결 중 수정)"
            for sha, path, blob, parents in merges if blob not in parents]


def safe_line(text: str) -> str:
    """PR이 정한 파일 이름이 줄바꿈 등으로 러너의 워크플로 명령처럼 읽히지 않게 제어 문자를 글자로 바꾼다."""
    return _CONTROL.sub(lambda m: f"\\x{ord(m.group()):02x}", text)


def red_plan(test_files, existing=None) -> dict:
    """첫 커밋의 테스트 파일을 시험 묶음별로 나눈다. 돌릴 수 없는 파일은 unsupported에 이유와 함께 넣는다.

    existing: {파일 경로: 기준 브랜치 시점에 그 파일에 이미 있던 케이스 이름 목록}. 구현 전 실패 판정에서 뺀다."""
    existing = existing or {}
    runs: dict[str, dict] = {}
    unsupported = []
    for path in test_files:
        is_py = bool(_RUNNABLE.search(path))
        is_node = bool(_NODE_TEST.search(path))
        if not is_py and not is_node:
            continue  # 테스트 보조 파일(자료, 도우미 모듈)은 돌릴 대상이 아니다.
        group = next((g for g in RED_GROUPS if path.startswith(g[1])), None)
        if group is None:
            what = "테스트" if is_py else "화면 JavaScript 테스트"
            unsupported.append(f"{path}: 이 폴더의 {what}를 돌릴 환경이 PR 검사에 없다")
            continue
        name, prefix, cwd, paths = group
        # 파일마다 따로 돌려, 파일마다 테스트가 수집됐고 모두 실패했는지 본다.
        runs[path] = {"group": name, "cwd": cwd, "pythonpath": list(paths), "path": path,
                      "tool": "pytest" if is_py else "node",
                      "env": dict(STORE_ENV) if name == STORE_GROUP and is_py else {},
                      "files": [PurePosixPath(path).relative_to(cwd).as_posix() if cwd else path],
                      "existing": sorted(existing.get(path, []))}
    return {"runs": list(runs.values()), "unsupported": unsupported,
            "groups": sorted({r["group"] for r in runs.values()})}


def source_case_keys(path: str, source: str) -> list[str]:
    """테스트 파일 원문에서 케이스 이름만 모은다(코드는 실행하지 않는다).

    Python은 `함수` 또는 `클래스.함수`, Node는 test('이름')·it('이름')의 이름이다. 파라미터가 붙은 이름은 `[` 앞까지 본다."""
    if _NODE_TEST.search(path):
        return sorted({m.group(2) for m in _NODE_CASE.finditer(source)})
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    keys: set[str] = set()

    def walk(body, cls: str) -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                keys.add(f"{cls}.{node.name}" if cls else node.name)
            elif isinstance(node, ast.ClassDef):
                walk(node.body, node.name)

    walk(tree.body, "")
    return sorted(keys)


def case_key(path: str, full_name: str) -> str:
    """시험 결과의 케이스 이름('분류::이름')을 source_case_keys와 같은 모양으로 바꾼다."""
    classname, _, name = full_name.partition("::")
    if _NODE_TEST.search(path):
        return name
    last = classname.split(".")[-1]
    cls = "" if last == PurePosixPath(path).stem else last
    base = name.split("[", 1)[0]
    return f"{cls}.{base}" if cls else base


def drop_existing(cases, entry: dict) -> tuple[list, int]:
    """기준 시점에 이미 있던 케이스를 뺀다(회귀 테스트로 본다). (남은 케이스, 뺀 수)."""
    existing = set(entry.get("existing") or [])
    path = entry.get("path") or ""
    kept = [c for c in cases if case_key(path, c[0]) not in existing]
    return kept, len(cases) - len(kept)


def judge_red(rc: int, cases, label: str, dropped: int = 0) -> list[str]:
    """pytest 종료 코드와 테스트별 결과(이름, 결과)로 '구현 전에 모두 실패했는가'를 판정한다.
    dropped: 기준 시점에 이미 있던 케이스라 cases에서 뺀 수."""
    if rc in (2, 3, 4):
        return [f"{label}: 테스트를 불러오지 못했다(불러오기 오류). 실패가 아니라 시험 파일이 깨진 것이다. "
                "아직 없는 코드는 테스트 함수 안에서 불러온다"]
    if dropped and not cases:
        return [f"{label}: 새 완료 기준 테스트가 없다. 이 파일의 케이스는 모두 기준 브랜치에 이미 있던 것이다"]
    if rc == 5 or not cases:
        return [f"{label}: 돌린 테스트가 없다"]
    problems = [f"{label}: `{name}`이 구현 전인데 이미 통과한다. 완료 기준을 확인하지 못하는 테스트다"
                for name, result in cases if result == "passed"]
    problems += [f"{label}: `{name}`이 건너뛰어졌다. 환경이 없어 실패 여부를 확인하지 못했다"
                 for name, result in cases if result == "skipped"]
    problems += [f"{label}: `{name}`이 테스트 본문이 돌기 전 준비 단계에서 오류가 났다. "
                 "완료 기준을 확인해서 실패한 것인지 알 수 없다"
                 for name, result in cases if result == "error"]
    if not dropped and rc not in (0, 1):
        problems.append(f"{label}: pytest가 예상하지 못한 종료 코드 {rc}로 끝났다")
    return problems


def judge_green(rc: int, cases, label: str) -> list[str]:
    """최종 코드에서 '잠긴 테스트 파일의 케이스가 모두 통과했는가'를 판정한다."""
    if rc in (2, 3, 4):
        return [f"{label}: 최종 코드에서 테스트를 불러오지 못했다(불러오기 오류)"]
    if rc == 5 or not cases:
        return [f"{label}: 최종 코드에서 수집된 테스트가 없다"]
    problems = [f"{label}: `{name}`이 최종 코드에서 실패한다" for name, result in cases if result == "failed"]
    problems += [f"{label}: `{name}`이 최종 코드에서 준비 단계 오류가 났다" for name, result in cases if result == "error"]
    problems += [f"{label}: `{name}`이 최종 코드에서 건너뛰어졌다. 통과를 확인하지 못했다"
                 for name, result in cases if result == "skipped"]
    if not problems and rc != 0:
        problems.append(f"{label}: 테스트 실행기가 예상하지 못한 종료 코드 {rc}로 끝났다")
    return problems


def junit_cases(xml_text: str) -> list[tuple[str, str]]:
    """pytest junit XML에서 (테스트 이름, passed|failed|skipped|error)를 뽑는다.

    error는 테스트 본문이 돌기 전 준비 단계(fixture 등)에서 난 오류다. 본문의 실패(failure)가 함께 있으면 실패로 센다.
    """
    cases = []
    for case in ET.fromstring(xml_text).iter("testcase"):
        tags = {child.tag for child in case}
        if "skipped" in tags:
            result = "skipped"
        elif "failure" in tags:
            result = "failed"
        elif "error" in tags:
            result = "error"
        else:
            result = "passed"
        cases.append((f"{case.get('classname', '')}::{case.get('name', '')}", result))
    return cases


# Node junit의 <failure type=...> 가운데 테스트 본문이 실패한 경우. 나머지(hookFailed, cancelledByParent 등)는 준비 단계 오류나
# 취소라서 본문이 실패한 것이 아니다(Node 24에서 testCodeFailure, testTimeoutFailure, hookFailed를 직접 확인했다).
_NODE_BODY_FAILURES = {"testCodeFailure", "testTimeoutFailure", "subtestsFailed"}


def _node_result(case) -> str:
    skipped = case.find("skipped") is not None
    if skipped:
        return "skipped"
    bad = [c for c in case if c.tag in ("failure", "error")]
    if not bad:
        return "passed"
    if all(c.tag == "failure" and c.get("type") in _NODE_BODY_FAILURES for c in bad):
        return "failed"
    return "error"


def node_cases(xml_text: str) -> tuple[list[tuple[str, str]], bool]:
    """Node 시험 실행기 junit XML에서 (테스트 이름, 결과)와 '파일을 불러오지 못했는가'를 뽑는다.

    Node는 파일을 불러오다 죽으면 파일 이름을 이름으로 한 테스트 하나를 실패로 적는다.
    이것은 시험 결과가 아니라 불러오기 오류다. 시험이 하나도 없는 파일은 같은 이름으로 통과로 적히므로 뺀다.
    hook(beforeEach 등) 실패와 부모 취소는 본문 실패가 아니라 error로 센다.
    """
    cases, load_error = [], False
    for case in ET.fromstring(xml_text).iter("testcase"):
        name, file = case.get("name") or "", (case.get("file") or "").replace("\\", "/")
        file_level = bool(name) and (name == case.get("file") or name.replace("\\", "/") == file
                                     or ("/" not in name and file.rsplit("/", 1)[-1] == name))
        if file_level:
            load_error = load_error or any(c.tag in ("failure", "error") for c in case)
            continue
        cases.append((f"{case.get('classname', '')}::{name}", _node_result(case)))
    return cases, load_error


# ---- 외부 연결: git과 pytest ----

def _git(repo: str, *args: str) -> str:
    result = subprocess.run(["git", "-C", repo, "-c", "core.quotepath=false", *args],
                            capture_output=True, check=True)
    return result.stdout.decode("utf-8")


def _changed(repo: str, old: str, new: str) -> list[str]:
    out = _git(repo, "diff", "--no-renames", "--no-ext-diff", "--no-textconv", "--name-only", "-z", old, new)
    return [p for p in out.split("\0") if p]


def _line(repo: str, base: str, head: str) -> tuple[str, list[list[str]]]:
    """갈림점과, 그 뒤 머리 줄기의 커밋을 오래된 것부터 [SHA, 부모...] 형태로 돌려준다."""
    merge_base = _git(repo, "merge-base", base, head).strip()
    out = _git(repo, "rev-list", "--reverse", "--first-parent", "--parents", f"{merge_base}..{head}")
    return merge_base, [line.split() for line in out.splitlines() if line.strip()]


def pr_commits(repo: str, base: str, head: str) -> list[list[str]]:
    """PR이 가진 모든 커밋(기준 브랜치에서 닿는 커밋은 제외)을 오래된 것부터 [SHA, 부모...]로 돌려준다.
    다른 브랜치를 병합해 들어온 옆줄 커밋도 포함하고, 기준 브랜치를 병합해 들어온 커밋은 빠진다."""
    out = _git(repo, "rev-list", "--reverse", "--topo-order", "--parents", f"{base}..{head}")
    return [line.split() for line in out.splitlines() if line.strip()]


def branch_commits(repo: str, base: str, head: str) -> tuple[str, list[str]]:
    """갈림점과, 그 뒤 머리 줄기의 커밋(오래된 것부터, 병합 커밋 제외)을 돌려준다."""
    merge_base, line = _line(repo, base, head)
    return merge_base, [c[0] for c in line if len(c) == 2]


def _blob(repo: str, commit: str, path: str) -> str | None:
    out = _git(repo, "ls-tree", "-z", commit, "--", path)
    return out.split("\t", 1)[0].split()[2] if out else None


def merge_edits(repo: str, base: str, head: str, locked) -> list[tuple]:
    """PR의 병합 커밋(옆줄 포함)마다 잠긴 테스트의 내용 id를 병합 결과와 부모들에서 읽는다."""
    merges = [c for c in pr_commits(repo, base, head) if len(c) > 2]
    return [(c[0], path, _blob(repo, c[0], path), [_blob(repo, p, path) for p in c[1:]])
            for c in merges for path in locked]


def run_check(args) -> list[str]:
    if not args.branch.startswith(AGENT_BRANCH_PREFIX):
        return []
    merge_base, shas = branch_commits(args.repo, args.base, args.head)
    if not shas:
        return ["기준 브랜치 뒤에 커밋이 없다"]
    changed = _changed(args.repo, merge_base, args.head)
    roles = json.loads(Path(args.roles).read_text(encoding="utf-8"))
    scopes, why = role_scopes(args.author, roles)
    problems = protected_problems(changed)
    problems += [why] if why else scope_problems(changed, scopes)
    first = _changed(args.repo, f"{shas[0]}^", shas[0])
    problems += first_commit_problems(first)
    # 첫 부모 줄기뿐 아니라 병합으로 들어온 옆줄 커밋도 본다. 기준 브랜치를 병합해 들어온 커밋은 pr_commits가 뺀다.
    later = [(c[0], _changed(args.repo, f"{c[0]}^", c[0])) for c in pr_commits(args.repo, args.base, args.head)
             if len(c) == 2 and c[0] != shas[0]]
    problems += locked_problems(later, first)
    problems += merge_edit_problems(merge_edits(args.repo, args.base, args.head, first))
    return problems


def _existing_cases(repo: str, merge_base: str, tests) -> dict[str, list[str]]:
    """첫 커밋이 바꾼 테스트 파일마다 기준(갈림점) 시점에 이미 있던 케이스 이름을 모은다."""
    found = {}
    for path in tests:
        result = subprocess.run(["git", "-C", repo, "show", f"{merge_base}:{path}"], capture_output=True)
        if result.returncode == 0:
            found[path] = source_case_keys(path, result.stdout.decode("utf-8", "replace"))
    return found


def run_plan(args) -> dict:
    merge_base, shas = branch_commits(args.repo, args.base, args.head)
    if not shas:
        return {"first_commit": "", "runs": [], "unsupported": ["기준 브랜치 뒤에 커밋이 없다"], "groups": []}
    first = shas[0]
    tests = [p for p in _changed(args.repo, f"{first}^", first) if is_test_file(p)]
    plan = red_plan(tests, _existing_cases(args.repo, merge_base, tests))
    if not plan["runs"] and not plan["unsupported"]:
        plan["unsupported"].append("첫 커밋에 돌릴 수 있는 테스트 파일이 없다")
    return {"first_commit": first, **plan}


def _run_pytest(repo: Path, entry: dict) -> tuple[int, list]:
    cwd = repo / entry["cwd"] if entry["cwd"] else repo
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(str(repo / p) if p else str(repo) for p in entry["pythonpath"])
    env.update(entry.get("env") or {})
    # 같은 작업 폴더에서 구현 전·후를 이어 돌리므로 컴파일 캐시(.pyc)를 남기지 않는다.
    # 크기가 같은 파일이 1초 안에 바뀌면 파이썬이 예전 캐시를 그대로 써 이전 코드로 판정하기 때문이다.
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "junit.xml"
        cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={report}", *entry["files"]]
        print("+", " ".join(cmd), f"(실행 폴더: {entry['cwd'] or '저장소 루트'})", flush=True)
        rc = subprocess.run(cmd, cwd=cwd, env=env).returncode
        cases = junit_cases(report.read_text(encoding="utf-8")) if report.exists() else []
    return rc, cases


def _run_node(repo: Path, entry: dict) -> tuple[int, list]:
    cwd = repo / entry["cwd"] if entry["cwd"] else repo
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "junit.xml"
        cmd = ["node", "--test", "--test-reporter=junit", f"--test-reporter-destination={report}", *entry["files"]]
        print("+", " ".join(cmd), f"(실행 폴더: {entry['cwd'] or '저장소 루트'})", flush=True)
        rc = subprocess.run(cmd, cwd=cwd).returncode
        cases, load_error = node_cases(report.read_text(encoding="utf-8")) if report.exists() else ([], False)
    # 파일을 불러오지 못한 경우를 pytest의 불러오기 오류(종료 코드 2)와 같게 다룬다.
    return (2 if load_error else rc), cases


def _entries(args, plan: dict) -> list[dict]:
    # 상점 웹은 시험용 DB가 붙은 작업이 따로 돌린다(--only-store). 다른 묶음 작업은 --skip-store로 뺀다.
    return [e for e in plan["runs"]
            if not (args.only_store and e["group"] != STORE_GROUP) and not (args.skip_store and e["group"] == STORE_GROUP)]


def _label(entry: dict) -> str:
    return entry.get("path") or f"{entry['group']} 묶음"


def run_red(args) -> list[str]:
    plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    problems = [] if args.only_store else [f"확인 못 함: {line}" for line in plan["unsupported"]]
    for entry in _entries(args, plan):
        runner = _run_node if entry.get("tool") == "node" else _run_pytest
        rc, cases = runner(Path(args.repo).resolve(), entry)
        kept, dropped = drop_existing(cases, entry)
        problems += judge_red(rc, kept, _label(entry), dropped)
    return problems


def run_green(args) -> list[str]:
    """같은 계획의 테스트 파일을 PR 머리(최종 코드)에서 파일 전체로 돌려 모두 통과하는지 본다(기존 케이스 포함)."""
    plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    problems = []
    for entry in _entries(args, plan):
        runner = _run_node if entry.get("tool") == "node" else _run_pytest
        rc, cases = runner(Path(args.repo).resolve(), entry)
        problems += judge_green(rc, cases, _label(entry))
    return problems


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="에이전트 PR 규칙 검사")
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check")
    plan = sub.add_parser("red-plan")
    for p in (check, plan):
        p.add_argument("--repo", default=".")
        p.add_argument("--base", required=True)
        p.add_argument("--head", required=True)
    check.add_argument("--author", required=True)
    check.add_argument("--branch", required=True)
    check.add_argument("--roles", default=str(ROLES_FILE))
    for name in ("red-run", "green-run"):
        run = sub.add_parser(name)
        run.add_argument("--repo", default=".")
        run.add_argument("--plan", required=True)
        scope = run.add_mutually_exclusive_group()
        scope.add_argument("--only-store", action="store_true", help="상점 웹 묶음만 돌린다(시험용 DB가 붙은 작업)")
        scope.add_argument("--skip-store", action="store_true", help="상점 웹 묶음을 뺀다")
    return parser


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = _parser().parse_args(argv)
    if args.command == "red-plan":
        print(json.dumps(run_plan(args), ensure_ascii=False))
        return 0
    if args.command == "check" and not args.branch.startswith(AGENT_BRANCH_PREFIX):
        print(f"에이전트 PR이 아니다(브랜치가 `{AGENT_BRANCH_PREFIX}`로 시작하지 않음). 검사하지 않는다.")
        return 0
    problems = {"check": run_check, "red-run": run_red, "green-run": run_green}[args.command](args)
    for line in problems:
        print(f"문제 {safe_line(line)}")
    print(f"에이전트 규칙 검사({args.command}): {'문제 ' + str(len(problems)) + '건' if problems else '문제 없음'}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
