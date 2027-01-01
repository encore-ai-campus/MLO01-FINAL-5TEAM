"""Collect CD policy observations using the existing read-only rollout clients."""
from datetime import datetime, timezone
from decimal import Decimal
from functools import cache
from types import SimpleNamespace
import hashlib
import json
import os
import re
import sys

import yaml

import airflow_policy
import deployment_policy as policy
import discord_approval
import job_guard
import operator_cd
import release
import release_lock
import runtime_code
import stream_guard


class Deferred(RuntimeError):
    """The release has not started. Do not record it as successfully deployed."""


def quantity(text):
    match = re.fullmatch(r'([0-9]+(?:\.[0-9]+)?)(n|u|m|[KMGTPE]i|[kMGTPE])?', str(text))
    if not match:
        raise ValueError('unsupported Kubernetes quantity')
    value, suffix = match.groups()
    scales = {'n': -9, 'u': -6, 'm': -3, None: 0, 'k': 3, 'M': 6, 'G': 9, 'T': 12, 'P': 15, 'E': 18}
    scale = 10 ** Decimal(scales[suffix]) if suffix in scales else 1024 ** ('KMGTPE'.index(suffix[0]) + 1)
    return Decimal(value) * scale


def capacity(nodes, allocations, pod):
    """Conservative request budget for one surge pod. Not a scheduler simulation."""
    free = {}
    for node in nodes:
        spec, status = node['spec'], node['status']
        if (spec.get('unschedulable') or node['metadata'].get('deletionTimestamp')
                or any(t['effect'] in ('NoSchedule', 'NoExecute') for t in spec.get('taints', []))
                or not any(c['type'] == 'Ready' and c['status'] == 'True' for c in status['conditions'])):
            continue
        labels = node['metadata'].get('labels', {})
        if all(labels.get(k) == v for k, v in pod.get('nodeSelector', {}).items()):
            free[node['metadata']['name']] = [quantity(status['allocatable'][k]) for k in ('cpu', 'memory')]
    if not nodes or not allocations.strip():
        raise ValueError('missing pod requests')
    for line in allocations.splitlines():
        node, cpu, memory, init_cpu, init_memory, overhead_cpu, overhead_memory = line.split()
        if node not in free:
            continue
        for i, fields in enumerate(((cpu, init_cpu, overhead_cpu), (memory, init_memory, overhead_memory))):
            # Counting every init container can under-estimate free capacity but never grants extra.
            free[node][i] -= sum(quantity(v) for group in fields for v in group.split(',') if v != '<none>')
    if pod.get('affinity') or pod.get('nodeName') or pod.get('resources'):
        raise ValueError('unsupported scheduling constraints')
    need = []
    for key in ('cpu', 'memory'):
        containers = pod['containers'] + pod.get('initContainers', [])
        requests = [quantity(c.get('resources', {}).get('requests', {}).get(key, 0)) for c in containers]
        need.append(sum(requests) + quantity(pod.get('overhead', {}).get(key, 0)))
    if min(need) <= 0:
        raise ValueError('missing resource requests')
    return any(cpu >= need[0] and memory >= need[1] for cpu, memory in free.values())


def deployment_and_maps(cd, app, revision):
    raw = cd.remote('argocd', 'app', 'manifests', app, '--revision', revision)
    docs, maps = [], {}
    for doc in yaml.safe_load_all(raw):
        if not doc or doc['metadata'].get('namespace', 'default') != 'default':
            continue
        name = doc['metadata']['name']
        if name == app:
            docs.append(doc)
        if doc['kind'] == 'ConfigMap':
            if name in maps:
                raise ValueError('ambiguous rendered ConfigMap')
            maps[name] = set(doc.get('data', {}))
    spec, = [doc['spec'] for doc in docs if doc['kind'] == 'Deployment']
    if app in ('frontend', 'backend'):
        hpa, = [doc['spec'] for doc in docs if doc['kind'] == 'HorizontalPodAutoscaler']
        target = hpa['scaleTargetRef']
        if ('replicas' in spec or hpa['minReplicas'] < 2 or target['kind'] != 'Deployment'
                or target['name'] != app):
            raise ValueError('unsafe HPA or replica override')
    return spec, maps


def rendered(cd, app, revision):
    return deployment_and_maps(cd, app, revision)[0]


def managed_variables(container, maps):
    managed = {}
    for source in container.get('envFrom', []):
        if 'configMapRef' in source:
            cm = source['configMapRef']['name']
            for key in maps[cm]:
                managed[source.get('prefix', '') + key] = (cm, key, 'envFrom')
    for env in container.get('env', []):
        ref = env.get('valueFrom', {}).get('configMapKeyRef')
        if ref:
            managed[env['name']] = (ref['name'], ref['key'], 'configMapKeyRef')
    return managed


def literal_conflicts(origin, name, item, managed):
    conflicts = []
    for env in item.get('env', []):
        variable = env['name']
        # Kubernetes may omit value entirely for a literal empty string.
        if variable in managed and ('value' in env or not env.get('valueFrom')):
            cm, key, via = managed[variable]
            conflicts.append(dict(origin=origin, container=name, variable=variable,
                                  configmap=cm, key=key, via=via))
    return conflicts


def config_env_conflicts(desired, live, maps):
    """Compare names only. A matching literal would still mask the next ConfigMap change."""
    conflicts = []
    for group in ('containers', 'initContainers'):
        current = {c['name']: c for c in live.get(group, [])}
        if group == 'containers' and not current:
            raise ValueError('missing live containers')
        for container in desired.get(group, []):
            name = container['name']
            managed = managed_variables(container, maps)
            for origin, item in (('live', current.get(name, {})), ('rendered', container)):
                conflicts.extend(literal_conflicts(origin, name, item, managed))
    return conflicts


def rolling(spec):
    strategy = spec['strategy']
    update = strategy.get('rollingUpdate', {})
    return (strategy['type'] == 'RollingUpdate' and update.get('maxUnavailable') == 0
            and update.get('maxSurge') == 1 and not spec.get('paused'))


def resource_inventory(cd):
    nodes = json.loads(cd.remote('kubectl', 'get', 'nodes', '-o', 'json'))['items']
    # Only resource requests leave the control plane. No Pod specs or environment values.
    columns = ('NODE:.spec.nodeName,CPU:.spec.containers[*].resources.requests.cpu,'
               'RAM:.spec.containers[*].resources.requests.memory,ICPU:.spec.initContainers[*].resources.requests.cpu,'
               'IRAM:.spec.initContainers[*].resources.requests.memory,OC:.spec.overhead.cpu,OM:.spec.overhead.memory')
    allocations = cd.remote('kubectl', 'get', 'pods', '-A', '--field-selector=status.phase!=Succeeded,status.phase!=Failed',
                            '--no-headers', '-o', 'custom-columns=' + columns)
    return nodes, allocations


def web(cd, app, revision, inventory=None):
    live = cd.get('deployment', app)
    desired, maps = deployment_and_maps(cd, app, revision)
    conflicts = config_env_conflicts(desired['template']['spec'], live['spec']['template']['spec'], maps)
    if conflicts:
        cd.audit(app, 'config-env-conflict', revision=revision, conflicts=conflicts)
    nodes, allocations = inventory() if inventory else resource_inventory(cd)
    return dict(config_env_clear=not conflicts,
                rolling_safe=rolling(desired) and desired.get('minReadySeconds', 0) >= 10
                and desired['template']['spec'].get('terminationGracePeriodSeconds', 0) >= 60,
                two_ready=min(live['status']['readyReplicas'], live['status']['availableReplicas']) >= 2,
                surge_capacity=capacity(nodes, allocations, desired['template']['spec']))


def approved(plan):
    if os.getenv('CD_DISCORD_APPROVAL_ENABLED') != 'true':
        return False
    try:
        return discord_approval.verify(discord_approval.OUT) == plan
    except ValueError:
        return False


def tunnel_safe(cd, revision):
    desired = rendered(cd, 'cloudflared', revision)
    live = cd.get('deployment', 'cloudflared')
    if (rolling(desired) and desired.get('replicas', 1) >= 2
            and live['status'].get('availableReplicas', 0) >= 2):
        return True
    # One approved maintenance interval is bound to one commit, never a permanent bypass.
    window = json.loads(os.getenv('CD_TUNNEL_WINDOW', '{}'))
    now = datetime.now(timezone.utc)
    return (window.get('commit') == revision and
            datetime.fromisoformat(window['start']) <= now < datetime.fromisoformat(window['end']))


def probe(cd, name, deployment, container, *args, script='activity_probe.py', pod=None):
    target = 'pod/' + pod if pod else 'deployment/' + deployment
    raw = cd.kube('exec', '-i', target, '-c', container,
                  '--', 'python3', '-B', '-', name, *args, body=(cd.HERE / script).read_text(encoding='utf8'))
    facts = json.loads(raw.strip().splitlines()[-1], object_pairs_hook=release.unique)
    if not isinstance(facts, dict):
        raise ValueError('invalid service observation')
    if script == 'activity_probe.py':
        outputs = {
            'clock': {'replay_idle', 'quality_ok'},
            'cart-worker': {'redis_ok', 'drain_supported'},
            'conversion-request-worker': {'metrics_valid', 'requests_idle', 'published_and_committed', 'drain_supported'},
            'airflow': {'dags_idle'},
            'mlflow': {'tracking_idle'},
        }
        if facts.keys() != outputs.get(name, {'batches_committed', 'caught_up'}):
            raise ValueError('invalid observation fields')
    return facts


def worker(cd, name):
    live = cd.get('deployment', name)
    only_one = (live['spec']['replicas'] == 1 and live['status']['replicas'] == 1
                and live['spec']['strategy']['type'] == 'Recreate' and not live['spec'].get('paused')
                and not live['status'].get('terminatingReplicas'))
    return dict(single_worker=only_one, **probe(cd, name, name, cd.CHECK[name]))


def redis_pair(spec, current, expected_image):
    """Consume file evidence separately from the stable group and partition baseline."""
    pair = current.pop('code'), current.pop('policy_code')
    mode = runtime_code.redis_mode(spec)
    image = spec['containers'][0]['image']
    if mode == 'legacy' and pair[0] != runtime_code.legacy_digest():
        raise ValueError('Redis legacy runtime code differs')
    if expected_image:
        expected = tuple(runtime_code.digest((release.ROOT/'data-pipeline/data06'/key).read_bytes())
                         for key in ('redis_kafka.py', 'replay_policy.py'))
        if mode != 'image' or image != expected_image or pair != expected:
            raise ValueError('Redis image or runtime code differs from CI checkout')
    return image, pair


def redis_owner_ips_match(pods, owners):
    """Kafka may see a pod IP or its node IP after source NAT. Require a one-to-one match."""
    pod_ips, matched = set(), set()
    for pod in pods:
        status = pod['status']
        ip = status.get('podIP')
        if not ip or ip in pod_ips:
            return False
        pod_ips.add(ip)
        addresses = {ip}
        if status.get('hostIP'):
            addresses.add(status['hostIP'])
        matches = addresses.intersection(owners)
        if len(matches) != 1:
            return False
        matched.update(matches)
    return len(matched) == len(pods) == len(owners)


def stream_state(cd, name, deployment, container, *, expected_image=None):
    if name == 'delta' and os.getenv('CD_GITOPS_ENABLED') == 'true':
        pod = cd.get('deployment', deployment)['spec']['template']['spec']
        driver, = pod['containers']
        mounts = [m for m in driver.get('volumeMounts', [])
                  if m['mountPath'].rstrip('/') == '/opt/data06' or m['mountPath'].startswith('/opt/data06/')]
        if mounts:
            files = ('refined.py', 'delta_memory.py', 'feature_history.py')
            if (len(mounts) != len(files) or
                    {m['mountPath'] for m in mounts} != {'/opt/data06/' + f for f in files}
                    or not all(m.get('readOnly') is True for m in mounts)):
                raise ValueError('unexpected Delta runtime mounts')
            state = probe(cd, name, deployment, container, 'mounted', script='stream_probe.py')
            expected = {f: hashlib.sha256((release.ROOT/'data-pipeline/data06'/f).read_bytes()
                        .replace(b'\r\n', b'\n')).hexdigest() for f in files}
            if state.pop('code', None) != expected:
                raise ValueError('Delta runtime code differs from CI checkout')
            return state
    if stream_guard.writers(name) == 1:
        return probe(cd, name, deployment, container, script='stream_probe.py')
    pods = release.non_evicted_pods(cd.get('pods', '-l', 'app=redis-consumer')['items'])
    if len(pods) != 3:
        raise ValueError('unexpected Redis pod count')
    digests = set()
    for index, pod in enumerate(pods):
        meta, status = pod['metadata'], pod['status']
        if meta.get('deletionTimestamp') or not release.pod_ready(pod):
            raise ValueError('Redis pod not ready')
        current = probe(cd, name, deployment, container, 'member' if index else 'group',
                        script='stream_probe.py', pod=meta['name'])
        digests.add(redis_pair(pod['spec'], current, expected_image))
        if not index:
            state = current
        elif (state['run'], state['env']) != (current['run'], current['env']):
            raise ValueError('Redis member configuration drift')
    expected = [state['run'] + '-redis-group', state['identity'][1]]
    if (len(digests) != 1 or state['identity'] != expected
            or state['env']['REFINED_TOPIC'] != stream_guard.fingerprint(expected[1])):
        raise ValueError('Redis runtime or group identity mismatch')
    owners = state.pop('owners')
    assigned = [part for parts in owners.values() for part in parts]
    if (not redis_owner_ips_match(pods, owners) or not all(owners.values())
            or sorted(assigned) != sorted(state['positions'])):
        raise ValueError('Redis partition ownership incomplete or duplicated')
    # Assignment may move to new pods. Compare group identity and offsets across releases.
    state['group_verified'] = True
    return state


def verify_unlinked_image(cd, live, run, state):
    """An unmarked image replacement must preserve an independently verified running fleet."""
    import external_refs
    if (not state or state.get('group_verified') is not True or state.get('run') != run
            or not stream_guard.stable('redis-consumer', live)):
        raise ValueError('missing replay marker or verified Redis fleet')
    external_refs.require_consumer_refs(live)
    data = cd.get('configmap', 'redis-consumer-run')['data']
    if 'TEAM5_REPLAY_LINK' in data or data.get('RUN_ID') != run:
        raise ValueError('linked or changed Redis settings')
    positions = state.get('positions')
    if (not positions or any(type(n) is not int or n < 0 for n in positions.values())
            or state.get('identity') != [run + '-redis-group', data['REFINED_TOPIC']]
            or data['ACTION_TOPIC'] == data['REFINED_TOPIC']):
        raise ValueError('unexpected Redis progress or topics')
    for key in external_refs.CONSUMER_FIELDS:
        if not data.get(key) or state['env'].get(key) != stream_guard.fingerprint(data[key]):
            raise ValueError('Redis configuration differs from running pods')


def stream_run(cd, name, live, state=None):
    """Image-only evidence cannot authorize a replay Job or replace a conflicting marker."""
    run = stream_guard.expected_run(name, cd.get)
    if name != 'redis-consumer' or os.getenv('CD_GITOPS_ENABLED') != 'true':
        return run
    import external_refs
    if external_refs.linked_consumer(live, run):
        schedule = runtime_fields(cd, 'airflow-training', REPLAY_FIELDS)
        if schedule.get('REPLAY_RUN_ID') != run:
            raise ValueError('Airflow replay run differs')
    elif run != os.getenv('CD_STREAM_RUN_ID', ''):
        verify_unlinked_image(cd, live, run, state)
    return run


def streaming(cd, name):
    deployment, containers = release.WORKLOADS[name][0]
    live = cd.get('deployment', deployment)
    state = stream_state(cd, name, deployment, containers[0])
    expected = stream_run(cd, name, live, state)
    if state['run'] != expected or not expected:
        return dict(matching_run=False)
    if name == 'feedback-bronze-1216':
        pod = live['spec']['template']['spec']['containers'][0]
        args = pod.get('command', []) + pod.get('args', [])
        state['brokers'] = args[args.index('--kafka') + 1]
    return dict(writer_topology_ok=stream_guard.stable(name, live),
                matching_run=True,
                checkpoint_valid=bool(state['identity'] and state['positions']),
                **probe(cd, name, deployment, containers[0], json.dumps(state)))


def lock_activity(cd, scope):
    if scope in ('pipeline', 'redis'):
        jobs = job_guard.blocking(cd.get('jobs'), scope, get=cd.get)
        return {scope + '_idle': not jobs}
    if scope != 'airflow':
        return {}
    tasks = cd.get('pods', '-l', 'app=airflow-task')['items']
    if not isinstance(tasks, list):
        raise ValueError('invalid pod list')
    phases = {p['status']['phase'] for p in tasks}
    status = cd.kube('exec', '-i', 'deployment/airflow', '-c', 'scheduler', '--', 'python', '-B', '-',
                     body=(cd.HERE / 'retraining_guard.py').read_text(encoding='utf8')).strip()
    terminal = {'Succeeded', 'Failed'}
    known = terminal | {'Pending', 'Running'}
    return dict(tasks_idle=phases <= terminal if phases <= known else None,
                training_idle={'IDLE': True, 'BUSY': False}.get(status))


def activity_reader(cd):
    # One pass only. Share identical Job-related GETs, never the per-scope decision.
    jobs = SimpleNamespace(get=cache(lambda *args: cd.get(*args)))

    def collect(scope):
        if scope not in release_lock.ACTIVITY:
            return {}
        return lock_activity(jobs if scope in ('pipeline', 'redis') else cd, scope)

    return collect


def check_lock_activity(cd, scopes):
    waiting = False
    collect = activity_reader(cd)
    for scope in scopes:
        decision = policy.decide(policy.lock_rule((scope,)), collect(scope))
        if decision['decision'] != 'ALLOW':
            cd.audit('lock/' + scope, 'policy', phase='after-lock', **decision)
            if decision['decision'] == 'BLOCK':
                raise RuntimeError('unknown work state after lock acquisition')
            waiting = True
    if waiting:
        raise Deferred('protected activity after lock acquisition')


# Only these non-secret fields may cross the runtime probe boundary.
OUTPUT = 'ML_RETRAINING_OUTPUT_ROOT'
COMMIT = 'ML_TRAINING_GIT_COMMIT'
INPUTS = (('ML_RECOMMENDATION_INPUT_MANIFEST', 'ML_RECOMMENDATION_INPUT_SHA256'),
          ('ML_CONVERSION_RUN_SPEC', 'ML_CONVERSION_SPEC_SHA256'))
REPLAY_FIELDS = ('REPLAY_RUN_ID', 'REPLAY_FIRST_CUTOFF_UTC', 'REPLAY_INTERVAL_HOURS')
RUNTIME = (*REPLAY_FIELDS, 'ML_REQUIRE_CUTOFF_MANIFESTS', 'MLFLOW_EXPERIMENT_ID', *airflow_policy.MATERIAL_KEYS,
           *(field for pair in INPUTS for field in pair))


MULTI_NAMESPACE = 'AIRFLOW__KUBERNETES_EXECUTOR__MULTI_NAMESPACE_MODE'
TRIAL_KEYS = (MULTI_NAMESPACE, MULTI_NAMESPACE + '_NAMESPACE_LIST')
EXECUTOR_KEYS = ('AIRFLOW__CORE__EXECUTOR', 'AIRFLOW__KUBERNETES_EXECUTOR__POD_TEMPLATE_FILE')


def runtime_valid(data):
    """Match GitOps validation/airflow-ml/check_runtime.py without executing deployment-repo code."""
    if str(release.ROOT) not in sys.path:
        sys.path.insert(0, str(release.ROOT))
    from mlops.replay_clock import ReplaySchedule

    if (not isinstance(data, dict) or not all(isinstance(v, str) for v in data.values())
            or {OUTPUT, COMMIT, *EXECUTOR_KEYS}.intersection(data)
            or any(key.startswith(MULTI_NAMESPACE) for key in data)
            or data.get('ML_REQUIRE_CUTOFF_MANIFESTS') != '1'
            or not data.get('MLFLOW_EXPERIMENT_ID', '').strip()):
        return False
    for path, digest in INPUTS:
        if path in data or digest in data:
            if not data.get(path, '').strip() or not re.fullmatch('[0-9a-f]{64}', data.get(digest, '')):
                return False
    try:
        schedule = ReplaySchedule.from_env(data)
    except (ValueError, OverflowError):
        return False
    # Job names must start and end with an alphanumeric character. Publication reserves two aliases.
    run = schedule.run
    return (run not in ('base', 'current') and not run.startswith('-') and not run.endswith('-')
            and airflow_policy.materials_valid(data, schedule))


def runtime_fields(cd, name, keys):
    # Go template preserves the distinction between an absent key and an empty value.
    condition = ' '.join('(eq $k "' + key + '")' for key in keys)
    template = ('go-template={{range $k,$v := .data}}{{if or ' + condition
                + '}}{{printf "%q:%q," $k $v}}{{end}}{{end}}')
    fields = cd.kube('get', 'configmap', name, '-o', template)
    data = json.loads('{' + fields.removesuffix(',') + '}', object_pairs_hook=release.unique)
    if not data.keys() <= set(keys):
        raise ValueError('Unexpected runtime fields')
    return data


def airflow_runtime(cd):
    config = runtime_fields(cd, 'airflow-config', (OUTPUT, COMMIT, *RUNTIME, *TRIAL_KEYS))
    data = runtime_fields(cd, 'airflow-training', (*RUNTIME, OUTPUT, COMMIT, *EXECUTOR_KEYS, *TRIAL_KEYS))
    facts = dict(runtime_ok=runtime_valid(data) and not set(RUNTIME + TRIAL_KEYS).intersection(config),
                 output_ok=config.get(OUTPUT) == str(airflow_policy.TRAINING_ROOT),
                 env_current=False)
    if not facts['runtime_ok'] or not facts['output_ok']:
        return facts
    # envFrom is resolved at pod creation. Compare only the approved keys, never dump the environment.
    keys = (*RUNTIME, OUTPUT)
    expected = {**data, OUTPUT: config[OUTPUT]}
    digest = hashlib.sha256(json.dumps(expected, sort_keys=True).encode()).hexdigest()
    script = ("import hashlib,json,os,sys\n"
              "values = {k: os.environ[k] for k in sys.argv[1:] if k in os.environ}\n"
              "print(hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest())\n")
    facts['env_current'] = all(
        cd.kube('exec', '-i', 'deployment/airflow', '-c', container, '--', 'python', '-B', '-',
                *keys, body=script).strip() == digest for container in ('scheduler', 'dag-processor'))
    return facts


def stream_observation(cd, name):
    import live_guard
    if name == live_guard.APP:
        return live_guard.snapshot(cd, probe)
    return streaming(cd, name)


def observe(cd, plan, selected):
    # Only collect checks needed for this phase. Exceptions leave the required evidence missing.
    def read(name, fn, *args):
        try:
            return fn(*args)
        except Exception as exc:
            cd.audit(name, 'observation-unavailable', reason=getattr(exc, 'category', type(exc).__name__))
            return {}

    results = {}
    collect = activity_reader(cd)
    for scope in release_lock.scopes_for(selected):
        name = 'lock/' + scope
        results[name] = read(name, collect, scope)
    # Render the GitOps tree without replacing the approved dev commit in the plan.
    revision = (plan['proposal'] if plan.get('kind') == 'config-release'
                else plan.get('gitops_revision', plan.get('commit')))
    needs = {name: rule.required + rule.wait_for for name, rule in selected.items()}
    fields = {key for keys in needs.values() for key in keys}
    common = {}
    if fields & {'replay_idle', 'quality_ok'}:
        common.update(read('replay', probe, cd, 'clock', 'frontend', 'django'))
    if 'dags_idle' in fields:
        common.update(read('airflow', probe, cd, 'airflow', 'airflow', 'scheduler'))
    airflow_apps = {name for name, keys in needs.items() if 'runtime_ok' in keys}
    inventory = cache(lambda: resource_inventory(cd))
    shared = (inventory,) if list(selected.values()).count(policy.WEB) > 1 else ()
    runtime = read('airflow', airflow_runtime, cd) if airflow_apps else {}
    for name, rule in selected.items():
        facts = results[name] = {key: common[key] for key in needs[name] if key in common}
        if name in airflow_apps:
            facts.update(runtime)
        if rule is policy.WEB:
            facts.update(read(name, web, cd, name, revision, *shared))
        elif rule in (policy.LIVE, policy.STREAM):
            facts.update(read(name, stream_observation, cd, name))
        elif name in ('cart-worker', 'conversion-request-worker'):
            facts.update(read(name, worker, cd, name))
        elif name == 'mlflow':
            facts.update(read(name, probe, cd, name, name, cd.CHECK[name]))
        elif name == 'cloudflared':
            facts['approved'] = read(name, approved, plan)
            facts['tunnel_safe'] = read(name, tunnel_safe, cd, revision)
        elif rule is policy.OPERATOR:
            facts['approved'] = read(name, approved, plan)
            facts['suspended'] = bool(read(name, operator_cd.idle, cd, name))
    return results


def enforce(cd, plan, *, app=None):
    scope = plan
    if app in plan.get('suspended_operator', {}):
        scope = {'applications': {}, 'suspended_operator': {app: plan['suspended_operator'][app]}}
    elif app is not None:
        scope = {'applications': {app: plan['applications'][app]}}
    selected, _ = policy.targets(scope)
    observations = observe(cd, plan, selected) if selected else {}
    report = policy.evaluate(scope, observations)
    for name, item in report['services'].items():
        cd.audit(name, 'policy', phase='before-lock' if app is None else 'before-sync', **item)
    cd.audit('batch', 'policy-result', decision=report['decision'], target=app)
    for name, item in report['services'].items():
        print(name, item['decision'], *item['reasons'], flush=True)
    if report['decision'] == 'BLOCK':
        raise RuntimeError('deployment policy blocked')
    if report['decision'] == 'WAIT':
        raise Deferred('deployment deferred until work is idle')
    if app is not None and report['decision'] != 'ALLOW':
        raise RuntimeError('ineligible sync target')
    return report['decision']
