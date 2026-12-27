"""Compact Discord embeds for the operational channel."""

import re

RED, ORANGE, BLUE, GREEN, PURPLE = 0xED4245, 0xF0A343, 0x579FFF, 0x35B979, 0x9865EF
PANEL = (
    "[밀림 그래프](http://192.168.0.228:3000/d/team5-infra-overview?viewPanel=22504)"
)
NAMES = {
    "rec_conversion_request_failed": (
        "예측 요청 형식 오류",
        "최근 5분 내 실패 토픽에 기록됨",
    ),
    "rec_conversion_input_conflict": (
        "예측 입력 충돌",
        "같은 요청 ID에 서로 다른 입력이 들어옴",
    ),
    "rec_conversion_request_lag_high": ("예측 워커 밀림", "100건 초과 · 2분 이상"),
    "rec_conversion_request_lag_unavailable": (
        "예측 밀림 측정 불가",
        "2분 이상 미수집 · Kafka 연결 확인",
    ),
    "rec_conversion_request_partition_stalled": (
        "예측 워커 처리 정체",
        "대기 시간과 커밋 위치 확인",
    ),
    "team5_observability_273_smoke": ("수신 경로 확인", "시험 메시지"),
    "PurchaseQualityDrop": ("구매 모델 성능 저하", "AP 또는 Brier 기준 이탈"),
    "team5_data_quality": ("데이터 품질 경고", ""),
    "team5_data_input_drift": ("입력 분포 변화", ""),
    "team5_data_monitoring_unavailable": ("데이터 평가 불가", ""),
}


def clip(text, limit):
    # Keep ten embeds under Discord's combined 6000-character limit, including emoji.
    return text.encode("utf-16-le")[: limit * 2].decode("utf-16-le", errors="ignore")


def card(title, body, color, test=False):
    return {
        "title": clip(("[시험] " if test else "") + title, 190),
        "description": clip(body, 390),
        "color": PURPLE if test else color,
    }


def payload(*cards):
    return {"embeds": list(cards), "allowed_mentions": {"parse": []}}


def pc3(healthy, kst):
    # Pass verified service names, never infer a physical power failure.
    missing = [n for n in ("Kubernetes", "PostgreSQL", "Kafka") if n not in healthy]
    if not missing:
        return card(
            "PC 3 · 복구 완료", "Kubernetes · PostgreSQL · Kafka 정상\n" + kst, GREEN
        )
    return card(
        "PC 3 · " + ("일부 복구" if healthy else "연결 확인 필요"),
        "확인 필요  " + " · ".join(missing) + "\n" + kst,
        ORANGE if healthy else RED,
    )


def is_test(labels):
    return (
        labels["alertname"].endswith("_smoke")
        or labels.get("team5_test") == "true"
        or labels.get("test") == "true"
    )


def smoke(active):
    title = "Discord 알림 수신 시험" if active else "Discord 알림 갱신 시험 완료"
    step = "시험 카드 전송" if active else "시험 카드 전송 → 같은 메시지 갱신"
    return card(
        title,
        f"#431 · {step}\n실제 장애가 아닙니다. 별도 조치가 필요하지 않습니다.",
        PURPLE,
        True,
    )


def alert(event):
    active = [a for a in event["alerts"] if a["status"] == "firing"]
    items = active or event["alerts"]
    labels = items[0]["labels"]
    name = labels["alertname"]
    if name == "team5_observability_273_smoke":
        return smoke(bool(active))
    title, body = NAMES[name]
    if not active:
        # Missing series can resolve an alert even if the service has not recovered.
        return card(
            title + " · 경보 해제",
            "경보 종료 · 현재 정상 여부는 별도 확인",
            GREEN,
            is_test(labels),
        )
    detail = describe(name, active, body)
    return card(
        title,
        detail,
        RED if labels.get("severity") == "critical" else ORANGE,
        is_test(labels),
    )


def worker_detail(active):
    first = active[0]["annotations"]
    readings = []
    for item in active:
        part = item["labels"].get("partition")
        value = item.get("annotations", {}).get("measurement") or "측정값 미확인"
        prefix = f"P{part} · " if part is not None else ""
        readings.append(prefix + value)
    threshold = first.get("threshold") or "미확인"
    return f"**{' / '.join(readings)}** · 기준 {threshold}\n{PANEL}"


def describe(name, active, body):
    labels = active[0]["labels"]
    ann = active[0].get("annotations", {})
    if name.startswith("rec_conversion_") and (
        "measurement" in ann or "threshold" in ann and "lag_count" not in ann
    ):
        return worker_detail(active)
    if name.endswith("_lag_high"):
        n = str(ann.get("lag_count", ""))
        count = (
            f"**{int(n):,}건** 대기"
            if re.fullmatch("[0-9]{1,18}", n)
            else "대기 건수 미확인"
        )
        return f"{count} · {body}\n{PANEL}"
    if name.endswith("_partition_stalled"):
        parts = sorted({a["labels"].get("partition", "?") for a in active})
        return "파티션 " + ", ".join(parts) + " · " + body + "\n" + PANEL
    if name.endswith("_lag_unavailable"):
        return body + "\n" + PANEL
    if name == "PurchaseQualityDrop":
        return body + f"\n{labels['model_version']} · {labels['window_start']}"
    if name.startswith("team5_data_"):
        return data_detail(labels, ann)
    return body


def data_detail(labels, ann):
    value, threshold = ann.get("observed_value", "N/A"), ann.get("threshold", "N/A")
    detail = (
        "측정값 미확인"
        if "N/A" in (value, threshold)
        else f"{value} · 기준 {threshold}"
    )
    return (
        f"{labels['signal']}  {detail}\n{labels['delta_table']} · {labels['day_utc']}"
    )
