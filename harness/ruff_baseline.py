"""하네스 검사: 계층 규칙과 코드 모양 기준을 확인한다.

  python harness/ruff_baseline.py check  web/recommendation_api
  python harness/ruff_baseline.py freeze web/recommendation_api   # 기존 위반 목록 갱신(검토자 승인 필요)

check는 두 가지를 본다.
  1. 계층: 폴더 ruff.toml에 계층 규칙(flake8-tidy-imports)이 있을 때만 본다.
     금지 import(TID251)와 상대 import(TID252)가 한 건이라도 있으면 실패
  2. 코드 모양: 함수별 위반을 얼려 둔 목록과 비교해, 새 위반이나 나빠진 곳이 있으면 실패
검사 끄기 주석(noqa)은 무시하고 센다.
"""
from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

SHAPE_RULES = ("C901", "PLR0912", "PLR1702", "PLR0913", "PLR0915")
LAYER_RULES = ("TID251", "TID252")
REPO_ROOT = Path(__file__).resolve().parent.parent
BASELINE_DIR = REPO_ROOT / "harness" / "baselines"
_MEASURED = re.compile(r"\((\d+) > \d+\)")


# ---- 규칙: 위반 목록 만들기와 비교 (외부 호출 없음) ----

def function_at(source: str, line: int) -> str:
    """그 줄을 감싸는 가장 안쪽 함수의 이름(클래스 포함)을 돌려준다. 없으면 '<module>'."""
    best, best_span = "<module>", None

    def visit(node: ast.AST, prefix: str) -> None:
        nonlocal best, best_span
        for child in ast.iter_child_nodes(node):
            name = prefix
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = f"{prefix}.{child.name}" if prefix else child.name
                inside = child.lineno <= line <= (child.end_lineno or child.lineno)
                if inside and not isinstance(child, ast.ClassDef):
                    span = (child.end_lineno or child.lineno) - child.lineno
                    if best_span is None or span <= best_span:
                        best, best_span = name, span
            visit(child, name)

    visit(ast.parse(source), "")
    return best


def summarize(violations: list[dict], root: Path, read_source) -> dict[str, list[int]]:
    """ruff 결과를 '파일|규칙|함수' → 측정값 목록(큰 순)으로 바꾼다. 줄 번호는 키에 쓰지 않는다."""
    table: dict[str, list[int]] = defaultdict(list)
    for item in violations:
        if item["code"] not in SHAPE_RULES:
            continue
        match = _MEASURED.search(item["message"])
        value = int(match.group(1)) if match else 0
        path = Path(item["filename"])
        func = function_at(read_source(path), item["location"]["row"])
        rel = path.resolve().relative_to(root.resolve()).as_posix()
        table[f"{rel}|{item['code']}|{func}"].append(value)
    return {key: sorted(values, reverse=True) for key, values in sorted(table.items())}


def compare(baseline: dict[str, list[int]], current: dict[str, list[int]]) -> list[str]:
    """기존 목록보다 늘거나 나빠진 항목을 사람이 읽을 문장으로 돌려준다."""
    problems = []
    for key, values in current.items():
        allowed = baseline.get(key, [])
        file, rule, func = key.split("|")
        where = f"{file} {func}"
        if len(values) > len(allowed):
            problems.append(f"{where}: {rule} 위반이 {len(allowed)}건에서 {len(values)}건으로 늘었다")
            continue
        for now, before in zip(values, allowed):
            if now > before:
                problems.append(f"{where}: {rule} 측정값이 {before}에서 {now}로 나빠졌다")
                break
    return problems


def baseline_name(target: Path, repo_root: Path) -> str:
    """대상 폴더의 저장소 기준 경로로 목록 파일 이름을 만든다. 예: web/recommendation_api → web__recommendation_api.json"""
    rel = target.resolve().relative_to(repo_root.resolve()).as_posix()
    if rel in ("", "."):
        raise ValueError("저장소 루트 전체는 대상으로 쓸 수 없다")
    return rel.replace("/", "__") + ".json"


# ---- 외부 연결: ruff 실행과 파일 읽기·쓰기 ----

def _ruff_command() -> list[str]:
    if shutil.which("ruff"):
        return ["ruff"]
    if shutil.which("uvx"):
        return ["uvx", "ruff"]
    sys.exit("ruff를 찾을 수 없다. 'pip install ruff' 또는 uv를 설치한다.")


def parse_errors(found: list[dict]) -> list[str]:
    """규칙 코드가 없는 진단(문법 오류 등)을 사람이 읽을 문장으로 돌려준다. ruff가 그 파일을 검사하지 못했다는 뜻이다."""
    return [f"검사 불가 {item['filename']}:{item['location']['row']} {item['message']}"
            for item in found if not item.get("code")]


def tracked_python_files(target: Path) -> list[str]:
    """대상 폴더 안의 git 추적 .py 파일(아직 추가 안 한 새 파일 포함, .gitignore 제외)을 폴더 기준 경로로 돌려준다.
    ruff의 기본 제외 폴더(dist, venv, build 등)와 .gitignore 판단에 맡기지 않으려고 목록을 직접 넘긴다."""
    result = subprocess.run(
        ["git", "-c", "core.quotepath=false", "ls-files", "-z", "--cached", "--others", "--exclude-standard",
         "--", "*.py"], cwd=target, capture_output=True, check=False)
    if result.returncode != 0:
        sys.exit(f"git ls-files 실패: {result.stderr.decode('utf-8', 'replace').strip()}")
    names = result.stdout.decode("utf-8").split("\0")
    return sorted({name for name in names if name and (target / name).is_file()})


def run_ruff(target: Path, rules: tuple[str, ...]) -> list[dict]:
    files = tracked_python_files(target)
    found: list[dict] = []
    base = _ruff_command() + [
        "check", "--select", ",".join(rules), "--preview", "--ignore-noqa",
        "--output-format", "json", "--exit-zero", "--no-cache",
    ]
    for start in range(0, len(files), 200):  # 명령줄 길이 제한(Windows)을 넘지 않게 나눠 넘긴다
        result = subprocess.run(base + ["--"] + files[start:start + 200], cwd=target,
                                capture_output=True, text=True, encoding="utf-8", check=False)
        if result.returncode != 0:
            sys.exit(f"ruff 실행 실패: {result.stderr.strip()}")
        found += json.loads(result.stdout or "[]")
    errors = parse_errors(found)
    if errors:
        print("\n".join(errors))
        sys.exit(f"ruff가 읽지 못한 파일이 {len(errors)}건 있다. 문법 오류를 고친 뒤 다시 실행한다")
    return found


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def has_layer_rule(config_text: str) -> bool:
    """폴더 설정에 계층 규칙이 있는지 본다. 서비스 코드 폴더에만 계층 규칙을 건다."""
    return "flake8-tidy-imports" in config_text


def _check_layers(target: Path) -> int | None:
    config = target / "ruff.toml"
    if not (config.exists() and has_layer_rule(config.read_text(encoding="utf-8"))):
        return None
    found = run_ruff(target, LAYER_RULES)
    for item in found:
        rel = Path(item["filename"]).resolve().relative_to(target.resolve()).as_posix()
        print(f"계층 위반 {rel}:{item['location']['row']} {item['message']}")
    return len(found)


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] not in ("check", "freeze"):
        print(__doc__)
        return 2
    action, target = argv[0], Path(argv[1])
    if not target.is_dir():
        print(f"대상 폴더가 없다: {target}")
        return 2
    path = BASELINE_DIR / baseline_name(target, REPO_ROOT)
    current = summarize(run_ruff(target, SHAPE_RULES), target, _read)
    if action == "freeze":
        text = json.dumps(current, ensure_ascii=False, indent=1) + "\n"
        path.write_text(text, encoding="utf-8", newline="\n")
        print(f"{path.name}: {sum(map(len, current.values()))}건 저장")
        return 0
    layer_count = _check_layers(target)
    baseline = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    problems = compare(baseline, current)
    for line in problems:
        print(line)
    layers = "계층 규칙 없음" if layer_count is None else f"계층 위반 {layer_count}건"
    print(f"{layers} / 코드 모양: 기존 {sum(map(len, baseline.values()))}건, "
          f"지금 {sum(map(len, current.values()))}건, 새로 나빠진 곳 {len(problems)}곳")
    return 1 if problems or layer_count else 0  # layer_count가 None이면 계층 검사를 하지 않은 것


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
