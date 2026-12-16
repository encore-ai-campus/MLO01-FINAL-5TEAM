"""Pin registration to the data owner's accepted November 27 handoff.

These are provenance checks on recorded training evidence, not proof of how an
untrusted party trained a model. Changing the accepted dataset needs a reviewed
update to this contract; a command-line name cannot replace its checksums.
"""
from hashlib import sha256
import json
from pathlib import Path
import re


SAMPLE = {
    'version': 'rees46-2019-oct-dec-2pct-v1', 'basis_points': 200, 'users': 157092,
    'user_list_sha256': 'b16e4e324097976b19e8c28cec1f817cc1dc1991206d43d103a08bb13321cc47',
}
MANIFEST_SHA256 = '22ea5d001b414985e9989956547b1d94fbb2d3e1513bf52f6e4311674e153703'
IDENTITY_SHA256 = '817064f2b24a80018c32b7a86f05bf40569862aa9316097087f59ab3103f0adc'
USERS_SHA256 = 'd128021c7505ddbba5da9a84c59f3f6c41118f5f0c5deb32166c61d34eb3e709'
OCTOBER_SHA256 = 'bcf5d9e323b8d23359ba1c4bca969d82a3d354cbfebcb93ddb3caf7d138cb6ce'


def require(condition, message):
    if not condition:
        raise ValueError('Official 2% registration: ' + message)


def read_training_report(name, folder):
    filename = 'report.json' if name == 'conversion_model' else 'price-model.json'
    return (Path(folder) / filename).read_bytes()


def validate_official_training(name, folder, receipt, *, report_bytes=None):
    """Reject nonofficial or incomplete evidence before registry/storage writes."""
    try:
        require(name in ('conversion_model', 'rec_model'), 'unsupported model')
        if report_bytes is None:
            report_bytes = read_training_report(name, folder)
        report = json.loads(report_bytes)
        require(report.get('training_executed') is True, 'completed training is required')
        sample = report['sample'] if name == 'conversion_model' else report['training_input']['team_sample']
        require(all(type(sample.get(k)) is type(v) and sample[k] == v for k, v in SAMPLE.items()),
                'sample version, membership checksum or count differs')
        require(receipt.get('sample_version') == SAMPLE['version'], 'receipt sample differs')
        require(receipt.get('dataset_version', receipt.get('train_data_version')) == SAMPLE['version'],
                'receipt dataset differs')
        source = report['training_code']
        commit, files = source['git_commit'], source['files_sha256']
        require(isinstance(commit, str) and re.fullmatch(r'[a-f0-9]{40}|[a-f0-9]{64}', commit),
                'actual training commit is required')
        require(receipt.get('code_version') == commit, 'training and receipt commits differ')
        require(isinstance(files, dict) and bool(files) and all(
            isinstance(k, str) and bool(k) and isinstance(v, str) and re.fullmatch(r'[a-f0-9]{64}', v)
            for k, v in files.items()), 'recorded training sources are incomplete')
        require(source['source_sha256'] == sha256(json.dumps(
            files, sort_keys=True, separators=(',', ':')).encode()).hexdigest(), 'source receipt changed')
        if name == 'conversion_model':
            evidence = report
            require(sample['official_user_list_sha256'] == USERS_SHA256
                    and sample['official_user_count'] == SAMPLE['users'], 'official user file differs')
            october = sample['october_source']
        else:
            evidence = report['training_input']
            require(evidence['sample_users_sha256'] == USERS_SHA256
                    and evidence['sample_users_all_months'] == SAMPLE['users'], 'official user file differs')
            october = evidence['october']
            # Registration checks recorded input identity. Candidate reconstruction
            # belongs to training/evaluation and must not import unsubmitted code.
            feature_version = report.get('input_code_version')
            require(isinstance(feature_version, str) and re.fullmatch(r'[a-f0-9]{64}', feature_version)
                    and receipt.get('feature_version') == feature_version,
                    'recommendation input version differs from the receipt')
            require(report.get('code_version') == commit, 'recommendation training commit differs')
        require(evidence['sample_manifest_sha256'] == MANIFEST_SHA256
                and evidence['sample_identity_manifest_sha256'] == IDENTITY_SHA256,
                'accepted handoff manifest differs')
        require(october['sha256'] == OCTOBER_SHA256 and october['sample_rows'] == 848343
                and october['sample_users'] == 60130, 'October input differs')
        return dict(SAMPLE)
    except (KeyError, TypeError, OSError, json.JSONDecodeError) as exc:
        raise ValueError('Official 2% registration: incomplete training evidence') from exc
