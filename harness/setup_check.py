"""팀원 PC 설치 상태 점검.

사용법(저장소 루트에서):
  python harness/setup_check.py

항목마다 [통과] [실패] [확인 못 함] 중 하나와 고치는 방법 한 줄을 보여 준다.
실패가 하나라도 있으면 종료 코드 1, 아니면 0이다.
환경 변수와 설정 파일은 값이 있는지만 보고 값은 출력하지 않는다.

계층: 각 점검의 판단은 순수 함수(check_*), 명령 실행과 파일 읽기는 Env 안의 함수로
주입한다. 시험은 가짜 Env로 판단 함수와 점검 목록을 확인한다.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Optional

PASS = "통과"
FAIL = "실패"
UNKNOWN = "확인 못 함"

TEAM_REPO = "encore-ai-campus/mlo01-final-5team"
INSTALL_DOC = "harness/INSTALL.md"

# 값이 있어야 하는 설정. 이름은 설치 안내서와 같다.
DISCORD_KEYS = ("DISCORD_BOT_TOKEN", "DISCORD_ALLOWED_USERS", "DISCORD_ALLOWED_CHANNELS", "DISCORD_HOME_CHANNEL")
PLANE_KEYS = ("PLANE_API_KEY", "PLANE_BASE_URL")


@dataclass(frozen=True)
class Result:
    name: str
    status: str
    detail: str  # 통과면 상태 설명, 실패·확인 못 함이면 고치는 방법 한 줄


# 명령 실행 결과: (종료 코드, 출력). 실행하지 못했으면 종료 코드가 None.
RunResult = tuple[Optional[int], str]


@dataclass
class Env:
    """바깥 세계와 닿는 부분. 시험에서는 가짜로 바꿔 끼운다."""

    root: Path
    environ: Mapping[str, str]
    which: Callable[[str], Optional[str]]
    run: Callable[[list[str]], RunResult]
    exists: Callable[[Path], bool]
    read_text: Callable[[Path], str]


# ---------- 판단 함수(순수) ----------

def check_command(name: str, found: bool, fix: str) -> Result:
    if found:
        return Result(f"명령 {name}", PASS, "설치됨")
    return Result(f"명령 {name}", FAIL, fix)


def normalize_remote(url: str) -> str:
    """원격 주소를 'owner/repo' 소문자 꼴로 줄인다. 자격 증명은 버린다."""
    m = re.search(r"github\.com[:/]+([^/]+)/([^/]+?)(?:\.git)?/?$", url.strip(), re.I)
    return f"{m.group(1)}/{m.group(2)}".lower() if m else ""


def check_remote(url: Optional[str]) -> Result:
    name = "저장소 원격 주소"
    if not url:
        return Result(name, FAIL, "원격 origin이 없다. 안내서 2장대로 팀 저장소를 clone한다")
    if normalize_remote(url) == TEAM_REPO:
        return Result(name, PASS, "팀 저장소")
    return Result(name, FAIL, "origin이 팀 저장소가 아니다. 안내서 2장대로 팀 저장소를 새로 clone한다")


def check_pre_push(script_exists: bool, rc: Optional[int]) -> Result:
    name = "push 전 비밀값 점검 설치"
    fix = "python harness/pre_push_check.py --install"
    if not script_exists:
        return Result(name, UNKNOWN, "harness/pre_push_check.py가 아직 없다. 최신 dev를 받은 뒤 다시 돌린다")
    if rc == 0:
        return Result(name, PASS, "설치됨")
    if rc == 1:
        return Result(name, FAIL, fix)
    return Result(name, UNKNOWN, "설치 여부를 읽지 못했다. 직접 실행: python harness/pre_push_check.py --check-installed")


def check_file_present(name: str, present: bool, fix: str) -> Result:
    return Result(name, PASS, "있음") if present else Result(name, FAIL, fix)


def check_keys(name: str, keys: tuple[str, ...], have: set[str], fix: str) -> Result:
    missing = [k for k in keys if k not in have]
    if not missing:
        return Result(name, PASS, "필요한 값이 모두 있음(값은 보여 주지 않음)")
    return Result(name, FAIL, f"{', '.join(missing)} 없음. {fix}")


def check_exit_code(name: str, rc: Optional[int], ok_msg: str, fix: str) -> Result:
    if rc is None:
        return Result(name, UNKNOWN, "명령을 실행하지 못했다. 직접 실행해 확인한다: " + fix)
    return Result(name, PASS, ok_msg) if rc == 0 else Result(name, FAIL, fix)


def check_agent_logins(states: Mapping[str, Optional[bool]]) -> Result:
    """states: 설치된 코딩 에이전트 이름 -> 로그인 여부(True/False, 모르면 None)."""
    name = "코딩 에이전트 로그인"
    if not states:
        return Result(name, UNKNOWN, "설치된 코딩 에이전트가 없어 확인하지 않았다")
    if any(v is True for v in states.values()):
        ok = ", ".join(k for k, v in states.items() if v is True)
        return Result(name, PASS, f"로그인됨: {ok}")
    if any(v is None for v in states.values()):
        return Result(name, UNKNOWN, "상태를 읽지 못했다. 직접 실행: claude auth status 또는 codex login status")
    return Result(name, FAIL, "로그인이 필요하다. claude 또는 codex를 실행해 구독 계정으로 로그인한다")


# ---------- 값 모으기(바깥 세계와 닿음) ----------

def hermes_home_candidates(env: Env) -> list[Path]:
    cands: list[Path] = []
    if env.environ.get("HERMES_HOME"):
        cands.append(Path(env.environ["HERMES_HOME"]))
    if env.environ.get("LOCALAPPDATA"):
        cands.append(Path(env.environ["LOCALAPPDATA"]) / "hermes")
    home = env.environ.get("USERPROFILE") or env.environ.get("HOME")
    if home:
        cands.append(Path(home) / ".hermes")
    return cands


def parse_env_keys(text: str) -> set[str]:
    """.env 글에서 값이 비어 있지 않은 이름만 모은다. 값은 보관하지 않는다."""
    keys: set[str] = set()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.removeprefix("export ").strip()
        if value.strip().strip("'\""):
            keys.add(key)
    return keys


def configured_keys(env: Env) -> set[str]:
    have = {k for k, v in env.environ.items() if v}
    for home in hermes_home_candidates(env):
        path = home / ".env"
        if env.exists(path):
            try:
                have |= parse_env_keys(env.read_text(path))
            except OSError:
                pass
    return have


def agent_login_state(env: Env, name: str, args: list[str]) -> Optional[bool]:
    rc, _ = env.run([name, *args])
    if rc is None:
        return None
    return rc == 0


# ---------- 점검 목록 ----------

def run_checks(env: Env) -> list[Result]:
    results: list[Result] = []
    has = lambda n: env.which(n) is not None  # noqa: E731

    results.append(check_command("git", has("git"), "https://git-scm.com/downloads/win 에서 Git for Windows를 설치한다"))
    results.append(check_command("python", has("python") or has("python3"), "https://www.python.org/downloads/ 에서 Python 3.12 이상을 설치한다"))
    results.append(check_command("hermes", has("hermes"), "안내서 4장의 Hermes 설치 명령을 실행하고 새 터미널을 연다"))
    has_claude, has_codex = has("claude"), has("codex")
    if has_claude or has_codex:
        which_ok = ", ".join(n for n, f in (("claude", has_claude), ("codex", has_codex)) if f)
        results.append(Result("명령 claude 또는 codex", PASS, f"설치됨: {which_ok}"))
    else:
        results.append(Result("명령 claude 또는 codex", FAIL, "안내서 3장대로 Claude Code 또는 Codex CLI를 설치한다"))

    rc, out = env.run(["git", "-C", str(env.root), "remote", "get-url", "origin"])
    results.append(check_remote(out.strip() if rc == 0 else None))

    script = env.root / "harness" / "pre_push_check.py"
    exists = env.exists(script)
    pp_rc = env.run([sys.executable, str(script), "--check-installed"])[0] if exists else None
    results.append(check_pre_push(exists, pp_rc))

    results.append(check_file_present("세션 시작 훅 파일(Claude Code)", env.exists(env.root / ".claude" / "settings.json"),
                                      "저장소 루트에서 git pull로 최신 dev를 받는다"))
    results.append(check_file_present("세션 시작 훅 파일(Codex)", env.exists(env.root / ".codex" / "hooks.json"),
                                      "저장소 루트에서 git pull로 최신 dev를 받는다"))
    results.append(Result("세션 시작 훅 신뢰 승인", UNKNOWN, "직접 확인: 에이전트를 처음 열 때 훅을 믿겠냐는 물음에 승인한다(안내서 8장)"))

    have = configured_keys(env)
    results.append(check_keys("Discord 설정", DISCORD_KEYS, have, "안내서 5장대로 hermes gateway setup을 실행한다"))
    results.append(check_keys("Plane 접속 정보", PLANE_KEYS, have, "안내서 6장대로 Plane API 키와 주소를 환경 변수에 넣는다"))

    if has("hermes"):
        doctor_rc = env.run(["hermes", "doctor"])[0]
        results.append(check_exit_code("Hermes 점검(hermes doctor)", doctor_rc, "문제 없음", "hermes doctor --fix 를 실행한다"))
        results.append(Result("Hermes ChatGPT(Codex) 로그인", UNKNOWN,
                              "공식 문서에 종료 코드 설명이 없다. 직접 확인: hermes auth status openai-codex"))
        results.append(Result("Discord 봇 연결", UNKNOWN,
                              "공식 문서에 상태 판정 기준이 없다. 직접 확인: hermes gateway status"))
    else:
        results.append(Result("Hermes 점검(hermes doctor)", UNKNOWN, "hermes가 없어 건너뜀"))
        results.append(Result("Hermes ChatGPT(Codex) 로그인", UNKNOWN, "hermes가 없어 건너뜀"))
        results.append(Result("Discord 봇 연결", UNKNOWN, "hermes가 없어 건너뜀"))

    states: dict[str, Optional[bool]] = {}
    if has_claude:
        states["claude"] = agent_login_state(env, "claude", ["auth", "status"])
    if has_codex:
        states["codex"] = agent_login_state(env, "codex", ["login", "status"])
    results.append(check_agent_logins(states))
    return results


def format_results(results: list[Result]) -> str:
    lines = []
    for r in results:
        lines.append(f"[{r.status}] {r.name} - {r.detail}")
    counts = {s: sum(1 for r in results if r.status == s) for s in (PASS, FAIL, UNKNOWN)}
    lines.append("")
    lines.append(f"통과 {counts[PASS]}개, 실패 {counts[FAIL]}개, 확인 못 함 {counts[UNKNOWN]}개")
    if counts[FAIL]:
        lines.append(f"실패한 항목의 고치는 방법은 {INSTALL_DOC}에 있다. 고친 뒤 다시 실행한다.")
    return "\n".join(lines)


def exit_code(results: list[Result]) -> int:
    return 1 if any(r.status == FAIL for r in results) else 0


# ---------- 실제 환경 ----------

def real_run(args: list[str]) -> RunResult:
    exe = shutil.which(args[0]) or args[0]
    try:
        p = subprocess.run([exe, *args[1:]], capture_output=True, text=True, timeout=60,
                           encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None, ""
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def real_env(root: Path) -> Env:
    return Env(root=root, environ=os.environ, which=shutil.which, run=real_run,
               exists=lambda p: p.exists(), read_text=lambda p: p.read_text(encoding="utf-8", errors="replace"))


def main(root: Optional[Path] = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    root = root or Path(__file__).resolve().parent.parent
    results = run_checks(real_env(root))
    print(format_results(results))
    return exit_code(results)


if __name__ == "__main__":
    sys.exit(main())
