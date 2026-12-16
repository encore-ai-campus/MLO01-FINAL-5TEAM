"""Compare identical inputs while exposing different accepted/late populations."""
import argparse
import json
from pathlib import Path


def quantile(values, probability):
    values = sorted(values)
    if not values:
        return None
    at = (len(values) - 1) * probability
    low = int(at)
    high = min(low + 1, len(values) - 1)
    return values[low] + (values[high] - values[low]) * (at - low)


def unique(rows, key):
    result = {row[key]: row for row in rows}
    if len(result) != len(rows):
        raise ValueError(f'Duplicate {key} in evidence')
    return result


def compare(cases):
    if set(cases) != {'asap', '500ms', '1s'}:
        raise ValueError('All three conditions are required')
    decisions = {label: unique(case['decisions'], 'event_id') for label, case in cases.items()}
    inputs = set(decisions['asap'])
    if any(set(values) != inputs for values in decisions.values()):
        raise ValueError('Conditions do not cover identical input events')
    common = set(inputs)
    timings = {}
    for label, case in cases.items():
        passed = {key for key, value in decisions[label].items() if value['judge_result'] == 'passed'}
        timings[label] = unique(case['timings'], 'event_id')
        if set(timings[label]) != passed:
            raise ValueError('Passed events and measured timings differ')
        common &= passed
    common_passed = set(common)
    common = {key for key in common if len({values[key].get('session_id') for values in decisions.values()}) == 1}
    result = {'physical_duplicate_deliveries_by_condition': {label: case['report'].get('receipt_audit',{}).get('duplicate_source_deliveries',0) for label,case in cases.items()}, 'timings_include_faults': True, 'input_events': len(inputs), 'common_passed_events': len(common_passed),
              'common_comparable_events': len(common), 'conditions': {},
              'note': 'Primary latency covers passed events; common cohort makes the populations identical. Policy exclusions are not transport loss. Physical duplicate deliveries are preserved separately; comparisons use unique original source IDs. Recovered fault timings are not a clean performance comparison.'}
    for label in ('asap', '500ms', '1s'):
        case = cases[label]
        counts = {}
        for row in decisions[label].values():
            counts[row['judge_result']] = counts.get(row['judge_result'], 0) + 1
        changed = [{'event_id': key, 'asap': decisions['asap'][key]['judge_result'],
                    'current': decisions[label][key]['judge_result'],
                    'asap_session_id':decisions['asap'][key].get('session_id'),
                    'current_session_id':decisions[label][key].get('session_id')} for key in sorted(inputs)
                   if (decisions['asap'][key]['judge_result'],decisions['asap'][key].get('session_id')) !=
                      (decisions[label][key]['judge_result'],decisions[label][key].get('session_id'))]
        values = [timings[label][key]['kafka_to_redis_ms'] for key in common]
        result['conditions'][label] = {'decision_counts': counts, 'decision_differences_from_asap': changed,
            'primary': case['report']['latency']['kafka_to_redis'],
            'common_cohort_p95_ms': quantile(values, .95), 'common_cohort_p99_ms': quantile(values, .99),
            'common_cohort_negative_latency_count': sum(value < 0 for value in values),
            'targets': case['report']['targets'], 'integrity': case['report']['integrity']}
    return result


def markdown(report):
    lines = ['# 동일 하루치 판정 트리거 비교', '',
        f"입력 {report['input_events']:,}건, 세 조건 모두 통과한 대상 {report['common_passed_events']:,}건. "
        f"세션 판정까지 같은 공통 비교 대상 {report['common_comparable_events']:,}건.", '',
        '**원본·정제의 전체 입력 보관과 통과 행동의 Redis·피처 반영을 구분한다.** 늦음·중복·형식 오류는 별도로 세며, 기본 p95/p99는 통과한 행동만의 값이다. 공통 대상 수치도 함께 제공한다.', '',
        '| 트리거 | 통과 | 늦음 | 기타 제외 | 통과 p95/초 | 통과 p99/초 | 공통 p95/초 | 공통 p99/초 | ASAP 대비 판정 차이 |',
        '|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for label, case in report['conditions'].items():
        counts = case['decision_counts']
        def seconds(value):
            return '미측정' if value is None else f'{value / 1000:.3f}'
        lines.append(f"| {label} | {counts.get('passed', 0)} | {counts.get('late', 0)} | "
                     f"{sum(counts.values())-counts.get('passed',0)-counts.get('late',0)} | "
                     f"{seconds(case['primary']['p95_ms'])} | {seconds(case['primary']['p99_ms'])} | "
                     f"{seconds(case['common_cohort_p95_ms'])} | {seconds(case['common_cohort_p99_ms'])} | "
                     f"{len(case['decision_differences_from_asap'])} |")
    lines += ['', '목표는 기존 p95 3초·p99 5초를 유지한다. 모집단이 다른 수치만 보고 개선으로 판단하지 않는다. 전송 누락·중복, Delta 동기화, 목표별 판정은 각 조건의 verification.json과 함께 확인한다.']
    return '\n'.join(lines) + '\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('split_root', type=Path)
    parser.add_argument('run')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    cases = {}
    for label in ('asap', '500ms', '1s'):
        folder = args.split_root / (args.run + '-case' + label)
        cases[label] = {key: json.loads((folder / filename).read_text(encoding='utf-8'))
            for key, filename in [('report', 'verification.json'), ('decisions', 'decision-events.json'), ('timings', 'timing-events.json')]}
    report = compare(cases)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    args.output.with_suffix('.md').write_text(markdown(report), encoding='utf-8')


if __name__ == '__main__':
    main()
