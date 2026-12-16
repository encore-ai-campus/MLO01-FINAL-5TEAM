"""Bind the evaluated ranking choice to unchanged model and training-policy bytes."""
import argparse
from hashlib import sha256
import json
import math
from pathlib import Path
import re

RULES = 'cart_recent_purchase_popularity'
HYBRID = 'protected_interest_then_lightgbm'
MODES = {RULES: 'rules', HYBRID: 'hybrid'}


def digest(path):
    return sha256(Path(path).read_bytes()).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def checksum(value):
    require(isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value) is not None,
            'Expected a SHA-256 checksum')
    return value


def read_selection_bytes(data, expected_sha256):
    """Read the reviewed choice from checksum-verified bundle or bootstrap bytes."""
    require(isinstance(data, bytes), 'Expected selection bytes')
    require(sha256(data).hexdigest() == checksum(expected_sha256), 'Selection checksum differs')
    result = json.loads(data)
    require(isinstance(result, dict), 'Expected a selection object')
    return result


def read_selection(path, expected_sha256):
    """Read the explicitly pinned legacy bootstrap file."""
    return read_selection_bytes(Path(path).read_bytes(), expected_sha256)


def selected_mode(selection, policy, *, model_sha256, policy_sha256, retriever_version):
    """Resolve only a reviewed choice for this request's pinned bundle and relation."""
    require(isinstance(selection, dict) and selection.get('scope') == 'evaluated_serving_ranking_selection',
            'Unknown selection scope')
    for field, actual in (('model_sha256', model_sha256), ('policy_sha256', policy_sha256)):
        require(selection.get(field) == checksum(actual), f'Selection {field} differs')
    require(isinstance(retriever_version, str) and bool(retriever_version.strip())
            and selection.get('retriever_version') == retriever_version, 'Selection relation differs')
    checksum(selection.get('comparison_sha256'))
    choice = selection.get('decision')
    require(choice in ('keep_rules', 'recommend_hybrid'), 'Unknown comparison decision')
    ranking = RULES if choice == 'keep_rules' else HYBRID
    require(selection.get('ranking_mode') == ranking and selection.get('mode') == MODES[ranking],
            'Selection mode contradicts the comparison decision')
    field = 'ranking_mode' if ranking == RULES else 'demo_ranking_mode'
    require(policy.get(field) == ranking, f'Policy {field} differs from the selected mode')
    return MODES[ranking]


def rank_selected_team_request(selection, state, event, relations, *, model_sha256,
                               policy_sha256, rec_model_version, **inputs):
    """Use the selected mode; leave the explicit rules/hybrid comparison entry unchanged."""
    from .inference import rank_team_request

    require('mode' not in inputs, 'A caller cannot override the evaluated serving mode')
    mode = selected_mode(selection, state.c, model_sha256=model_sha256,
                         policy_sha256=policy_sha256, retriever_version=relations.version)
    return rank_team_request(state, event, relations, mode=mode,
                             rec_model_version=rec_model_version, **inputs)


def prepare_selection(comparison_path, expected_comparison_sha256, model_folder):
    """Prepare a service setting; do not fit, repack, register or publish a model."""
    from .evaluation.ranking_modes import decision
    from .lineage import load_team_ranker

    comparison_path, model_folder = Path(comparison_path), Path(model_folder)
    data = comparison_path.read_bytes()
    require(sha256(data).hexdigest() == checksum(expected_comparison_sha256), 'Comparison checksum differs')
    report = json.loads(data)
    require(report.get('scope') == 'offline_development_ranking_comparison', 'Unknown comparison scope')
    require(report['ranking_modes'] == {'rules': RULES, 'hybrid': HYBRID}, 'Comparison modes differ')
    targets_path = Path(__file__).resolve().parents[1] / 'retraining/targets.json'
    targets_data = targets_path.read_bytes()
    targets = json.loads(targets_data)
    evidence = report['evidence']
    require(evidence['targets_sha256'] == sha256(targets_data).hexdigest(), 'Comparison thresholds changed')
    counts = report['counts']
    require(type(counts['with_truth']) is int and type(counts['users_with_truth']) is int
            and counts['with_truth'] >= 0 and counts['users_with_truth'] >= 0, 'Invalid comparison counts')
    for value in report['comparisons'].values():
        require(value['unit'] == 'user' and value['users'] == counts['users_with_truth'],
                'Comparison user bootstrap differs')
        interval = value['ci95']
        require(isinstance(interval, list) and len(interval) == 2, 'Invalid comparison interval')
        values = [value['mean_delta'], *interval]
        require(all(x is None or type(x) in (int, float) and math.isfinite(x) for x in values),
                'Nonfinite comparison metric')
        require(all(x is None for x in values) or all(x is not None for x in values)
                and interval[0] <= interval[1], 'Incomplete comparison interval')
    expected = decision(report['comparisons']['ndcg'], report['comparisons']['recall'], targets['T-RET-05'],
                        purchase_requests=counts['with_truth'],
                        minimum_requests=targets['T-RET-02']['rec_purchase_requests'])
    require(report['T-RET-05'] == expected, 'Stored comparison decision differs from its metrics')
    paths = {name: model_folder / name for name in ('ranker.txt', 'policy.json', 'price-model.json', 'request-samples.json')}
    before = {name: digest(path) for name, path in paths.items()}
    for name, key in (('ranker.txt', 'model_sha256'), ('policy.json', 'policy_sha256'),
                      ('price-model.json', 'training_report_sha256'), ('request-samples.json', 'training_requests_sha256')):
        require(before[name] == evidence[key], f'Compared {name} differs')
    from reco.core import timestamp
    policy, _, training = load_team_ranker(model_folder, timestamp(evidence['validation_end_utc']) + 1)
    require(evidence['input_code_version'] == training['input_code_version']
            and evidence['code_version'] == training['code_version'], 'Compared training version differs')
    choice = expected['decision']
    ranking = RULES if choice == 'keep_rules' else HYBRID
    selection = {'scope': 'evaluated_serving_ranking_selection', 'decision': choice,
                 'mode': MODES[ranking], 'ranking_mode': ranking,
                 'comparison_sha256': expected_comparison_sha256,
                 'model_sha256': before['ranker.txt'], 'policy_sha256': before['policy.json'],
                 'retriever_version': evidence['relations']['retriever_version']}
    selected_mode(selection, policy, model_sha256=before['ranker.txt'],
                  policy_sha256=before['policy.json'], retriever_version=selection['retriever_version'])
    require(before == {name: digest(path) for name, path in paths.items()}
            and comparison_path.read_bytes() == data and targets_path.read_bytes() == targets_data,
            'Input changed during selection preparation')
    return selection


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--comparison', type=Path, required=True)
    parser.add_argument('--comparison-sha256', required=True)
    parser.add_argument('--model-folder', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.output.exists() or args.output.is_symlink():
            raise FileExistsError(args.output)
        result = prepare_selection(args.comparison, args.comparison_sha256, args.model_folder)
        with args.output.open('x', encoding='utf-8', newline='\n') as stream:
            stream.write(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + '\n')
        print(json.dumps({'mode':result['mode'], 'selection_sha256':digest(args.output),
                          'deployment_changed':False}))
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
