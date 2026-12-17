"""push 직전 점검(git pre-push 훅): 비밀값이 공개 저장소에 올라가기 전에 PC에서 막는다.

사용
  python harness/pre_push_check.py --install           현재 저장소에 pre-push 훅을 쓴다
  python harness/pre_push_check.py --check-installed   설치 여부 확인(종료 코드 0=설치됨, 1=안 됨)
  (훅이 부를 때)  pre_push_check.py <원격 이름> <원격 주소>  + 표준 입력(git이 넘기는 ref 줄들)

이번 push로 새로 올라가는 커밋의 "추가된 줄"과 "바뀐 파일 이름"만 본다. 네 가지를 점검한다.
  1. 비밀값 모양의 글자  2. 민감한 파일 이름  3. 바뀐 파일 수 상한  4. 원격 저장소 주소
하나라도 걸리면 이유를 한국어로 출력하고 종료 코드 1로 끝난다(push 중단). 알림은 보내지 않는다.

계층: 위쪽 "판단" 함수는 git을 부르지 않는 순수 함수이고, 아래쪽 "git 연동"만 git을 부른다.
"""
from __future__ import annotations

import argparse
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

TEAM_REMOTE = "github.com/encore-ai-campus/mlo01-final-5team"
DEFAULT_MAX_FILES = 100
HOOK_MARKER = "pre_push_check.py"
ZERO_SHA = "0" * 40

# ---- 판단 (git 호출 없음) ----

# (이름, 패턴). 앞에서부터 찾고 겹치는 자리는 한 번만 보고한다(sk-ant를 sk-보다 앞에).
SECRET_PATTERNS = [
    ("AWS 접근 키", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("GitHub 토큰", re.compile(r"\b(?:gh[pos]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{22,})")),
    ("Slack 토큰", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("Discord 웹훅 주소", re.compile(r"https://(?:ptb\.|canary\.)?discord(?:app)?\.com/api/webhooks/\d+/[\w-]+")),
    ("Slack 웹훅 주소", re.compile(r"https://hooks\.slack\.com/services/[A-Za-z0-9/]{20,}")),
    ("개인 키 머리줄", re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----")),
    ("Anthropic 키", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("OpenAI 키", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}")),
    ("Google API 키", re.compile(r"\bAIza[0-9A-Za-z_-]{35}")),
]
# password=값, "secret": "값", DB_TOKEN = '값' 꼴. 키 이름 뒤가 바로 [따옴표]와 =/: 여야 하므로 token_count= 같은 이름은 걸리지 않는다.
_ASSIGN = re.compile(
    r"""(?ix)
    [\w-]*(?:password|passwd|secret|token|api[_-]?key)["']?
    \s*(?::|(?<![=!<>])=(?!=))\s*
    (?P<q>["']?)(?P<val>[^\s"',;]{8,})""")
_PLACEHOLDER = re.compile(r"(?i)example|dummy|changeme|change_me|xxx|fake|placeholder|redacted|your[_-]|(?:ci|dev|test|local)[_-]only|^test[_-]|<[^>]*>|\$\{|\{\{")
_CODE_REFERENCE = re.compile(r"^(?:os\.environ|os\.getenv|getenv|environ|process\.env|secrets?\.|self\.|args\.|config\.|settings\.)")
_ATTR_ACCESS = re.compile(r"^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+$")
_PLAIN_WORD = re.compile(r"^[a-z_.\-]+$")


def mask(text: str) -> str:
    """걸린 값은 앞 4글자만 보이고 가린다."""
    return text[:4] + "****"


def _is_placeholder(text: str) -> bool:
    return bool(_PLACEHOLDER.search(text) or _CODE_REFERENCE.match(text))


def _assignment_value_is_secret(quote: str, value: str) -> bool:
    if _is_placeholder(value) or value[0] in "$<{?":  # ?는 셸의 ${VAR:?메시지} 꼴
        return False
    if any(c in value for c in "()[]"):  # 함수 호출, 인덱싱 같은 코드
        return False
    if _ATTR_ACCESS.match(value):  # settings.password 같은 속성 참조
        return False
    if not quote and _PLAIN_WORD.match(value):  # 따옴표 없는 소문자 단어(변수 이름으로 보임)
        return False
    return True


def is_example_file(path: str) -> bool:
    name = path.rsplit("/", 1)[-1].lower()
    return name.endswith(".example") or name.startswith(".env.example")


def find_secrets(path: str, line: str) -> list[tuple[str, str]]:
    """추가된 한 줄에서 비밀값 모양을 찾아 (종류, 가린 값) 목록으로 돌려준다."""
    if is_example_file(path):
        return []
    found: list[tuple[str, str]] = []
    spans: list[tuple[int, int]] = []

    def overlaps(a: int, b: int) -> bool:
        return any(a < e and s < b for s, e in spans)

    for kind, pattern in SECRET_PATTERNS:
        for m in pattern.finditer(line):
            if overlaps(*m.span()) or _is_placeholder(m.group(0)):
                continue
            spans.append(m.span())
            found.append((kind, mask(m.group(0))))
    for m in _ASSIGN.finditer(line):
        start, end = m.span("val")
        if overlaps(start, end) or not _assignment_value_is_secret(m.group("q"), m.group("val")):
            continue
        spans.append((start, end))
        found.append(("비밀번호·토큰 대입", mask(m.group("val"))))
    return found


def scan_added_lines(added: list[tuple[str, str]]) -> list[str]:
    """(파일, 추가된 줄) 목록에서 문제 문구를 만든다. 같은 파일·종류·값은 한 번만."""
    problems, seen = [], set()
    for path, line in added:
        for kind, masked in find_secrets(path, line):
            if (path, kind, masked) not in seen:
                seen.add((path, kind, masked))
                problems.append(f"비밀값으로 보이는 글자({kind}): {path} - {masked}")
    return problems


_SENSITIVE_NAME = re.compile(r"(?i)secret|credential|^id_rsa|\.(?:pem|key|p12|pfx)$")


def is_sensitive_filename(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    low = name.lower()
    if low == ".env" or (low.startswith(".env.") and not low.startswith(".env.example")):
        return True
    return bool(_SENSITIVE_NAME.search(name))


def sensitive_file_problems(paths: list[str]) -> list[str]:
    return [f"민감한 파일 이름: {p}" for p in sorted(set(paths)) if is_sensitive_filename(p)]


def file_count_problems(count: int, limit: int) -> list[str]:
    if count > limit:
        return [f"한 번에 바뀐 파일이 {count}개로 상한 {limit}개를 넘음"]
    return []


_GITHUB_URL = re.compile(
    r"^(?:https?://(?:[^/@]+@)?|ssh://(?:[^/@]+@)?|git@)github\.com[:/]+([^/\s]+)/([^/\s]+?)(?:\.git)?/*$", re.I)


def normalize_remote(url: str) -> str:
    """원격 주소를 비교용 한 가지 모양으로 바꾼다. GitHub 주소는 'github.com/소유자/저장소'(소문자)."""
    url = url.strip()
    m = _GITHUB_URL.match(url)
    if m:
        return f"github.com/{m.group(1)}/{m.group(2)}".lower()
    return re.sub(r"(?:\.git)?/*$", "", url.replace("\\", "/")).lower()


def allowed_remotes(extra: list[str]) -> set[str]:
    return {TEAM_REMOTE} | {normalize_remote(u) for u in extra if u.strip()}


def remote_problems(url: str, allowed: set[str]) -> list[str]:
    if normalize_remote(url) in allowed:
        return []
    return [f"push할 저장소 주소가 팀 저장소와 다름: {re.sub(r'//[^/@]*@', '//', url)}"]


# ---- git 연동 ----

def _git(args: list[str], cwd: str | None = None, check: bool = True) -> str:
    result = subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=cwd, capture_output=True, check=False)
    if check and result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} 실패: {result.stderr.decode('utf-8', 'replace').strip()}")
    return result.stdout.decode("utf-8", "replace")


def parse_ref_lines(text: str) -> list[tuple[str, str, str, str]]:
    refs = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 4:
            refs.append((parts[0], parts[1], parts[2], parts[3]))
    return refs


def _configured_remotes(cwd: str | None) -> set[str]:
    return set(_git(["remote"], cwd, check=False).split())


def new_commit_range(local_sha: str, remote_sha: str, cwd: str | None, remote_name: str | None = None) -> list[str]:
    """이번 push로 새로 올라가는 커밋을 고르는 git 인자.

    push 대상 원격(remote_name)의 추적 브랜치에 이미 있는 커밋(병합해 온 dev 커밋 포함)만 뺀다.
    다른 원격에서 받아 온 커밋은 팀 저장소에 올라간 적이 없으므로 빼지 않는다.
    원격 이름이 아니라 주소로 push하면(추적 브랜치가 없음) 아무것도 빼지 않는다.
    """
    exclude = ["--not", f"--remotes={remote_name}"] if remote_name and remote_name in _configured_remotes(cwd) else []
    if remote_sha != ZERO_SHA and subprocess.run(
            ["git", "cat-file", "-e", remote_sha + "^{commit}"], cwd=cwd, capture_output=True).returncode == 0:
        return [f"{remote_sha}..{local_sha}", *exclude]
    return [local_sha, *exclude]


def collect_changes(local_sha: str, remote_sha: str, cwd: str | None = None,
                    remote_name: str | None = None) -> tuple[list[tuple[str, str]], list[str], list[str]]:
    """(추가된 줄 [(파일, 줄)], 바뀐 파일 전체, 지워지지 않은 파일)을 돌려준다."""
    rng = new_commit_range(local_sha, remote_sha, cwd, remote_name)
    # 병합 커밋은 자동 병합 결과와 실제 결과의 차이(충돌을 손으로 고친 부분)를 본다.
    patch = _git(["log", "-p", "--remerge-diff", "-U0", "--no-color", "--format=", "--no-ext-diff", *rng], cwd)
    added, current = [], None
    for line in patch.splitlines():
        if line.startswith("+++ "):
            current = None if line == "+++ /dev/null" else line[6:]
        elif line.startswith("+") and current is not None:
            added.append((current, line[1:]))
    changed = [p for p in _git(["log", "--name-only", "--format=", *rng], cwd).splitlines() if p]
    kept = [p for p in _git(["log", "--name-only", "--format=", "--diff-filter=d", *rng], cwd).splitlines() if p]
    return added, sorted(set(changed)), sorted(set(kept))


def check_push(remote_url: str, ref_text: str, max_files: int, allowed: set[str], cwd: str | None = None,
               remote_name: str | None = None) -> list[str]:
    problems = remote_problems(remote_url, allowed)
    all_changed: set[str] = set()  # 한 번의 push에 든 모든 ref의 바뀐 경로 합집합
    for _local_ref, local_sha, _remote_ref, remote_sha in parse_ref_lines(ref_text):
        if local_sha == ZERO_SHA:  # 브랜치 삭제
            continue
        added, changed, kept = collect_changes(local_sha, remote_sha, cwd, remote_name)
        all_changed.update(changed)
        problems += sensitive_file_problems(kept)
        problems += scan_added_lines(added)
    problems += file_count_problems(len(all_changed), max_files)
    return list(dict.fromkeys(problems))


# ---- 훅 설치 ----

def hook_path(cwd: str | None = None) -> Path:
    raw = _git(["rev-parse", "--git-path", "hooks/pre-push"], cwd).strip()
    path = Path(raw)
    return path if path.is_absolute() else Path(cwd or ".").resolve() / path


def hook_script(script: Path, toplevel: Path) -> str:
    try:
        target = '"$(git rev-parse --show-toplevel)/%s"' % script.resolve().relative_to(toplevel.resolve()).as_posix()
    except ValueError:
        target = '"%s"' % script.resolve().as_posix()
    return (
        "#!/bin/sh\n"
        f"# {HOOK_MARKER}: push 직전 비밀값 점검(harness)\n"
        f"script={target}\n"
        'if [ ! -f "$script" ]; then\n'
        '  echo "[경고] 점검 스크립트가 없어 건너뜀: $script (이 브랜치에 harness가 없음)" >&2\n'
        "  exit 0\n"
        "fi\n"
        "for py in python3 python; do\n"
        '  if "$py" -c "import sys" >/dev/null 2>&1; then\n'
        '    exec "$py" "$script" "$@"\n'
        "  fi\n"
        "done\n"
        'echo "[차단] python을 찾을 수 없어 push 점검을 못 함" >&2\n'
        "exit 1\n")


def install_hook(cwd: str | None = None) -> tuple[bool, str]:
    path = hook_path(cwd)
    if path.exists() and HOOK_MARKER not in path.read_text(encoding="utf-8", errors="replace"):
        return False, f"다른 pre-push 훅이 이미 있어 덮어쓰지 않음: {path} (그 훅에서 이 스크립트를 부르도록 직접 합치세요)"
    toplevel = Path(_git(["rev-parse", "--show-toplevel"], cwd).strip())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(hook_script(Path(__file__), toplevel), encoding="utf-8", newline="\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return True, f"설치함: {path}"


def is_installed(cwd: str | None = None) -> bool:
    try:
        path = hook_path(cwd)
        return path.is_file() and HOOK_MARKER in path.read_text(encoding="utf-8", errors="replace")
    except (RuntimeError, OSError):
        return False


# ---- 진입점 ----

def main(argv: list[str] | None = None, stdin_text: str | None = None) -> int:
    ap = argparse.ArgumentParser(description="push 직전 비밀값·민감 파일·파일 수·원격 주소 점검")
    ap.add_argument("--install", action="store_true", help="현재 저장소에 pre-push 훅을 설치")
    ap.add_argument("--check-installed", action="store_true", help="설치 여부 확인(0=설치됨, 1=안 됨)")
    ap.add_argument("--max-files", type=int, default=int(os.environ.get("PRE_PUSH_MAX_FILES", DEFAULT_MAX_FILES)))
    ap.add_argument("--allow-remote", action="append", default=[], help="허용할 원격 주소 추가(여러 번 가능)")
    ap.add_argument("hook_args", nargs="*", help="git이 넘기는 <원격 이름> <원격 주소>")
    args = ap.parse_args(argv)
    if args.install:
        ok, message = install_hook()
        print(message, file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1
    if args.check_installed:
        installed = is_installed()
        print("pre-push 훅 설치됨" if installed else "pre-push 훅이 설치되지 않음")
        return 0 if installed else 1
    if len(args.hook_args) < 2:
        ap.error("훅으로 부를 때는 <원격 이름> <원격 주소>가 필요함")
    extra = args.allow_remote + [u for u in os.environ.get("PRE_PUSH_ALLOWED_REMOTES", "").split(",") if u]
    ref_text = sys.stdin.read() if stdin_text is None else stdin_text
    try:
        problems = check_push(args.hook_args[1], ref_text, args.max_files, allowed_remotes(extra), remote_name=args.hook_args[0])
    except RuntimeError as exc:
        print(f"[차단] push 점검을 끝내지 못함: {exc}", file=sys.stderr)
        return 1
    if problems:
        print("[차단] push를 중단합니다. 아래를 확인하세요.", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
