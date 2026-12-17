"""검증·시연 절차 파일 점검.

사용법: python harness/verify_plan_check.py verification/<태스크 번호>/plan.json

한계: 명령 문자열을 훑어 위험한 모양을 찾을 뿐이라 완벽히 막지 못한다.
실제 차단은 공용 환경에 붙는 실행 계정의 권한이 한다.

계층: 판단(check_plan 등)은 입력만 받는 순수 함수이고, 파일 읽기는 main과 load_plan에만 있다.
"""
import json
import re
import shlex
import sys
from pathlib import Path

LIMIT_NOTE = (
    "한계: 명령 문자열 검사는 완벽하지 않다. 실제 차단은 실행 계정 권한이 한다."
)

TARGETS = {"cluster", "storage_vm", "training_ec2"}
KINDS = {"test", "retrain", "load"}
OPS = {">=", "<=", ">", "<", "==", "!="}
MAX_STEP_SEC = 1800
MAX_RESERVE_MIN = 240
NAMESPACE_RE = re.compile(r"^verify-[a-z0-9][a-z0-9-]*$")

REQUIRED = [
    "task", "targets", "kind", "affects_service", "night_only",
    "reserve_minutes", "steps", "cleanup", "judge",
]

# 명령 어디에 있어도 안 되는 모양(이름, 정규식)
FORBIDDEN = [
    ("DROP 문", re.compile(r"\bdrop\s+(table|database|schema|index)\b", re.I)),
    ("TRUNCATE 문", re.compile(r"\btruncate\b", re.I)),
    ("aws ec2 terminate-instances", re.compile(r"aws\s+ec2\s+terminate-instances")),
    ("노드 설정 변경", re.compile(r"\bkubectl\b.*\b(drain|cordon|uncordon|taint)\b")),
    ("노드 삭제", re.compile(r"\bkubectl\b.*\bdelete\s+(node|nodes|no)\b")),
    ("저장소 볼륨 삭제", re.compile(r"\bkubectl\b.*\bdelete\s+(pv|persistentvolume)\b")),
    ("S3 삭제", re.compile(r"aws\s+s3(api)?\s+(rm|rb|delete-)")),
    ("셸 문자열 실행(검사 불가)", re.compile(r"\b(bash|sh)\s+-c\b|\beval\b")),
    ("명령 치환(검사 불가)", re.compile(r"\$\(|`")),
]

HELM_READ = {"list", "ls", "status", "get", "show", "template", "version", "repo",
             "search", "lint", "history"}
KUBECTL_READ = {"get", "describe", "logs", "top", "version", "api-resources", "explain",
                "events", "cluster-info"}
VALUE_FLAGS = {"-n", "--namespace", "--context", "--kubeconfig", "-f", "--filename",
               "-l", "--selector", "-o", "--output", "--timeout"}
EC2_ALLOWED = {"start-instances", "stop-instances", "describe-instances",
               "describe-instance-status"}


def split_commands(command):
    """한 줄에 이어 붙인 명령을 낱개로 나눈다. 따옴표 안의 && ; | & 는 나누지 않는다."""
    parts, buf = [], []
    quote = None
    i, n = 0, len(command)
    while i < n:
        ch = command[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < n:
                i += 1
                buf.append(command[i])
            elif ch == quote:
                quote = None
        elif ch == "\\" and i + 1 < n:
            buf.append(ch + command[i + 1])
            i += 1
        elif ch in "'\"":
            quote = ch
            buf.append(ch)
        elif ch in ";|\n" or (ch == "&" and not _is_redirect_amp(command, i)):
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return [p.strip() for p in parts if p.strip()]


def _is_redirect_amp(command, i):
    """2>&1, &> 처럼 리다이렉트에 붙은 &는 명령 구분자가 아니다."""
    before = command[i - 1] if i > 0 else ""
    after = command[i + 1] if i + 1 < len(command) else ""
    return (before != "" and before in "<>") or after == ">"


def _find_namespace(tokens):
    for i, tok in enumerate(tokens):
        if tok in ("-n", "--namespace") and i + 1 < len(tokens):
            return tokens[i + 1]
        if tok.startswith("--namespace="):
            return tok.split("=", 1)[1]
        if tok.startswith("-n") and len(tok) > 2 and not tok.startswith("--"):
            return tok[2:]
    return None


def _positionals(tokens):
    """플래그를 뺀 위치 인자 목록(명령 이름 다음부터)."""
    out, skip = [], False
    for tok in tokens[1:]:
        if skip:
            skip = False
        elif tok in VALUE_FLAGS:
            skip = True
        elif not tok.startswith("-"):
            out.append(tok)
    return out


def _check_rm(tokens):
    flags = "".join(t for t in tokens[1:] if t.startswith("-") and not t.startswith("--"))
    if "r" not in flags.lower() and "--recursive" not in tokens:
        return []
    targets = [t for t in tokens[1:] if not t.startswith("-")]
    bad = [t for t in targets if not t.startswith("/tmp/verify-")]
    if bad or not targets:
        return ["rm 재귀 삭제는 /tmp/verify- 로 시작하는 경로만 허용"]
    return []


def _check_ec2(tokens):
    if tokens[:2] != ["aws", "ec2"] or len(tokens) < 3:
        return []
    if tokens[2] not in EC2_ALLOWED:
        return ["EC2는 켜기·끄기만 허용"]
    return []


def _check_mutating_scope(tool, tokens, plan_ns):
    """서비스 공간을 바꿀 수 있는 kubectl·helm 명령은 시험용 공간에서만 허용."""
    pos = _positionals(tokens)
    verb = pos[0] if pos else ""
    sub = pos[1] if len(pos) > 1 else ""
    if tool == "helm":
        if verb in HELM_READ:
            return []
    elif verb in KUBECTL_READ or (verb == "rollout" and sub in ("status", "history")):
        return []
    if "-A" in tokens or "--all-namespaces" in tokens:
        return [f"{tool}: 모든 공간 대상 변경 금지"]
    ns = _find_namespace(tokens)
    if verb in ("create", "delete") and sub in ("namespace", "ns") and len(pos) > 2:
        ns = pos[2]
    if ns is None:
        return [f"{tool}: 공간(-n)을 적지 않음"]
    if plan_ns is None or ns != plan_ns:
        return [f"{tool}: 시험용 공간({plan_ns})이 아닌 공간을 바꿈"]
    return []


def check_command(command, plan_ns):
    """명령 문자열 하나를 점검해 문제 목록을 돌려준다."""
    problems = []
    for name, rx in FORBIDDEN:
        if rx.search(command):
            problems.append(f"금지 명령({name})")
    for piece in split_commands(command):
        try:
            tokens = shlex.split(piece)
        except ValueError:
            problems.append("명령을 해석할 수 없음(따옴표가 닫히지 않음 등)")
            continue
        if not tokens:
            continue
        head = tokens[0]
        if head in ("kubectl", "helm"):
            problems += _check_mutating_scope(head, tokens, plan_ns)
        elif head == "rm":
            problems += _check_rm(tokens)
        elif head == "aws":
            problems += _check_ec2(tokens)
    return problems


def _as_list(value):
    """목록이 아니면 빈 목록. 타입 오류는 _check_required·_check_items가 따로 보고한다."""
    return value if isinstance(value, list) else []


def _check_required(plan):
    problems = [f"필수 칸 없음: {k}" for k in REQUIRED if k not in plan]
    if "task" in plan and (not isinstance(plan["task"], str) or not plan["task"]):
        problems.append("task는 비어 있지 않은 문자열이어야 함")
    targets = plan.get("targets")
    if "targets" in plan and (not isinstance(targets, list) or not targets
                              or not all(isinstance(t, str) for t in targets)
                              or not set(targets) <= TARGETS):
        problems.append(f"targets는 {sorted(TARGETS)} 중 하나 이상이어야 함")
    if "kind" in plan and not (isinstance(plan["kind"], str) and plan["kind"] in KINDS):
        problems.append(f"kind는 {sorted(KINDS)} 중 하나여야 함")
    for key in ("affects_service", "night_only"):
        if key in plan and not isinstance(plan[key], bool):
            problems.append(f"{key}는 true 또는 false여야 함")
    return problems


def _check_namespace(plan):
    ns = plan.get("namespace")
    if "cluster" in _as_list(plan.get("targets")) and ns is None:
        return ["클러스터를 쓰는데 namespace(시험용 공간)가 없음"]
    if ns is not None and not (isinstance(ns, str) and NAMESPACE_RE.match(ns)):
        return ["namespace는 'verify-'로 시작하는 소문자 이름이어야 함"]
    return []


def _check_items(items, label, need_result):
    problems = []
    if not isinstance(items, list):
        return [f"{label}은 목록이어야 함"]
    for i, item in enumerate(items):
        where = f"{label}[{i}]"
        if not isinstance(item, dict):
            problems.append(f"{where}: 항목이 객체가 아님")
            continue
        for key in ("name", "command") + (("result_file",) if need_result else ()):
            if not item.get(key):
                problems.append(f"{where}: {key} 없음")
            elif not isinstance(item[key], str):
                problems.append(f"{where}: {key}는 문자열이어야 함")
        problems += _check_timeout(item.get("timeout_sec"), where)
    return problems


def _check_timeout(value, where):
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return [f"{where}: 시간 상한(timeout_sec) 없음 또는 잘못됨"]
    if value > MAX_STEP_SEC:
        return [f"{where}: 시간 상한 {value}초가 최대 {MAX_STEP_SEC}초를 넘음"]
    return []


def _check_reserve(plan):
    minutes = plan.get("reserve_minutes")
    if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes <= 0:
        return ["reserve_minutes는 양의 정수여야 함"]
    problems = []
    if minutes > MAX_RESERVE_MIN:
        problems.append(f"예약 {minutes}분이 최대 {MAX_RESERVE_MIN}분을 넘음")
    total = 0
    for item in _as_list(plan.get("steps")) + _as_list(plan.get("cleanup")):
        if isinstance(item, dict) and isinstance(item.get("timeout_sec"), int):
            total += item["timeout_sec"]
    if minutes * 60 < total:
        problems.append(f"예약 {minutes}분이 단계·정리 상한 합 {total}초보다 짧음")
    return problems


def _check_service_impact(plan):
    problems = []
    if plan.get("affects_service") is True and plan.get("night_only") is not True:
        problems.append("서비스에 영향을 주는데 night_only가 true가 아님(밤 22시–8시에만 실행)")
    if plan.get("kind") == "load" and plan.get("affects_service") is not True:
        problems.append("부하 시험(load)은 affects_service를 true로 써야 함")
    return problems


def _check_judge(plan, file_exists):
    judge = plan.get("judge")
    if not isinstance(judge, dict):
        return ["judge가 없거나 객체가 아님"]
    problems = []
    for key in ("script", "test"):
        path = judge.get(key)
        if not path:
            problems.append(f"judge.{key} 없음")
        elif not isinstance(path, str):
            problems.append(f"judge.{key}는 파일 경로 문자열이어야 함")
        elif not file_exists(path):
            problems.append(f"judge.{key} 파일이 없음: {path}")
    criteria = judge.get("criteria")
    if not isinstance(criteria, list) or not criteria:
        problems.append("judge.criteria(완료 기준 항목별 기준값)가 비어 있음")
        return problems
    for c in criteria:
        if not isinstance(c, dict) or not {"id", "metric", "op", "value"} <= set(c):
            problems.append(f"기준 항목에 id, metric, op, value가 모두 있어야 함: {c}")
        elif not (isinstance(c["op"], str) and c["op"] in OPS):
            problems.append(f"기준 {c['id']}: op는 {sorted(OPS)} 중 하나여야 함")
    return problems


def _check_location(plan, plan_path):
    """plan_path는 저장소 기준 경로. 위치 규칙: verification/<태스크 번호>/plan.json"""
    if plan_path is None:
        return []
    parts = Path(plan_path).as_posix().split("/")
    task = plan.get("task")
    if len(parts) != 3 or parts[0] != "verification" or parts[2] != "plan.json" \
            or parts[1] != task:
        return [f"위치는 verification/{task}/plan.json 이어야 함"]
    judge = plan.get("judge") if isinstance(plan.get("judge"), dict) else {}
    prefix = f"verification/{task}/"
    return [f"judge.{k}는 {prefix} 아래여야 함" for k in ("script", "test")
            if judge.get(k) and not str(judge[k]).startswith(prefix)]


def _check_commands(plan):
    ns = plan.get("namespace") if isinstance(plan.get("namespace"), str) else None
    problems = []
    for label in ("steps", "cleanup"):
        for i, item in enumerate(_as_list(plan.get(label))):
            if isinstance(item, dict) and isinstance(item.get("command"), str) and item["command"]:
                name = item.get("name") if isinstance(item.get("name"), str) else ""
                problems += [f"{label}[{i}] '{name}': {p}" for p in check_command(item["command"], ns)]
    return problems


def check_plan(plan, file_exists, plan_path=None):
    """절차 파일 내용(dict)을 점검해 문제 목록을 돌려준다. 빈 목록이면 통과."""
    if not isinstance(plan, dict):
        return ["절차 파일의 최상위가 객체가 아님"]
    problems = _check_required(plan)
    problems += _check_namespace(plan)
    problems += _check_items(plan.get("steps", []), "steps", True)
    if not plan.get("steps") and "steps" in plan:
        problems.append("steps(실행 단계)가 비어 있음")
    problems += _check_items(plan.get("cleanup", []), "cleanup", False)
    if not plan.get("cleanup") and "cleanup" in plan:
        problems.append("cleanup(정리 단계)이 없음")
    problems += _check_reserve(plan)
    problems += _check_service_impact(plan)
    problems += _check_judge(plan, file_exists)
    problems += _check_location(plan, plan_path)
    problems += _check_commands(plan)
    return problems


def load_plan(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def main(argv):
    if len(argv) != 2:
        print("사용법: python harness/verify_plan_check.py verification/<태스크 번호>/plan.json")
        return 2
    root = Path(__file__).resolve().parent.parent
    path = Path(argv[1]).resolve()
    try:
        plan = load_plan(path)
    except (OSError, ValueError) as err:
        print(LIMIT_NOTE)
        print(f"절차 파일을 읽지 못함: {err}")
        return 1
    try:
        rel = path.relative_to(root).as_posix()
    except ValueError:
        rel = path.as_posix()  # 저장소 밖이면 위치 오류로 보고된다
    problems = check_plan(plan, lambda p: (root / p).is_file(), rel)
    print(LIMIT_NOTE)
    if not problems:
        print("문제 없음")
        return 0
    for p in problems:
        print(f"- {p}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
