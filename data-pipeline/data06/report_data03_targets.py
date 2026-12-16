"""Publish the target comparison alongside a running Data-03 benchmark."""
import argparse
import json
import time
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


MODES = {'spark-500ms': 'Spark Redis 0.5초', 'spark-1s': 'Spark Redis 1초', 'direct': 'Kafka 직접 읽기'}


def verdict(passed):
    return '충족' if passed else '미달'


def render(report):
    state = '완료' if report['complete'] else '중단' if report.get('error') else '진행 중'
    lines = [
        '# 2주-데이터-03 하루치 10배속 목표 대조', '',
        f"실행 {state} · 입력 {report['events']:,}건 · 워밍업 {report['warmup']}건", '',
        '| Redis 방식 | 행동→판정 | 판정→정제 | 정제→Redis | 전체 p95 / p99 | T-LAT-02 p95 ≤ 3초 | p99 ≤ 5초 비교 | T-FRS-01 5초 비교 | 저장소 대조 |',
        '| --- | --- | --- | --- | --- | --- | --- | --- | --- |',
    ]
    for mode, label in MODES.items():
        case = report['cases'].get(mode)
        if case is None:
            status = state if (report.get('running') or {}).get('mode') == mode else '미실측'
            lines.append(f'| {label} | — | — | — | — | {status} | — | — | — |')
            continue
        latency = case['latency']
        metrics = [latency[key] for key in ('action_to_decision', 'decision_to_refined',
                                           'refined_to_redis', 'action_to_redis')]
        cells = [f"{m['p95_ms']/1000:.3f} / {m['p99_ms']/1000:.3f}" for m in metrics]
        freshness = latency['freshness']
        events = freshness['events']
        fresh = freshness['by_threshold']['5s']['end_of_input']
        integrity = case['sink_integrity']
        counts = (integrity['missing_or_extra_origin_positions'],
                  integrity['duplicate_delta_origin_positions'], integrity['redis_double_applications'])
        store = f"{verdict(not any(counts))} ({' / '.join(map(str, counts))})"
        lines.append(f"| {label} | {' | '.join(cells)} | {verdict(metrics[-1]['p95_ms'] <= 3000)} | "
                     f"{verdict(metrics[-1]['p99_ms'] <= 5000)} | {fresh:,}/{events:,} "
                     f"({100*fresh/events:.2f}%), 99% {verdict(fresh*100 >= events*99)} | {store} |")
    lines += [
        '', '구간별 지연 단위는 초이며 각 값은 p95 / p99 순서다. '
        '저장소 대조의 괄호는 원본 위치 차이 / Delta 중복 / Redis 중복 반영이다.',
        '',
        '| 항목 | 판정 범위 |', '| --- | --- |',
        '| T-LAT-02 | 기존 로컬 목표인 행동 Kafka→Redis 전체 p95 3초 이하를 적용한다. |',
        '| T-FRS-01 | 팀 요구사항의 목표 비율은 99%다. 구간 종료 시 미반영 건은 실패로 센다. '
        '공식 제한 시간과 관측 창은 미확인이며, 표에서는 마지막 입력 도착 시점을 종료 시점으로 잡고 '
        '5초로 비교한다. 전체 p99 5초와 별도 지표다. |',
        '| T-SYNC-01 | 60초 내 표본 키 100% 일치가 기준이다. 이번 시험은 최종 상태를 대조한다. '
        '이전 별도 동기화 시험 556/556, 최대 49.403초. |',
        '| T-DQ-01 | 재시작·부분 실패 후 누락·중복 0건이 기준이다. 이번 표는 정상 부하의 저장소 대조 결과다. |',
        '', '## PM 댓글', '',
    ]
    if report['complete']:
        results = ', '.join(
            f"{MODES[mode]} {case['latency']['action_to_redis']['p95_ms']/1000:.3f}/"
            f"{case['latency']['action_to_redis']['p99_ms']/1000:.3f}초"
            for mode, case in report['cases'].items())
        lines.append(f'@ducks9372 #19 동일 하루치 {report["events"]:,}건의 10배속 비교를 완료했습니다. '
                     f'전체 p95/p99는 {results}입니다. 구간별 지연, p95 3초 목표 대조, '
                     '5초 기준 신선도 및 정상 부하 저장소 대조를 첨부했습니다.')
    else:
        lines.append(f'@ducks9372 #19 하루치 10배속 비교 상태는 {state}입니다. '
                     '완료된 조건은 지연·신선도 목표와 대조해 첨부 자료에 기록했습니다.')
    return '\n'.join(lines) + '\n'


def publish(destination, payload):
    report = json.loads(payload)
    body = render(report)
    document = destination / '19_하루치_10배속_목표_대조.md'
    temporary = document.with_suffix('.md.tmp')
    temporary.write_text(body, encoding='utf-8')
    temporary.replace(document)
    target = destination / '19_하루치_10배속_목표_대조.zip'
    temporary = target.with_suffix('.zip.tmp')
    with ZipFile(temporary, 'w', compression=ZIP_DEFLATED) as archive:
        archive.writestr('README.md', body)
        archive.writestr('verification.json', payload)
    temporary.replace(target)
    return report['complete'] or bool(report.get('error'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest', type=Path)
    parser.add_argument('destination', type=Path)
    parser.add_argument('--watch', action='store_true')
    args = parser.parse_args()
    previous = None
    while True:
        try:
            payload = args.manifest.read_bytes()
            if payload != previous:
                if publish(args.destination, payload):
                    return
                previous = payload
        except PermissionError:
            if not args.watch:
                raise
        if not args.watch:
            return
        time.sleep(15)


if __name__ == '__main__':
    main()
