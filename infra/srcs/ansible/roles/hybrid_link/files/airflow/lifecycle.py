"""One Airflow run owns one training boot and optionally one dedicated bastion boot."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from time import sleep, time

from power import checked, connect, describe, healthy

CONTROL = Path('/run/hybrid-control')
JOB = Path('/run/hybrid-ssh')
KEY = 'hybrid_session'


def target():
    return checked(json.loads((CONTROL / 'power.json').read_text(encoding='utf8')))


def ssh(folder, host, message, *args):
    with TemporaryDirectory() as work:
        for name in ('config', 'id_ed25519', 'known_hosts'):
            dest = Path(work) / name
            shutil.copyfile(folder / name, dest)
            dest.chmod(0o600)
        response = subprocess.run(['ssh', '-T', '-F', 'config', host, *args], cwd=work, input=message,
                                  capture_output=True, text=True, timeout=45)
        if response.returncode or response.stdout.strip() != 'ok':
            raise RuntimeError(f'Check {host} authorization, service and host key')


def control(action, session):
    args = {k: session[k] for k in ('owner', 'instance_id')}
    ssh(CONTROL, 'hybrid-control', json.dumps(args | {'action': action}))


def ready():
    ssh(JOB, 'hybrid-execute', os.environ['ML_TRAINING_GIT_COMMIT'], 'ready')


def owner(run_id):
    return hashlib.sha256(run_id.encode()).hexdigest()


def boot(session, launch):
    # A timeout may occur after StartInstances was accepted but before recording the launch.
    if 'launch' in session:
        if session['launch'] != launch:
            raise RuntimeError('Another EC2 boot has replaced this session')
    elif not session['requested'] - 10 <= launch <= session['requested'] + 300:
        raise RuntimeError('EC2 boot outside the recorded start window')


def wait_ready(ti, client, plan, session, kind):
    record = session['boots'][kind]
    for attempt in range(60):
        state, launch = describe(client, plan)
        if state == 'stopped' and attempt < 3:
            sleep(5)
            continue
        if state not in ('pending', 'running'):
            raise RuntimeError(f'{kind} stopped during startup')
        if state == 'running':
            boot(record, launch)
            if 'launch' not in record:
                record['launch'] = launch
                ti.xcom_push(key=KEY, value=deepcopy(session))
            if time() >= launch + plan['max_minutes'] * 60:
                raise RuntimeError('EC2 uptime limit reached before training')
            if healthy(client, plan):
                return
        sleep(5)
    raise TimeoutError(f'{kind} EC2 status checks did not pass')


def open_link(session):
    try:
        control('open', session)
        ready()
        return True
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        return False


def targets(plan):
    hosts = {'bastion': plan['bastion']} if 'bastion' in plan else {}
    return hosts | {'training': plan}


def start(ti, client, plan, session, kind):
    instance = plan['instance_id']
    session['boots'][kind] = dict(instance_id=instance, requested=time())
    # Persist the intent before making an API request that might time out after success.
    ti.xcom_push(key=KEY, value=deepcopy(session))
    response = client.start_instances(InstanceIds=[instance])
    previous = response['StartingInstances'][0]['PreviousState']['Name']
    if previous != 'stopped':
        del session['boots'][kind]
        ti.xcom_push(key=KEY, value=deepcopy(session))
        raise RuntimeError(f'{kind} was started externally')
    wait_ready(ti, client, plan, session, kind)


def begin(ti, run_id):
    plan = target()
    hosts = targets(plan)
    clients = {kind: connect(host) for kind, host in hosts.items()}
    for kind, host in hosts.items():
        if describe(clients[kind], host)[0] != 'stopped':
            raise RuntimeError(f'{kind} must be stopped. Refusing to take over another session.')
    session = dict(instance_id=plan['instance_id'], owner=owner(run_id), boots={})
    ti.xcom_push(key=KEY, value=deepcopy(session))
    try:
        control('claim', session)
        for kind, host in hosts.items():
            start(ti, clients[kind], host, session, kind)
        for _ in range(15):
            if open_link(session):
                return
            sleep(5)
        raise TimeoutError('VM tunnel, data paths or pinned Docker image not ready')
    except Exception:
        # Also compensate here in case the failed start task loses its XCom.
        cleanup(plan, session)
        ti.xcom_push(key=KEY, value={})
        raise


def stop(plan, session):
    client = connect(plan)
    sent = False
    for attempt in range(36):
        state, launch = describe(client, plan)
        if state == 'stopped':
            if not sent and 'launch' not in session and attempt < 3:
                sleep(5)
                continue
            return
        if state == 'running' and not sent:
            boot(session, launch)
            client.stop_instances(InstanceIds=[plan['instance_id']])
            sent = True
        if state not in ('pending', 'running', 'stopping'):
            raise RuntimeError('Unexpected power state. Check the training host.')
        sleep(5)
    raise TimeoutError('EC2 did not reach stopped. Check the #430 watchdog.')


def release(hosts, session, kind):
    record = session['boots'].get(kind)
    if not record:
        return
    if kind not in hosts or hosts[kind]['instance_id'] != record['instance_id']:
        raise RuntimeError(f'{kind} target changed. Refusing cleanup.')
    stop(hosts[kind], record)


def cleanup(plan, session):
    hosts = targets(plan)
    try:
        control('close', session)
    finally:
        try:
            release(hosts, session, 'training')
        finally:
            release(hosts, session, 'bastion')


def finish(ti, run_id):
    session = ti.xcom_pull(task_ids='hybrid_start', key=KEY)
    if not session:
        return  # An upstream gate failed or the EC2 was already running.
    plan = target()
    if session['instance_id'] != plan['instance_id'] or session['owner'] != owner(run_id):
        raise RuntimeError('Power configuration or run has changed. Refusing cleanup.')
    cleanup(plan, session)
