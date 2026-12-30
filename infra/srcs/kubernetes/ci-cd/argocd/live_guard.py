"""Check the live writer separately from Redis consumer offsets and Spark HDFS checkpoints."""
import json
import os
import re

import release
import job_guard

APP = 'live-decision'
TOPICS = ('rec_behavior_live', 'rec_behavior_live_clean')


def cursor(report, ip):
    run = report['run']
    bounds = report['bounds']
    count = len(bounds)
    retention = report['contract'][4]
    if (not run or run != os.environ['CD_STREAM_RUN_ID'] or not ip or report['owner'] != ip
            or not re.fullmatch('live-judge-[a-zA-Z0-9_.-]+', report['journal'])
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
    if (deployments[old]['spec']['replicas'] != 0 or any(p['metadata']['labels'].get('app') == old for p in pods)
            or spec['replicas'] != 1 or spec['strategy']['type'] != 'Recreate'
            or not release.pod_ready(current) or current['metadata'].get('deletionTimestamp')
            or not revision or proof['revision'] != revision or proof['uid'] != current['metadata']['uid']
            or not cursor(proof['report'], current['status']['podIP'])['caught_up']):
        raise ValueError('Unverified live writer activation')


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
    return cursor(evidence, pod['status']['podIP'])


def verify(cd, probe, previous=None):
    current = snapshot(cd, probe)
    if not current['caught_up'] or (previous is not None and current != previous):
        raise ValueError('Journal changed or behind, manual recovery required')
    return current


def recovery(cd, probe, folder):
    previous = json.loads((folder / (APP + '.baseline')).read_bytes())
    verify(cd, probe, previous)
