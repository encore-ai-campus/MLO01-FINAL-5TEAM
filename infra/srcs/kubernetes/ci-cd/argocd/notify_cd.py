"""Summarize verified deployment and recovery events for a single CD run."""
import json
import os
from pathlib import Path
import re
import sys

OUT = Path(".ci-results")
RESULTS = {
    "SUCCESS": ("배포 성공", 0x36B37E),
    "FAILURE": ("배포 실패", 0xD83C3E),
    "ABORTED": ("배포 중단", 0x87909F),
    "UNSTABLE": ("배포 확인 필요", 0xF0AB00),
}
STEPS = {
    "plan": "배포 계획",
    "approval": "Discord 승인",
    "recheck": "승인한 계획 재검증",
    "preflight": "배포 사전 점검",
    "rollout": "Argo CD 동기화 및 서비스 검증",
    "record": "배포 성공 기록 저장",
}
REASONS = {
    "ssh-transport": "SSH 연결 지연 또는 연결 실패",
    "ssh-denied-or-probe-failed": "서버의 검사 허용 목록 또는 서비스 검사 실패",
    "remote-command-failed": "원격 검사 명령 실패",
    "recovery-pair": "검토한 복구 버전 조합 필요",
    "argo-sync": "Argo CD 동기화 대기",
    "training busy": "재학습 진행 중",
    "protected job active": "보호 대상 작업 실행 중",
    "Airflow task active": "Airflow 태스크 실행 중",
    "runtime digest mismatch": "실행 중인 이미지 digest 불일치",
    "unplanned model change": "예상과 다른 모델 버전",
    "lock lost": "배포 잠금 소유권 변경",
    "no approved backwards compatibility": "이전 버전과의 호환성 확인 필요",
    "stream progressed or changed; manual compatibility review required": "스트리밍 상태가 변경되어 수동 복구 검토 필요",
    "CalledProcessError": "동기화 또는 서비스 검사 명령 실패",
}


def metadata(path):
    try:
        value = json.loads(path.read_bytes())
        return value if isinstance(value, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def audit_rows(path):
    rows = []
    incomplete = False
    if not path.exists():
        return rows, incomplete
    for line in path.read_bytes().splitlines():
        try:
            row = json.loads(line)
            if not isinstance(row, dict) or not isinstance(row.get("event"), str):
                raise ValueError("Invalid audit entry")
            rows.append(row)
        except ValueError:
            incomplete = True
    return rows, incomplete


def outcomes(plan, events):
    verified = set()
    suspended = set()
    started = set()
    restored = set()
    manual = set()
    held = set()
    reasons = set()
    names = set(plan.get("applications", {})) | set(plan.get("suspended_operator") or {})
    destinations = {"started": started, "staging-suspended": started, "service-held": held,
                    "verified": verified, "verified-suspended": suspended,
                    "restored": restored, "manual-recovery": manual}
    for row in events:
        event, app = row["event"], row.get("app")
        if event in ("failed", "error", "manual-recovery", "probe-failed", "service-held", "observation-unavailable"):
            reason = row.get("reason")
            if isinstance(reason, str) and reason in REASONS:
                reasons.add(REASONS[reason])
        if not isinstance(app, str) or app not in names or not re.fullmatch("[a-z0-9-]{1,63}", app):
            continue
        if event in destinations:
            destinations[event].add(app)

    return verified, suspended, started, restored, manual, held, reasons


def held_details(events, held, decision):
    labels = dict(REASONS, policy="서비스 보호 조건", preflight="배포 사전 검사")
    return sorted({row["app"] + " · " + labels.get(str(row.get("reason")), "검사 결과 확인")
                   for row in events if row.get("event") == "service-held"
                   and row.get("app") in held and row.get("decision") == decision})


def service_times(report, plan, build):
    if report.get("build") != build or report.get("commit") != plan.get("commit"):
        return ""
    labels = {"deployed": ("검증", "verified"), "unchanged": ("변경 없음", "verified"),
              "restored": ("복구", "restored"), "suspended": ("정지 유지", "suspended"),
              "held": ("보류", "held"), "review": ("확인 필요", "review")}
    lines = []
    allowed = set(plan.get("applications", {})) | set(plan.get("suspended_operator") or {})
    for name, row in sorted(report.get("services", {}).items()):
        if name not in allowed or not re.fullmatch("[a-z0-9-]{1,63}", name):
            continue
        label, key = labels.get(row.get("status"), ("", ""))
        stamp = row.get("times_kst", {}).get(key)
        if key and isinstance(stamp, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+09:00", stamp):
            lines.append(f"{name} · {label} {stamp[5:19].replace('T', ' ')}")
    return "\n".join(lines)


def payload(env, plan, approval, events, incomplete):
    verified, suspended, started, restored, manual, held, reasons = outcomes(plan, events)
    kinds = {row["event"] for row in events}
    result = env["CD_NOTICE_RESULT"]
    rollout_ok = env["CD_NOTICE_ROLLOUT_OK"] == "true"
    status, color = RESULTS.get(result, ("배포 확인 필요", 0xF0AB00))
    if rollout_ok and result == "UNSTABLE" and (held or "service-recovery" in kinds):
        status = "일부 서비스 배포 완료"
    if result == "SUCCESS":
        if rollout_ok and not incomplete and "nothing-to-deploy" in kinds:
            status, color = "배포 대상 없음", 0x87909F
        elif not rollout_ok or incomplete or not (verified or suspended) or kinds & {"failed", "error", "lock-retained", "manual-recovery"}:
            status, color = "배포 확인 필요", 0xF0AB00
    elif not started and not incomplete and approval.get("decision") in ("reject", "expired"):
        status, color = ("배포 거절" if approval["decision"] == "reject" else "배포 승인 만료"), 0x87909F

    fields = []

    def field(label, value):
        if value:
            fields.append({"name": label, "value": value[:1024]})

    if re.fullmatch("[0-9a-f]{40}", plan.get("commit") or ""):
        field("Git 커밋", plan["commit"])
    field("마지막 단계", STEPS.get(env["CD_NOTICE_STEP"], "배포 결과 확인"))
    unresolved = manual | (started - restored if not rollout_ok else set())
    field("서비스 검증 통과", ", ".join(sorted(verified - restored - unresolved)))
    field("Spark 중지 상태에서 변경 확인", ", ".join(sorted(suspended - restored - unresolved)))
    field("이전 버전 복구 확인", ", ".join(sorted(restored - manual)))
    field("수동 확인 대상", ", ".join(sorted(unresolved)))
    field("배포 보류", ", ".join(sorted(held)))
    for decision, label in (("WAIT", "대기 후 재검사"), ("BLOCK", "조치 후 재검토")):
        lines = held_details(events, held, decision)
        field(label, "\n".join(lines))
    if rollout_ok and result != "SUCCESS" and not held and not restored:
        field("동기화 결과", "서비스 동기화는 끝났습니다. 이후 단계를 확인하세요.")
    if "lock-retained" in kinds:
        field("배포 잠금", "복구 확인 전까지 유지됩니다.")
    if incomplete:
        field("검증 기록", "일부 로그를 읽지 못했습니다. Jenkins 배포 로그를 확인하세요.")
    field("실패·복구 사유", "\n".join(sorted(reasons)))
    build = env["BUILD_NUMBER"]
    if not re.fullmatch("[0-9]{1,12}", build):
        raise ValueError("Invalid build number")
    card = {"title": f"{status} · dev · CD #{build}", "color": color, "fields": fields}
    return {"allowed_mentions": {"parse": []}, "embeds": [card]}


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dispatcher"))
    from notify_ci import send

    plan = metadata(OUT / "plan.json")
    approval = metadata(OUT / "discord-approval.json")
    events, incomplete = audit_rows(OUT / "deployment.jsonl")
    message = payload(os.environ, plan, approval, events, incomplete)
    if not incomplete:
        try:
            times = service_times(metadata(OUT / "service-results.json"), plan, os.environ["BUILD_NUMBER"])
        except (AttributeError, TypeError):
            times = ""
        if times:
            message["embeds"][0]["fields"].append({"name": "서비스별 확인 시각 (KST)", "value": times[:1024]})
    send(os.environ["CD_DISCORD_WEBHOOK"], message)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit("CD notification failed. Check credential, summary and Discord availability.")
