"""하네스 규칙 파일 점검: 저장소 루트에서 `python harness/rules_check.py`.

세 가지를 확인하고, 문제마다 한 줄씩 출력한다. 하나라도 있으면 종료 코드 1이다.
  1. 폴더별 AGENTS.md와 harness/AGENTS.md에 백틱으로 적힌 저장소 경로가 실제로 없다
  2. 파이썬 파일이 있는 최상위 코드 폴더(web은 그 아래 서비스 폴더)에 AGENTS.md가 없다(하네스가 적용되지 않은 폴더)
  3. 규칙 파일이 크다: 파일 하나 12,000바이트, 공통 규칙과 팀 맥락의 합 20,000바이트 초과
     (Antigravity 한도인 파일당 24KB, 항상 적용 합 20,000토큰보다 여유 있게 잡은 값)
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

REPO_ROOT = Path(__file__).resolve().parent.parent
FILE_LIMIT = 12_000
COMMON_LIMIT = 20_000
COMMON_FILES = ("harness/AGENTS.md", "harness/context.md")
_BACKTICK = re.compile(r"`([^`\n]+)`")
_PATH_LIKE = re.compile(r"^[\w.\-/]+$")
_FILE_SUFFIXES = (".md", ".py", ".toml", ".json", ".yml", ".yaml", ".txt", ".sh", ".sql", ".csv")


# ---- 판단 (외부 호출 없음) ----

def referenced_paths(text: str) -> list[str]:
    """문서에 백틱으로 적힌 것 가운데 저장소 경로로 보이는 것(폴더 구분자가 있거나 파일 확장자로 끝남)을 돌려준다."""
    found = []
    for token in _BACKTICK.findall(text):
        token = token.split("#", 1)[0]
        if not token or not _PATH_LIKE.match(token) or token.startswith(("http", "/")) or token in (".", ".."):
            continue
        if "/" in token or token.endswith(_FILE_SUFFIXES):
            found.append(token)
    return found


def missing_paths(doc: str, text: str, exists, known_names: frozenset[str] = frozenset()) -> list[str]:
    """doc(저장소 기준 경로)의 문서 안 경로 가운데 저장소 루트 기준으로도, 문서가 있는 폴더 기준으로도 없는 것을 돌려준다.
    폴더 구분자가 없는 파일 이름(예: ruff.toml)은 저장소 어딘가에 그 이름의 파일이 있으면 통과한다."""
    folder = PurePosixPath(doc).parent.as_posix()
    problems = []
    for token in dict.fromkeys(referenced_paths(text)):
        local = token if folder in ("", ".") else f"{folder}/{token}"
        if "/" not in token and token in known_names:
            continue
        if not (exists(token.rstrip("/")) or exists(local.rstrip("/"))):
            problems.append(f"{doc}: 적힌 경로 `{token}`가 저장소에 없다")
    return problems


def code_folders(py_files: list[str]) -> list[str]:
    """파이썬 파일이 있는 최상위 폴더를 돌려준다. web은 그 아래 서비스 폴더(web/<이름>)를 돌려준다."""
    folders = set()
    for path in py_files:
        parts = PurePosixPath(path).parts
        if len(parts) < 2:
            continue
        if parts[0] == "web":
            if len(parts) >= 3:
                folders.add(f"web/{parts[1]}")
        else:
            folders.add(parts[0])
    return sorted(folders)


def folders_without_rules(py_files: list[str], agents_files: list[str]) -> list[str]:
    have = {PurePosixPath(a).parent.as_posix() for a in agents_files}
    return [f"{folder}: 파이썬 파일이 있지만 AGENTS.md가 없다(하네스가 적용되지 않은 폴더)"
            for folder in code_folders(py_files) if folder not in have]


def size_problems(sizes: dict[str, int]) -> list[str]:
    """규칙 파일별 바이트 수로 크기 문제를 돌려준다. 공통 규칙과 팀 맥락의 합도 본다."""
    problems = [f"{path}: {size:,}바이트로 파일 하나 기준 {FILE_LIMIT:,}바이트를 넘는다"
                for path, size in sorted(sizes.items()) if size > FILE_LIMIT]
    common = sum(sizes.get(path, 0) for path in COMMON_FILES)
    if common > COMMON_LIMIT:
        problems.append(f"공통 규칙과 팀 맥락의 합이 {common:,}바이트로 기준 {COMMON_LIMIT:,}바이트를 넘는다")
    return problems


# ---- 외부 연결: git과 파일 읽기 ----

def _tracked(*patterns: str) -> list[str]:
    result = subprocess.run(["git", "-c", "core.quotepath=false", "ls-files", "-z", "--cached", "--others",
                             "--exclude-standard", "--", *patterns], cwd=REPO_ROOT, capture_output=True, check=True)
    return sorted(name for name in result.stdout.decode("utf-8").split("\0") if name and (REPO_ROOT / name).is_file())


def _size(path: str) -> int:
    return len((REPO_ROOT / path).read_bytes().replace(b"\r\n", b"\n"))  # 줄바꿈 변환과 무관하게 센다


def run() -> list[str]:
    agents = [p for p in _tracked("AGENTS.md", "*/AGENTS.md", "*/*/AGENTS.md") if p != "AGENTS.md"]
    names = frozenset(PurePosixPath(p).name for p in _tracked("*"))
    problems = []
    for doc in agents:
        text = (REPO_ROOT / doc).read_text(encoding="utf-8")
        problems += missing_paths(doc, text, lambda rel: (REPO_ROOT / rel).exists(), names)
    problems += folders_without_rules(_tracked("*.py"), agents)
    sizes = {p: _size(p) for p in [*agents, "harness/context.md"] if (REPO_ROOT / p).is_file()}
    problems += size_problems(sizes)
    return problems


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    problems = run()
    for line in problems:
        print(f"경고 {line}")
    print(f"규칙 파일 점검: {'문제 ' + str(len(problems)) + '건' if problems else '문제 없음'}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
