"""에이전트 세션을 시작할 때 이 PC의 규칙 파일이 dev 최신판과 같은지 확인한다.

Claude Code의 세션 시작 훅(.claude/settings.json)이 부른다. 출력은 에이전트가 세션 첫머리에 읽는다.
- 같으면 한 줄만 알린다.
- 다르면 dev 최신판의 공통 규칙, 팀 맥락, 달라진 폴더 규칙을 그대로 출력해 그것을 따르게 한다.
- 작업 폴더 파일은 바꾸지 않는다(받아 오기만 하고 체크아웃·병합은 하지 않는다).
- 네트워크가 안 되거나 git 저장소가 아니면 알리고 끝낸다. 어떤 경우에도 세션 시작을 막지 않는다.

    python harness/session_sync.py [--remote origin] [--branch dev]
"""

import argparse
import os
import subprocess
import sys
from pathlib import Path

COMMON = ("harness/AGENTS.md", "harness/context.md")
MAX_CHARS = 7000  # 에이전트가 세션 첫머리에 받는 글의 한도(Claude Code 10,000자, Codex 약 2,500토큰) 안으로


def is_rule_file(path: str) -> bool:
    return path in COMMON or path.endswith("/AGENTS.md")


def removed_rule_files(local_tracked: list[str], remote_names: list[str]) -> list[str]:
    """이 PC에서 추적 중이지만 dev에는 없는 규칙 파일(dev에서 지워졌거나 이름이 바뀐 것)."""
    remote = set(remote_names)
    return sorted(p for p in local_tracked if is_rule_file(p) and p not in remote)


def changed_rule_files(local_names: list[str], remote_names: list[str], differs) -> list[str]:
    """달라진 규칙 파일 목록. 공통 규칙이 먼저 오고, dev에 있는 폴더 규칙만 본다."""
    rules = [p for p in remote_names if is_rule_file(p)]
    rules.sort(key=lambda p: (p not in COMMON, p))
    return [p for p in rules if p not in local_names or differs(p)]


def render(ref_label: str, changed: list[str], read_remote, removed: list[str] | None = None) -> str:
    """에이전트에게 보여 줄 글을 만든다. removed: dev에서 지워졌는데 이 PC에 남아 있는 규칙 파일."""
    removed = removed or []
    if not changed and not removed:
        return f"규칙 확인: 이 PC의 규칙 파일이 {ref_label} 최신판과 같다."
    lines = [
        f"규칙 확인: 이 PC의 규칙 파일이 {ref_label} 최신판과 다르다. 아래 최신판을 이 PC의 파일보다 먼저 따른다.",
        "지금 브랜치에서 규칙 파일 자체를 고치는 중이면 이 안내는 무시한다.",
    ]
    if changed:
        lines.append("다른 파일: " + ", ".join(changed))
    if removed:
        lines.append(f"{ref_label}에서 지워진 규칙 파일: {', '.join(removed)}. 이 파일은 따르지 않는다.")
    left = []
    for path in changed:
        block = ["", f"===== {ref_label}:{path} =====", read_remote(path).rstrip()]
        if len("\n".join(lines + block)) > MAX_CHARS:
            left.append(path)
            continue
        lines += block
    if left:
        lines += ["", f"(길어서 싣지 않은 파일: {', '.join(left)}. 그 파일이 필요하면 `git show {ref_label}:<경로>`로 읽는다.)"]
    return "\n".join(lines)


def _git(repo: Path, *args: str, timeout: int = 20) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), "-c", "core.quotepath=false", *args],
                          capture_output=True, timeout=timeout)


def run(repo: Path, remote: str, branch: str) -> str:
    ref = f"{remote}/{branch}"
    try:
        if _git(repo, "rev-parse", "--is-inside-work-tree").returncode != 0:
            return "규칙 확인: git 저장소가 아니라 확인하지 않았다."
        fetched = _git(repo, "fetch", "--quiet", "--no-tags", remote, f"+refs/heads/{branch}:refs/remotes/{ref}")
        if fetched.returncode != 0:
            return f"규칙 확인: {ref}를 받아 오지 못했다(네트워크 등). 이 PC의 규칙 파일로 일한다."
    except (OSError, subprocess.TimeoutExpired):
        return f"규칙 확인: {ref}를 받아 오지 못했다(시간 초과). 이 PC의 규칙 파일로 일한다."

    def names(*args: str) -> list[str]:
        out = _git(repo, *args).stdout.decode("utf-8", "replace")
        return [p for p in out.splitlines() if p]

    remote_names = names("ls-tree", "-r", "--name-only", ref)
    if not any(p in COMMON for p in remote_names):
        return f"규칙 확인: {ref}에 공통 규칙(harness/AGENTS.md)이 아직 없다. 이 PC의 규칙 파일로 일한다."
    local_names = [p for p in remote_names if (repo / p).is_file()]

    def differs(path: str) -> bool:
        return _git(repo, "diff", "--quiet", "--no-ext-diff", "--no-textconv", ref, "--", path).returncode != 0

    def read_remote(path: str) -> str:
        return _git(repo, "show", f"{ref}:{path}").stdout.decode("utf-8", "replace")

    removed = [p for p in removed_rule_files(names("ls-files"), remote_names) if (repo / p).is_file()]
    return render(ref, changed_rule_files(local_names, remote_names, differs), read_remote, removed)


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--remote", default="origin")
    parser.add_argument("--branch", default="dev")
    args = parser.parse_args(argv)
    repo = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parents[1])
    print(run(repo, args.remote, args.branch))
    return 0  # 세션 시작을 막지 않는다


if __name__ == "__main__":
    sys.exit(main())
