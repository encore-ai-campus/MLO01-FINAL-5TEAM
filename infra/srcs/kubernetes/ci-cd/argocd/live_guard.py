"""Check the live writer separately from Redis consumer offsets and Spark HDFS checkpoints."""
from copy import deepcopy
import hashlib
from ipaddress import ip_address
import json
import os
import re

import release
import job_guard

APP = 'live-decision'
TOPICS = ('rec_behavior_live', 'rec_behavior_live_clean')


def live_run():
    run = os.environ.get('CD_LIVE_DECISION_RUN_ID', '')
    if not re.fullmatch(r'[a-zA-Z0-9_.-]+', run):
        raise ValueError('Missing or invalid live run identity')
    return run


def pod_cursor(report, pod):
    """Use only the single Ready writer's own addresses, including source NAT."""
    status = pod['status']
    ip = status.get('podIP')
    owner = report['owner']
    if not isinstance(ip, str) or not isinstance(owner, str) or owner not in (ip, status.get('hostIP')):
        raise ValueError('Live journal identity mismatch')
    for address in (ip, owner):
        parsed = ip_address(address)
        if parsed.is_unspecified or parsed.is_multicast or parsed.is_loopback:
            raise ValueError('Invalid live writer address')
    return cursor(report, owner)


def cursor(report, ip):
    run = report['run']
    bounds = report['bounds']
    count = len(bounds)
    retention = report['contract'][4]
    if (not run or run != live_run() or not ip or report['owner'] != ip
            or report['journal'] != 'live-judge-' + run or not re.fullmatch('[a-zA-Z0-9_.-]+', run)
            or not re.fullmatch('[a-f0-9]{64}', report['broker'])
            or (report['topic'], report['output']) != TOPICS or not count
            or type(retention) is not int or retention <= 0
            or report['contract'] != [run, *TOPICS, count, retention, run + '-kafka-judge']):
        raise ValueError('Live journal identity mismatch')
    batch, clock, ends = report['cursor']
    if (type(batch) is not int or batch < 0 or type(clock) is not int
            or set(ends) != set(map(str, range(count)))):
        raise ValueError('Invalid live cursor')
    caught = True
    for index, (low, high) in enumerate(bounds):
        end = ends[str(index)]
        if not all(type(n) is int for n in (low, end, high)) or not 0 <= low <= end <= high:
            raise ValueError('Live input gap')
        caught = caught and end == high
    return dict(contract=report['contract'], broker=report['broker'], journal=report['journal'],
                cursor=report['cursor'], caught_up=caught, journal_valid=True)


def frozen_positions(ends):
    if (not isinstance(ends, dict) or set(ends) != set(map(str, range(len(ends))))
            or any(type(value) is not int or value < 0 for value in ends.values()) or not any(ends.values())):
        raise ValueError('Missing or invalid Spark next offsets')
    return ends


def handoff_args(ends, transcript=None):
    """Only produce first-start arguments after the frozen offsets pass the read-only check."""
    args = ['--retained-handoff', '--handoff', json.dumps(frozen_positions(ends), sort_keys=True)]
    if transcript is None:
        return ['--check-handoff', *args]
    lines = [line for line in transcript.splitlines() if line.startswith('LIVE_')]
    if len(lines) != 2 or not re.fullmatch(r'LIVE_HANDOFF_CHECKED [1-9][0-9]* state_changes [0-9]+', lines[0]):
        raise ValueError('Missing retained history check')
    match = re.fullmatch(r"LIVE_HANDOFF_VERIFIED ([{]['0-9:, ]+[}])", lines[1])
    if not match or frozen_positions(json.loads(match[1].replace("'", '"'), object_pairs_hook=release.unique)) != ends:
        raise ValueError('Verified Kafka boundary differs from Spark')
    return args


def frozen_window(receipt):
    if (receipt['ingress_paused'] is not True or receipt['spark_stopped'] is not True
            or receipt['checkpoint_preserved'] is not True or receipt['isolation'] != 'read_committed'
            or type(receipt['redis_db']) is not int or receipt['redis_db'] != 1
            or any(type(receipt[key]) is not int or receipt[key] != 0 for key in ('spark_lag', 'redis_lag'))
            or receipt['journal'] != 'live-judge-' + live_run()
            or receipt['run'] != live_run()
            or not re.fullmatch('[a-f0-9]{64}', receipt['broker'])
            or not re.fullmatch(re.escape(release.images.REPO) + r':data06-sha-[a-f0-9]{7}@sha256:[a-f0-9]{64}',
                                receipt['image'])):
        raise ValueError('Unverified frozen window')
    return frozen_positions(receipt['spark_next'])


def check_progress(report, ends):
    """Allow a caught-up writer to advance from the verified handoff, never across a gap."""
    batch, _, current = report['cursor']
    if current == ends:
        return
    if current.keys() != ends.keys() or batch != sum(current.values()):
        raise ValueError('Live partition set or batch differs from committed positions')
    for key, start in ends.items():
        low, high = report['bounds'][int(key)]
        if not low <= start <= current[key] == high:
            raise ValueError('Live handoff gap, regression or pending input')


def retained_evidence(proof, image):
    receipt, report = proof['handoff'], proof['report']
    ends = frozen_window(receipt)
    if not receipt.get('check_log'):
        raise ValueError('Missing check log')
    handoff_args(ends, receipt['check_log'])
    if (receipt['run'] != report['run'] or receipt['image'] != image
            or receipt['broker'] != report['broker'] or receipt['journal'] != report['journal']):
        raise ValueError('First writer must match the frozen Spark and Redis boundary')
    check_progress(report, ends)


def active_contract(doc):
    """Pin the reviewed writer layout and run. Image promotion has separate digest and approval gates."""
    run = live_run()
    spec = doc['spec']
    if (doc['kind'] != 'Deployment' or doc['metadata']['name'] != APP
            or doc['metadata']['namespace'] != 'default' or type(spec['replicas']) is not int
            or spec['replicas'] != 1 or spec['strategy'] != {'type': 'Recreate'} or spec.get('paused')):
        raise ValueError('Invalid active writer layout')
    layout = deepcopy(doc)
    container, = layout['spec']['template']['spec']['containers']
    if (container['name'] != APP or container.get('args')
            or not re.fullmatch(re.escape(release.images.REPO) + r':data06-sha-[a-f0-9]{7}@sha256:[a-f0-9]{64}',
                                container.pop('image'))):
        raise ValueError('Invalid active writer image or persistent handoff arguments')
    raw = json.dumps([run, layout], sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(raw.encode()).hexdigest()


def first_start(window, transcript, staged):
    """Check the offline rehearsal against the exact dormant deployment before printing start arguments."""
    spec = staged['spec']
    container, = spec['template']['spec']['containers']
    if (staged['kind'] != 'Deployment' or staged['metadata']['name'] != APP
            or staged['metadata']['namespace'] != 'default' or spec['strategy'] != {'type': 'Recreate'}
            or type(spec['replicas']) is not int or spec['replicas'] != 0 or spec.get('paused')
            or container['name'] != APP or container['image'] != window['image'] or container.get('args')
            or container['command'] != ['python3', '-u', '/opt/data06/live_decision.py']):
        raise ValueError('Unexpected staged writer or handoff image')
    return handoff_args(frozen_window(window), transcript)


def activation(items, proof, revision):
    deployments = {o['metadata']['name']: o for o in items if o['kind'] == 'Deployment'}
    old = 'live-spark-decision'
    pods = release.non_evicted_pods(o for o in items if o['kind'] == 'Pod')
    current, = [p for p in pods if p['metadata']['labels'].get('app') == APP]
    spec = deployments[APP]['spec']
    image = spec['template']['spec']['containers'][0]['image']
    if (not re.fullmatch(re.escape(release.images.REPO) + r':data06-sha-[a-f0-9]{7}@sha256:[a-f0-9]{64}', image)
            or current['spec']['containers'][0]['image'] != image
            or not current['status']['containerStatuses'][0]['imageID'].endswith(image.split('@')[1])):
        raise ValueError('Unexpected live image')
    if (deployments[old]['spec'].get('replicas', 1) != 0 or any(p['metadata']['labels'].get('app') == old for p in pods)
            or spec['replicas'] != 1 or spec['strategy']['type'] != 'Recreate'
            or not release.pod_ready(current) or current['metadata'].get('deletionTimestamp')
            or not revision or proof['revision'] != revision or proof['uid'] != current['metadata']['uid']
            or not pod_cursor(proof['report'], current)['caught_up']):
        raise ValueError('Unverified live writer activation')
    retained_evidence(proof, image)


def snapshot(cd, probe):
    if job_guard.blocking(cd.get('jobs'), get=cd.get):
        raise ValueError('Protected pipeline job active')
    old = 'live-spark-decision'
    if (cd.get('deployment', old)['spec']['replicas'] != 0
            or release.non_evicted_pods(cd.get('pods', '-l', 'app=' + old)['items'])):
        raise ValueError('Legacy live writer active')
    spec = cd.get('deployment', APP)['spec']
    pod, = release.non_evicted_pods(cd.get('pods', '-l', 'app=' + APP)['items'])
    if (spec['replicas'] != 1 or spec['strategy']['type'] != 'Recreate' or spec.get('paused')
            or pod['metadata'].get('deletionTimestamp') or not release.pod_ready(pod)):
        raise ValueError('Expected a single healthy live writer')
    container, = pod['spec']['containers']
    if (container['name'] != APP or pod['spec'].get('initContainers')
            or any(v['mountPath'].startswith('/opt/data06') or '/opt/data06'.startswith(v['mountPath'] + '/')
                   for v in container.get('volumeMounts', []))):
        raise ValueError('Unexpected live workload or code mount')
    evidence = probe(cd, APP, APP, APP, script='live_probe.py', pod=pod['metadata']['name'])
    return pod_cursor(evidence, pod)


def verify(cd, probe, previous=None):
    current = snapshot(cd, probe)
    if not current['caught_up'] or (previous is not None and current != previous):
        raise ValueError('Journal changed or behind, manual recovery required')
    return current


def recovery(cd, probe, folder):
    previous = json.loads((folder / (APP + '.baseline')).read_bytes())
    verify(cd, probe, previous)


if __name__ == '__main__':
    # Offline only. No kubectl, broker client, publication, or manifest mutation.
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(description='Print one-time live writer arguments as a JSON array')
    parser.add_argument('window', type=Path)
    parser.add_argument('--verified-log', type=Path)
    parser.add_argument('--staged', type=Path, help='Rendered dormant Deployment for first start')
    options = parser.parse_args()
    window = json.loads(options.window.read_bytes(), object_pairs_hook=release.unique)
    transcript = options.verified_log.read_text(encoding='utf8') if options.verified_log else None
    if options.verified_log and not options.staged:
        parser.error('--verified-log requires --staged')
    if options.staged:
        import yaml
        staged, = yaml.safe_load_all(options.staged.read_bytes())
        print(json.dumps(first_start(window, transcript, staged)))
    else:
        print(json.dumps(handoff_args(frozen_window(window))))
