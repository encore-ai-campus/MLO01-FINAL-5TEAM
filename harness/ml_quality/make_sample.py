"""고정 표본을 만든다. 표본을 바꿀 때만 다시 돌리고, 결과 파일은 저장소에 둔다.

  python harness/ml_quality/make_sample.py

합성 사용자 60명, 상품 60개(분류 3개)의 행동 기록을 고정 시드로 만든다.
학습 구간은 기준 시각 이전, 평가 구간은 기준 시각부터다. 기준 시각과 같은 시각의 행동을 하나 넣어,
학습 코드가 기준 시각의 행동까지 읽도록 바뀌면 시간 순서 검사에서 걸리게 한다.
정답에서는 팀 정책상 추천하지 않는 상품(요청에서 보고 있는 상품, 학습 구간에 산 상품)을 뺀다.
"""
from __future__ import annotations

import json
import random
from pathlib import Path

SEED = 20261215
DAY = 86400
CUTOFF = 1572566400 - 2          # 2019-10-31T23:59:58Z, 상품 관계 스냅숏 기준 시각
TRAIN_DAYS = 21
USERS = 60
CATEGORIES = ("a", "b", "c")
ITEMS_PER_CATEGORY = 20
OUT = Path(__file__).resolve().parent / "sample.json"


def build(seed: int = SEED) -> dict:
    rng = random.Random(seed)
    items = {cat: [100 * (i + 1) + n for n in range(ITEMS_PER_CATEGORY)] for i, cat in enumerate(CATEGORIES)}
    price = {item: round(rng.uniform(5, 200), 2) for cat in CATEGORIES for item in items[cat]}
    category = {item: cat for cat in CATEGORIES for item in items[cat]}
    # 분류마다 잘 팔리는 상품이 앞쪽에 오도록 가중치를 둔다.
    weights = [1 / (rank + 1) for rank in range(ITEMS_PER_CATEGORY)]
    events = []

    def add(ts, user, item, action):
        events.append([f"e{len(events):05d}", ts, user, item, action, category[item], price[item]])

    favorite = {user: CATEGORIES[user % len(CATEGORIES)] for user in range(1, USERS + 1)}
    start = CUTOFF - TRAIN_DAYS * DAY
    for user in range(1, USERS + 1):
        for _session in range(rng.randint(3, 6)):
            ts = start + rng.randint(0, TRAIN_DAYS * DAY - 4000)
            cat = favorite[user] if rng.random() < 0.8 else rng.choice(CATEGORIES)
            basket = rng.choices(items[cat], weights=weights, k=rng.randint(2, 5))
            for item in basket:
                ts += rng.randint(30, 300)
                add(ts, user, item, 0)
            if rng.random() < 0.6:
                ts += 60
                add(ts, user, basket[0], 1)
                if rng.random() < 0.7:
                    ts += 60
                    add(ts, user, basket[0], 2)
    train_events = sorted(e for e in events if e[1] <= CUTOFF)
    assert len(train_events) == len(events)

    purchased = {(e[2], e[3]) for e in train_events if e[4] == 2}
    requests = []
    # 기준 시각과 같은 시각의 행동. 평가 구간의 첫 행동이다.
    eval_events = [["r00000", CUTOFF, 1, items[favorite[1]][0], 0, category[items[favorite[1]][0]],
                    price[items[favorite[1]][0]]]]
    for user in range(1, USERS + 1):
        ts = CUTOFF + 3600 + rng.randint(0, 3 * DAY)
        cat = favorite[user]
        seen = rng.choices(items[cat], weights=weights, k=2)
        for item in seen:
            ts += rng.randint(30, 120)
            eval_events.append([f"r{len(eval_events):05d}", ts, user, item, 0, category[item], price[item]])
        request_id = eval_events[-1][0]
        blocked = set(seen) | {item for item in items[cat] if (user, item) in purchased}
        allowed = [item for item in items[cat] if item not in blocked]
        later = sorted(set(rng.choices(allowed, weights=weights[:len(allowed)], k=rng.randint(1, 3))))
        requests.append({"request_id": request_id, "user": user, "request_ts": ts,
                         "eligible_purchase_ids": later,
                         "truth_ts": [ts + 600 * (n + 1) for n in range(len(later))]})
    return {"seed": seed, "cutoff": CUTOFF, "eval_start": CUTOFF,
            "events": train_events + eval_events, "requests": requests}


if __name__ == "__main__":
    sample = build()
    OUT.write_text(json.dumps(sample, separators=(",", ":")) + "\n", encoding="utf-8", newline="\n")
    print(f"{OUT.name}: 행동 {len(sample['events'])}건, 요청 {len(sample['requests'])}건")
