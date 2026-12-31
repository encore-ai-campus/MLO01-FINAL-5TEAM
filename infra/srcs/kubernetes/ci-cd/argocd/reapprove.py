"""Admin-only reapproval of an archived, pre-mutation GitOps recovery block.

Run on the Jenkins storage node with the reviewed dev release modules.
No free-form candidate, upstream impersonation, CI trigger or approval input.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import time
import xml.etree.ElementTree as ET

import pending_cd as pending
import release
import rollout

HOME = Path('/var/lib/jenkins-ci')
ROOT = HOME.parent / 'team5-cd-success'
CI = HOME.parent / 'team5-ci-success/success.json'
FLAGS = ('CD_GITOPS_ENABLED', 'CD_APPLY_ENABLED', 'CD_RECHECK_ENABLED',
         'CD_DISCORD_APPROVAL_ENABLED', 'CD_STREAM_ENABLED')


def require(test, message):
    if not test:
        raise ValueError(message)


def check_history(record, ci, cd):
    builds = HOME / 'jobs'
    src = builds / 'team5-ci/builds' / str(ci)
    failed = builds / 'team5-cd/builds' / str(cd)
    require(ET.parse(src / 'build.xml').findtext('result') == 'SUCCESS', 'CI not successful')
    xml = ET.parse(failed / 'build.xml')
    causes = list(xml.iter('org.jenkinsci.plugins.workflow.support.steps.build.BuildUpstreamCause'))
    require(xml.findtext('result') == 'FAILURE' and len(causes) == 1
            and causes[0].findtext('upstreamProject') == 'team5-ci'
            and causes[0].findtext('upstreamBuild') == str(ci), 'Wrong CD origin')
    src, failed = (p / 'archive/.ci-results' for p in (src, failed))
    raw = (src / 'candidate.json').read_bytes()
    require(raw == (failed / 'candidate.json').read_bytes() == record['candidate_text'].encode(),
            'Archived bytes differ')
    rows = [json.loads(line) for line in (failed / 'deployment.jsonl').read_bytes().splitlines()]
    require([r['event'] for r in rows] == ['candidate', 'recovery-blocked', 'error']
            and all(r['app'] == 'batch' for r in rows), 'Not a clean preflight failure')
    plan = pending.read(failed / 'plan.json')
    require(pending.digest(plan) == record['plan_hash'], 'Prior plan differs')
    for ledger in (src / 'ci-success.json', CI):
        check_receipts(record['candidate'], pending.read(ledger), ci)
    return plan, rows[1]


def check_receipts(candidate, ledger, ci):
    require(ledger['phase'] == 'ci', 'Not CI evidence')
    for entry in candidate['images'].values():
        for target in entry['targets']:
            item = ledger['services'][target]
            require(item['build'] == ci and item['commit'] == candidate['commit']
                    and item['image'] == entry['image'] and item['digest'] == entry['image'].split('@')[1],
                    'Receipt mismatch for ' + target)


def check_review(record, ci, dev, main):
    candidate = pending.validate(record)
    require(record['state'] == 'review' and record.get('last_reason') == 'recovery-blocked'
            and 'approval' not in record and not record.get('rebuild_only') and record['source_build'] == ci,
            'Not an unapproved recovery block')
    require(candidate['commit'] == dev and candidate['gitops_revision'] == main
            and pending.eligible(candidate) and pending.covers(candidate, record),
            'Stale or incomplete candidate')
    return candidate


def replan(candidate, prior, block):
    require(os.environ['CD_SPARK_PROFILE'] == 'spark-nov-full', 'Profile changed')
    plan = release.preview(release.build_plan(candidate, feedback=True, profile='spark-nov-full', streams=True))
    expected = json.loads(json.dumps(prior))
    require(expected['applications']['delta']['action'] == 'guarded', 'Unexpected old scope')
    expected['applications']['delta']['action'] = 'hold-cutover'
    require(plan == expected, 'Expected only Delta to be held')
    pair = [plan['commit'], plan['gitops_revision']]
    require([block['source'], block['base']] == pair, 'Stale block')
    prefix = 'missing recovery compatibility: '
    require(block['reason'].startswith(prefix), 'Unknown block')
    missing = set(block['reason'][len(prefix):].split(', '))
    pairs = json.loads(os.environ['CD_RECOVERY_PAIRS'], object_pairs_hook=release.unique)
    require('delta' in missing and all(rollout.approved_pair(pairs.get(app), *pair) for app in missing - {'delta'}),
            'Missing recovery pair')
    return plan


def prepare(args, record):
    candidate = check_review(record, args.ci, args.dev, args.main)
    prior, block = check_history(record, args.ci, args.cd)
    plan = replan(candidate, prior, block)
    fresh = pending.make_record(record['candidate_text'], args.ci, int(time.time()))
    fresh.update(state='waiting', required=pending.union(record, candidate),
                 attempts=record['attempts'], plan_hash=pending.digest(plan),
                 reapproval_of=args.cd)
    pending.validate(fresh)
    print('New approval required:', sorted(k for k, v in plan['applications'].items()
                                           if v['action'] in ('guarded', 'sync')))
    return fresh


def configure(config):
    nodes = list(ET.fromstring(config).iter())
    names = set(pending.SETTINGS) | set(FLAGS) | {'CD_GITOPS_IMAGE_APPS', 'CD_REDIS_LEGACY_SHA256',
                                                 'CD_JOB_EVIDENCE', 'CD_BACKEND_ONLY_REVISION',
                                                 'CD_REPLAY_RUN_ID', 'CD_LIVE_DECISION_RUN_ID'}
    for key in names:
        os.environ.pop(key, None)
    for i, node in enumerate(nodes):
        if node.text in names:
            os.environ[node.text] = nodes[i + 1].text or ''
    require(all(os.getenv(k) == 'true' for k in FLAGS), 'CD controls disabled')
    import runtime_code
    runtime_code.legacy_digest()


def idle():
    for name in ('team5-ci', 'team5-cd'):
        builds = HOME / 'jobs' / name / 'builds'
        last = max((p for p in builds.iterdir() if p.name.isdigit()), key=lambda p: int(p.name))
        require(ET.parse(last / 'build.xml').findtext('result'), 'Build active')


def main():
    import fcntl
    parser = argparse.ArgumentParser()
    for name in ('ci', 'cd'):
        parser.add_argument('--' + name, required=True, type=int)
    for name in ('dev', 'main'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--enqueue', help='exact review fingerprint from preview')
    args = parser.parse_args()
    path = ROOT / pending.PENDING
    config = HOME / 'config.xml'
    with path.open('rb') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        raw, settings = lock.read(), config.read_bytes()
        configure(settings)
        fresh = prepare(args, json.loads(raw))
        fingerprint = hashlib.sha256(raw + fresh['settings'].encode()).hexdigest()
        if args.enqueue is None:
            print('Preview', fingerprint)
            return
        idle()
        require(args.enqueue == fingerprint and path.read_bytes() == raw
                and config.read_bytes() == settings, 'State changed')
        pending.atomic_write(path, fresh)
        print('Scheduled for fresh approval', args.ci, args.cd)


if __name__ == '__main__':
    main()
