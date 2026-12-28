CLEAN_TAIL_PROBE="\nimport os,json,time\nfrom confluent_kafka import Consumer,TopicPartition\nends=json.loads(os.environ.get('_UNUSED_BOUNDARY_ENDS','{}')) if False else ENDS\nc=Consumer({'bootstrap.servers':os.environ['KAFKA_BOOTSTRAP_SERVERS'],\n 'group.id':'nov-full-boundary-readonly-hint','enable.auto.commit':False,'isolation.level':'read_committed'})\npositions={}\ntry:\n for key,end in ends.items():\n  if type(end) is not int or end<=0:continue\n  p=int(key);c.assign([TopicPartition('rec_behavior_clean',p,max(0,end-32))])\n  deadline=time.monotonic()+3;latest=None\n  while time.monotonic()<deadline:\n   m=c.poll(.15)\n   if not m or m.error():continue\n   if m.offset()>=end:break\n   value=json.loads(m.value())\n   if value.get('run_id')!='nov-full-20261212':continue\n   part=value.get('origin_partition');offset=value.get('origin_offset')\n   if part!=p or type(offset) is not int:continue\n   latest=offset+1\n  if latest is not None:positions[key]=latest\nfinally:c.close()\nprint(json.dumps(positions))\n"
COVERAGE_CM='day-batch-bounded-publish-e72934b0a006'
"""Run-scoped launcher: respect a successful retry of the same immutable boundary."""
import json,time,copy
from pathlib import Path

class WaitingForDelta(Exception):
    def __init__(self, evidence):
        self.evidence = evidence

def delta_covers_boundary(record, progress):
    """A cheap prerequisite only. The Job still verifies complete sparse coverage."""
    wanted = record.get('behavior_end_offsets')
    if not isinstance(wanted, dict) or not wanted or any(
            not isinstance(k, str) or not k.isdecimal() or type(v) is not int or v < 0
            for k, v in wanted.items()):
        return False
    if not isinstance(progress, dict):
        return False
    positions = progress.get(record.get('behavior_topic'))
    if not isinstance(positions, dict):
        return False
    return all(type(positions.get(k)) is int and positions[k] >= v for k, v in wanted.items())

def last_delta_progress(log):
    last = None
    for line in log.splitlines():
        if not line.startswith('DATA07_SPLIT '):
            continue
        try:
            item = json.loads(line.split(' ', 1)[1])
            if item.get('stage') != 'delta':
                continue
            offsets = item['end_offsets']
            last = json.loads(offsets) if isinstance(offsets, str) else offsets
        except (ValueError, KeyError, TypeError):
            continue
    return last

def select_existing(manifest,jobs):
    wanted=manifest['metadata']['annotations'];prefix='day-close.team5.io/'
    identity={k:v for k,v in wanted.items() if k!=prefix+'attempt'}
    matches=[]
    for job in jobs:
        annotations=job['metadata'].get('annotations',{})
        if any(annotations.get(k)!=v for k,v in identity.items()):continue
        done=job.get('status',{}).get('succeeded',0)==1
        active=job.get('status',{}).get('active',0)>0
        if done or active:matches.append((done,int(annotations.get(prefix+'attempt','0')),job))
    if not matches:return manifest
    candidate=max(matches,key=lambda item:item[:2])[2]
    result=copy.deepcopy(manifest)
    result['metadata']['name']=candidate['metadata']['name']
    result['metadata']['annotations']=candidate['metadata']['annotations']
    return result

def main():
    import importlib.util,sys
    original=Path('/home/control-plane/pipeline-releases/day286-load15-1211/boundary_runner.py')
    sys.path.insert(0,str(original.parent))
    spec=importlib.util.spec_from_file_location('pipeline_original_boundary_runner',original)
    runner=importlib.util.module_from_spec(spec);spec.loader.exec_module(runner)
    original_day_job=runner.day_job;original_reconcile=runner.reconcile
    cache={'at':0,'jobs':[],'delta_at':0,'delta':None,'run_id':None}
    def day_job(args,*values,**options):
        manifest=original_day_job(args,*values,**options)
        # Only new, run-scoped day Jobs use the exact one-pass verifier.
        podspec = manifest['spec']['template']['spec']
        next(v for v in podspec['volumes'] if v['name'] == 'batch-code')['configMap']['name'] = COVERAGE_CM
        qualify = next(c for c in podspec['initContainers'] if c['name'] == 'wait-for-processing')
        qualify['volumeMounts'].append({'name':'batch-code','mountPath':'/opt/data09/coverage_compare.py',
                                       'subPath':'coverage_compare.py','readOnly':True})
        # Bound only this verifier's temporary cache, away from the low-disk node.
        podspec['volumes'].append({'name':'coverage-tmp','emptyDir':{'sizeLimit':'6Gi'}})
        qualify['volumeMounts'].append({'name':'coverage-tmp','mountPath':'/tmp'})
        qualify.setdefault('resources',{}).setdefault('requests',{})['ephemeral-storage']='2Gi'
        qualify['resources'].setdefault('limits',{})['ephemeral-storage']='8Gi'
        affinity = podspec.setdefault('affinity',{}).setdefault('nodeAffinity',{})
        terms = affinity.setdefault('requiredDuringSchedulingIgnoredDuringExecution',{}).setdefault('nodeSelectorTerms',[{}])
        for term in terms:
            term.setdefault('matchExpressions',[]).append({'key':'kubernetes.io/hostname','operator':'In',
                                                         'values':['k8s-01','k8s-02','k8s-04']})
        if time.monotonic()-cache['at']>5:
            cache['jobs']=json.loads(runner.kube(args.namespace,'get','jobs','-o','json'))['items'];cache['at']=time.monotonic()
        selected = select_existing(manifest,cache['jobs'])
        if any(j['metadata']['name'] == selected['metadata']['name'] and (
                j.get('status', {}).get('active', 0) or j.get('status', {}).get('succeeded', 0))
                for j in cache['jobs']):
            return selected
        if getattr(args, 'automatic', False):
            annotations = manifest['metadata']['annotations']
            assert args.run_id == 'nov-full-20261212'
            qualify = next(c for c in manifest['spec']['template']['spec']['initContainers']
                           if c['name'] == 'wait-for-processing')
            record = json.loads(qualify['args'][2])
            assert record['replay_run_id'] == args.run_id
            assert record['boundary_id'] == annotations['day-close.team5.io/boundary-id']
            if time.monotonic()-cache['delta_at'] > 15:
                cache['run_id'] = runner.kube(args.namespace, 'exec', 'deployment/delta-loader',
                    '-c', 'driver', '--', 'python3', '-c',
                    "import os;print(os.environ.get('RUN_ID',''))").strip()
                cache['delta'] = last_delta_progress(runner.kube(args.namespace,
                    'logs', 'deployment/delta-loader', '-c', 'driver', '--tail=240'))
                cache['delta_at'] = time.monotonic()
            # Raw ingestion can outrun the decisions in Silver. Wait outside the
            # expensive exact verifier until the consumed clean tail also reaches
            # this original boundary. This is only a hint; never replaces proof.
            if cache.get('clean_probe_for') != cache['delta_at']:
                clean_ends = (cache['delta'] or {}).get(args.refined_topic, {})
                result = runner.kube(args.namespace, 'exec', 'deployment/redis-consumer',
                    '--', 'python3', '-B', '-c', 'ENDS='+repr(clean_ends)+'\n'+CLEAN_TAIL_PROBE)
                cache['clean_origin'] = json.loads(result)
                cache['clean_probe_for'] = cache['delta_at']
            clean_ready = delta_covers_boundary(record, {args.action_topic:cache.get('clean_origin', {})})
            if cache['run_id'] != args.run_id or not delta_covers_boundary(record, cache['delta']) or not clean_ready:
                raise WaitingForDelta({'event':'waiting_for_delta_before_day_job',
                    'run_id':args.run_id,'day':annotations['day-close.team5.io/utc-day'],
                    'job':manifest['metadata']['name'],'boundary_id':record['boundary_id'],
                    'delta_run_matches':cache['run_id'] == args.run_id,
                    'delta_end_offsets':cache['delta'],
                    'clean_tail_original_positions':cache.get('clean_origin',{}),
                    'required_behavior_end_offsets':record['behavior_end_offsets'],
                    'coverage_verification_skipped':False})
        return selected
    def reconcile(args):
        try:
            return original_reconcile(args)
        except WaitingForDelta as waiting:
            print(json.dumps(waiting.evidence), flush=True)
    runner.day_job=day_job;runner.reconcile=reconcile;runner.main()

if __name__=='__main__':main()
