"""하네스 ML 검사 (결정 103번).

  python harness/ml_quality/check.py check    # 동작 보존: 추천 결과가 기준과 완전히 같아야 통과
  python harness/ml_quality/check.py report   # 품질 변경: 기준과 지금 코드의 지표 비교 보고서(판정은 담당자)
  python harness/ml_quality/check.py freeze   # 기준 갱신(품질 변경을 담당자가 채택한 뒤에만)

고정 표본(sample.json)으로 팀 추천 함수(ml.rec_model.ranking_replay.recommend, 규칙 순위)를 돌린다.
check는 두 가지를 본다.
  1. 요청별 추천 목록(상품 순서까지)이 기준 파일과 완전히 같지 않으면 실패
  2. 상품 관계를 학습한 마지막 행동 시각이 평가 구간 시작 시각보다 앞서지 않으면 실패.
     표본에는 평가 시작 시각과 같은 시각의 행동이 들어 있어, 학습 코드가 그 행동까지 읽으면 걸린다.
     시각은 요청마다 추천 함수가 실제로 쓴 관계 스냅숏(결과의 cutoff, relation_sha256)에서 구한다.
     한계: 팀 코드는 스냅숏이 학습한 마지막 시각 자체를 결과에 내주지 않으므로, 결과가 알려 준 기준 시각으로
     스냅숏을 다시 만들어(같은 기준 시각이면 저장된 것을 읽는다) 그 시각을 본다. 해시가 다르면 실패한다.
NDCG@10과 Recall@10은 참고로만 출력한다. report도 표본 해시와 요청 번호를 먼저 확인한다(기준과 표본이 다르면 보고서를 만들지 않는다).
report는 팀 판정 함수(ranking_modes.decision)와
사용자 단위 재표집 구간(comparison.paired_interval)으로 기준과 지금 코드를 비교한 마크다운을 낸다.
실패하면 종료 코드 1이다. freeze는 시간 순서가 어긋나거나 표본에 문제가 있으면 기준을 쓰지 않는다.
"""
from __future__ import annotations

import json
import platform
import sqlite3
import sys
import tempfile
from datetime import datetime
from hashlib import sha256
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent
SAMPLE = HERE / "sample.json"
BASELINE = HERE / "baseline.json"
TARGETS = REPO_ROOT / "ml" / "retraining" / "targets.json"
METRICS = ("ndcg", "recall")
METRIC_NAMES = {"ndcg": "NDCG@10", "recall": "Recall@10"}
TOP_K = 10
REPEATS, SEED = 1000, 42
NOTICE = "합성 표본 결과다. 실제 평가 데이터로 다시 평가해야 채택을 판단할 수 있다."


# ---- 판정 (순수 함수) ----

def ranking_diffs(baseline: dict[str, list], current: dict[str, list], limit: int = 3) -> list[str]:
    """요청별 추천 목록이 기준과 다른 곳을 사람이 읽을 문장으로 돌려준다. 순서까지 같아야 같다."""
    problems = []
    missing = sorted(set(baseline) - set(current))
    extra = sorted(set(current) - set(baseline))
    if missing:
        problems.append(f"기준에 있는 요청 {len(missing)}건이 지금 결과에 없다(예: {', '.join(missing[:limit])})")
    if extra:
        problems.append(f"기준에 없는 요청 {len(extra)}건이 생겼다(예: {', '.join(extra[:limit])})")
    changed = [rid for rid in sorted(set(baseline) & set(current)) if list(baseline[rid]) != list(current[rid])]
    for rid in changed[:limit]:
        problems.append(f"요청 {rid}의 추천이 바뀌었다: 기준 {list(baseline[rid])} → 지금 {list(current[rid])}")
    if len(changed) > limit:
        problems.append(f"그 밖에 요청 {len(changed) - limit}건의 추천도 바뀌었다(모두 {len(changed)}건)")
    return problems


def mean_metrics(scored_rows: list[dict]) -> dict[str, float]:
    """요청별 점수의 평균을 돌려준다. 반올림하지 않는다."""
    if not scored_rows:
        raise ValueError("채점한 요청이 없다")
    return {m: sum(row[m] for row in scored_rows) / len(scored_rows) for m in METRICS}


def leak_problem(train_last_ts: int, eval_start_ts: int) -> str | None:
    """학습에 쓴 마지막 시각이 평가 구간 시작 시각보다 앞서지 않으면 문제 문장을 돌려준다."""
    if train_last_ts < eval_start_ts:
        return None
    return f"학습에 쓴 마지막 행동 시각({train_last_ts})이 평가 시작 시각({eval_start_ts})보다 앞서지 않는다"


def snapshot_problems(expected_cutoff: int, used: list[tuple[int, str, str]]) -> list[str]:
    """추천 함수가 요청마다 실제로 쓴 스냅숏이 표본이 정한 기준 시각의 것인지 본다.
    used의 각 항목은 (결과가 알려 준 기준 시각, 결과가 알려 준 해시, 그 시각으로 다시 만든 스냅숏의 해시)."""
    problems = []
    moved = sorted({c for c, _h, _s in used if c != expected_cutoff})
    if moved:
        problems.append(f"추천 함수가 표본의 기준 시각({expected_cutoff})이 아닌 시각({', '.join(map(str, moved))})의 "
                        "관계 스냅숏을 썼다")
    differ = sum(1 for _c, reported, rebuilt in used if reported != rebuilt)
    if differ:
        problems.append(f"요청 {differ}건에서 추천 함수가 쓴 관계 스냅숏의 해시가 같은 기준 시각으로 다시 만든 것과 다르다")
    return problems


def sample_problems(sample: dict) -> list[str]:
    """표본이 시간 순서 검사를 할 수 있게 짜여 있는지 본다."""
    start = sample["eval_start"]
    problems = []
    if not any(event[1] == start for event in sample["events"]):
        problems.append("표본에 평가 시작 시각과 같은 시각의 행동이 없어 시간 순서 검사가 의미 없다")
    if any(min([r["request_ts"], *r["truth_ts"]]) < start for r in sample["requests"]):
        problems.append("평가 요청이나 정답이 평가 시작 시각보다 앞선다")
    return problems


def environment_warning(frozen: dict | None, current: dict) -> str | None:
    """기준을 얼린 환경과 지금 환경이 다르면 경고 문장을 돌려준다. 실패로 보지는 않는다."""
    if not frozen or frozen == current:
        return None
    return (f"경고: 기준을 얼린 환경({frozen})과 지금 환경({current})이 다르다. "
            "결과가 달라지면 코드가 아니라 환경 차이일 수 있다")


def segments(sample: dict) -> dict[str, dict[str, str]]:
    """요청을 구간으로 나눈다. 표본에 정보가 없는 구분은 비워 둔다."""
    seen_users = {event[2] for event in sample["events"] if event[1] < sample["cutoff"]}
    out = {}
    for request in sample["requests"]:
        kind = request.get("request_kind")
        out[request["request_id"]] = {
            "사용자": "기존 사용자" if request["user"] in seen_users else "신규 사용자",
            "요청 종류": {"view": "조회 요청", "cart": "장바구니 요청"}.get(kind, "") if kind else "",
        }
    return out


SEGMENT_GROUPS = {"사용자": ("기존 사용자", "신규 사용자"), "요청 종류": ("조회 요청", "장바구니 요청")}


def _delta(value) -> str:
    return "계산 불가" if value is None else f"{value:+.4f}"


def segment_rows(base_rows: list[dict], cur_rows: list[dict], seg: dict[str, dict[str, str]]) -> list[list[str]]:
    """구간별 요청 수와 기준·지금 평균, 차이를 표 행으로 만든다. 표본에 없는 구간은 그렇게 적는다."""
    rows = []
    for group, names in SEGMENT_GROUPS.items():
        for name in names:
            ids = [r["request_id"] for r in base_rows if seg.get(r["request_id"], {}).get(group) == name]
            if not ids:
                rows.append([group, name, "0", "표본에 없음", "", "", ""])
                continue
            pick = set(ids)
            base = mean_metrics([r for r in base_rows if r["request_id"] in pick])
            cur = mean_metrics([r for r in cur_rows if r["request_id"] in pick])
            rows.append([group, name, str(len(ids)), f"{base['ndcg']:.4f} → {cur['ndcg']:.4f}",
                         _delta(cur["ndcg"] - base["ndcg"]), f"{base['recall']:.4f} → {cur['recall']:.4f}",
                         _delta(cur["recall"] - base["recall"])])
    return rows


def report_markdown(*, base_metrics: dict, cur_metrics: dict, intervals: dict, verdict: dict,
                    seg_rows: list[list[str]], changed: int, total: int, env_note: str | None) -> str:
    """품질 변경 보고서를 마크다운으로 만든다. 채택 여부는 담당자가 정한다."""
    lines = ["# ML 품질 변경 보고서", "", f"> {NOTICE}", ""]
    if env_note:
        lines += [f"> {env_note}", ""]
    lines += [f"추천이 바뀐 요청: {changed}건 / {total}건", "",
              "## 1. 전체 지표", "", "| 지표 | 기준 | 지금 | 차이 | 차이의 95% 구간(사용자 단위 재표집) |",
              "|---|---|---|---|---|"]
    for m in METRICS:
        ci = intervals[m]["ci95"]
        ci_text = "계산 불가" if ci[0] is None else f"{ci[0]:+.4f} – {ci[1]:+.4f}"
        lines.append(f"| {METRIC_NAMES[m]} | {base_metrics[m]:.4f} | {cur_metrics[m]:.4f} | "
                     f"{_delta(intervals[m]['mean_delta'])} | {ci_text} |")
    lines += ["", "## 2. 팀 판정 함수 결과 (참고)", "", "| 기준 | 값 | 조건 | 충족 |", "|---|---|---|---|"]
    for c in verdict["criteria"]:
        value = "계산 불가" if c["value"] is None else (f"{c['value']:+.4f}" if isinstance(c["value"], float) else c["value"])
        lines.append(f"| {c['metric']} | {value} | {c['operator']} {c['threshold']} | {'예' if c['passed'] else '아니오'} |")
    lines += ["", f"판정 함수의 결론: `{verdict['reason']}`. 합성 표본은 요청 수가 적어 이 결론으로 채택을 정하지 않는다.",
              "", "## 3. 구간별 지표", "", "| 구분 | 구간 | 요청 수 | NDCG@10 기준 → 지금 | 차이 | Recall@10 기준 → 지금 | 차이 |",
              "|---|---|---|---|---|---|---|"]
    lines += ["| " + " | ".join(r) + " |" for r in seg_rows]
    lines += ["", "## 4. 실제 평가 데이터로 기준 판과 후보 판을 비교하는 방법", "",
              "`ml/rec_model/evaluation/README.md`의 순서를 따른다. 저장소 루트에서 실행한다. 같은 고정 요청으로 "
              "기준 판(변경 전 커밋)과 후보 판(변경한 코드)의 순위 파일을 각각 만든 뒤 한 번에 비교한다. "
              "순위 폴더는 이미 있으면 덮어쓰지 않으므로 판마다 다른 폴더를 쓴다.", "", "```",
              "# 1) 기준 판을 체크아웃한 상태에서",
              "python -B -m ml.rec_model.evaluation.generate_rankings --frozen <고정 요청 폴더> --model-folder <모델 폴더> "
              "--events <events.sqlite> --relations <neighbors.json> --interest-batches <interest-batches.json> --output <기준 순위 폴더>",
              "# 2) 후보 판을 체크아웃한 상태에서(같은 고정 요청, 다른 출력 폴더)",
              "python -B -m ml.rec_model.evaluation.generate_rankings --frozen <고정 요청 폴더> --model-folder <모델 폴더> "
              "--events <events.sqlite> --relations <neighbors.json> --interest-batches <interest-batches.json> --output <후보 순위 폴더>",
              "# 3) 두 판의 규칙 순위를 같은 요청끼리 비교(지표마다 한 번씩: ndcg, recall)",
              "python -B -m ml.rec_model.evaluation.comparison --candidate <후보 순위 폴더>/rules.jsonl "
              "--baseline <기준 순위 폴더>/rules.jsonl --metric ndcg --repeats 1000 --seed 20261116 --output comparison-ndcg.json",
              "```", "",
              "`ranking_modes` 명령은 한 판 안에서 규칙 순위와 모델 결합 순위를 비교하는 것이라, 변경 전후 비교에는 쓰지 않는다.",
              "", "채택하면 담당자가 `python harness/ml_quality/check.py freeze`로 기준을 새로 얼린다.", ""]
    return "\n".join(lines)


# ---- 외부 연결: 표본 읽기, 팀 코드 호출, 파일 쓰기 ----

def _import_team_code():
    for path in (REPO_ROOT, REPO_ROOT / "data-pipeline"):
        if str(path) not in sys.path:
            sys.path.insert(0, str(path))
    from ml.rec_model.evaluation.comparison import score_ranked_row
    from ml.rec_model.ranking_replay import recommend
    from reco.team_replay import load_policy, snapshot
    return recommend, score_ranked_row, load_policy, snapshot


def current_environment() -> dict[str, str]:
    import numpy
    return {"python": platform.python_version(), "numpy": numpy.__version__}


def _write_events(database: Path, events: list[list]) -> None:
    connection = sqlite3.connect(database)
    try:
        connection.execute("""CREATE TABLE events (
            event_id TEXT PRIMARY KEY, ts INTEGER, row_no INTEGER, source TEXT,
            user_id INTEGER, item_id INTEGER, action INTEGER, category TEXT,
            brand TEXT, price REAL, raw_session TEXT)""")
        ordered = sorted(events, key=lambda e: (e[1], e[0]))
        connection.executemany(
            "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(e[0], e[1], row, "sample", e[2], e[3], e[4], e[5], "", e[6], "") for row, e in enumerate(ordered)],
        )
        connection.commit()
    finally:
        connection.close()


def score_rankings(sample: dict, rankings: dict[str, list]) -> list[dict]:
    """요청별 추천 목록을 팀 채점 함수로 채점한다. 표본 요청 순서를 따른다."""
    _recommend, score_ranked_row, _load, _snap = _import_team_code()
    rows = []
    for request in sample["requests"]:
        ranked = list(rankings.get(request["request_id"], []))[:TOP_K]
        rows.append(score_ranked_row({
            "request_id": request["request_id"], "user": request["user"],
            "eligible_purchase_ids": request["eligible_purchase_ids"],
            "candidate_ids": ranked, "ranked_ids": ranked,
        }))
    return rows


def evaluate(sample_path: Path = SAMPLE) -> dict:
    """고정 표본으로 팀 추천 함수를 돌려 요청별 추천 목록, 채점 결과, 학습 구간 마지막 시각을 돌려준다."""
    recommend, _score, load_policy, snapshot = _import_team_code()
    raw = sample_path.read_bytes()
    sample = json.loads(raw)
    # 줄바꿈 변환(CRLF)으로 팀원 PC마다 해시가 달라지지 않게 LF로 맞춰 해시한다.
    receipt = {"sample": "harness", "manifest_sha256": sha256(raw.replace(b"\r\n", b"\n")).hexdigest()}
    rankings = {}
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        database = root / "events.sqlite"
        _write_events(database, sample["events"])
        config = load_policy()
        used = []   # 요청마다 추천 함수가 실제로 쓴 스냅숏: (알려 준 기준 시각, 알려 준 해시, 그 시각으로 다시 만든 스냅숏)
        for request in sample["requests"]:
            result = recommend(database, config, root, receipt, sample["cutoff"], request["request_id"])
            rankings[request["request_id"]] = list(result["recommended_item_ids"][:TOP_K])
            used_cutoff = int(datetime.fromisoformat(result["cutoff"]).timestamp())
            used.append((used_cutoff, result["relation_sha256"], snapshot(database, config, root, receipt, used_cutoff)[1]))
    scored = score_rankings(sample, rankings)
    return {
        "sample": sample,
        "rankings": rankings,
        "scored": scored,
        "metrics": mean_metrics(scored),
        "requests": len(scored),
        "train_last_ts": max(info["support"]["newest_event_ts"] for _c, _h, info in used),
        "snapshot_problems": snapshot_problems(sample["cutoff"], [(c, h, info["sha256"]) for c, h, info in used]),
        "eval_start_ts": sample["eval_start"],
        "sample_problems": sample_problems(sample),
        "sample_sha256": receipt["manifest_sha256"],
    }


def problems_without_baseline(result: dict) -> list[str]:
    """기준과 상관없이 실패로 볼 문제: 표본 구성, 시간 순서."""
    leak = leak_problem(result["train_last_ts"], result["eval_start_ts"])
    return list(result["sample_problems"]) + list(result["snapshot_problems"]) + ([leak] if leak else [])


def sample_mismatch(baseline: dict, result: dict) -> list[str]:
    """기준 파일이 지금 표본으로 만든 것인지 본다. 추천 목록이 다른 것은 보지 않는다(report도 쓴다)."""
    problems = []
    if baseline.get("sample_sha256") != result["sample_sha256"]:
        problems.append("고정 표본이 기준을 만든 뒤 바뀌었다. 표본을 되돌리거나 담당자 승인 뒤 freeze한다")
    if "rankings" not in baseline:
        problems.append("기준 파일에 추천 목록이 없다. 담당자 승인 뒤 freeze로 다시 만든다")
    elif set(baseline["rankings"]) != set(result["rankings"]):
        problems.append("기준 파일의 요청 번호가 표본의 요청 번호와 다르다. 담당자 승인 뒤 freeze로 다시 만든다")
    return problems


def baseline_problems(baseline: dict, result: dict) -> list[str]:
    """기준 파일과 지금 결과를 비교해 실패로 볼 문제를 돌려준다."""
    problems = sample_mismatch(baseline, result)
    if "rankings" in baseline:
        problems += ranking_diffs(baseline["rankings"], result["rankings"])
    return problems


def _load_baseline() -> dict | None:
    return json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else None


def _freeze(result: dict) -> int:
    refused = problems_without_baseline(result)
    if refused:
        for line in refused:
            print(f"기준을 쓰지 않음: {line}")
        return 1
    baseline = {"rankings": result["rankings"], "metrics": result["metrics"], "requests": result["requests"],
                "sample_sha256": result["sample_sha256"], "environment": current_environment()}
    BASELINE.write_text(json.dumps(baseline, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(f"기준 저장: 요청 {result['requests']}건의 추천 목록 (참고 지표 NDCG@10 {result['metrics']['ndcg']:.9f}, "
          f"Recall@10 {result['metrics']['recall']:.9f})")
    return 0


def _report(result: dict, baseline: dict) -> int:
    from ml.rec_model.evaluation.comparison import paired_interval
    from ml.rec_model.evaluation.ranking_modes import decision
    refused = sample_mismatch(baseline, result)
    if refused:   # 바뀐 표본이나 요청 번호로 옛 추천 목록을 채점하면 틀린 차이가 나오므로 보고서를 만들지 않는다
        for line in refused:
            print(f"실패: {line}")
        return 1
    sample = result["sample"]
    base_rows = score_rankings(sample, baseline["rankings"])
    cur_rows = result["scored"]
    intervals = {m: paired_interval(cur_rows, base_rows, m, REPEATS, SEED) for m in METRICS}
    targets = json.loads(TARGETS.read_text(encoding="utf-8"))
    with_truth = sum(1 for r in base_rows if r["has_truth"])
    verdict = decision(intervals["ndcg"], intervals["recall"], targets["T-RET-05"],
                       purchase_requests=with_truth, minimum_requests=targets["T-RET-02"]["rec_purchase_requests"])
    changed = sum(1 for rid, items in result["rankings"].items() if list(baseline["rankings"].get(rid, [])) != items)
    print(report_markdown(
        base_metrics=mean_metrics(base_rows), cur_metrics=result["metrics"], intervals=intervals, verdict=verdict,
        seg_rows=segment_rows(base_rows, cur_rows, segments(sample)), changed=changed, total=len(cur_rows),
        env_note=environment_warning(baseline.get("environment"), current_environment())))
    problems = problems_without_baseline(result)
    for line in problems:
        print(f"실패: {line}")
    return 1 if problems else 0


def main(argv: list[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if argv not in (["check"], ["freeze"], ["report"]):
        print(__doc__)
        return 2
    result = evaluate()
    if argv == ["freeze"]:
        return _freeze(result)
    baseline = _load_baseline()
    if baseline is None:
        print("기준 파일이 없다. 담당자 승인 뒤 freeze로 만든다.")
        return 1
    if argv == ["report"]:
        return _report(result, baseline)
    warning = environment_warning(baseline.get("environment"), current_environment())
    if warning:
        print(warning)
    problems = baseline_problems(baseline, result) + problems_without_baseline(result)
    for line in problems:
        print(f"실패: {line}")
    m = result["metrics"]
    print(f"ML 동작 보존: 요청 {result['requests']}건 / {'실패 ' + str(len(problems)) + '건' if problems else '통과'} "
          f"(참고 지표 NDCG@10 {m['ndcg']:.9f}, Recall@10 {m['recall']:.9f})")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
