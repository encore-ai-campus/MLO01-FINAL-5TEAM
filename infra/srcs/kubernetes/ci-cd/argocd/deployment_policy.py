"""Service-level admission decisions. No cluster access, waits or mutations here."""
from dataclasses import dataclass
import os
import re

import release_lock


@dataclass(frozen=True)
class Rule:
    mode: str
    # Safety invariants must be true. Only known, temporary conditions may wait.
    required: tuple[str, ...] = ()
    wait_for: tuple[str, ...] = ()


WEB = Rule('rolling', ('rolling_safe', 'two_ready', 'config_env_clear'), ('surge_capacity',))
STREAM = Rule('conditional', ('writer_topology_ok', 'matching_run', 'checkpoint_valid', 'quality_ok'),
              ('replay_idle', 'batches_committed', 'caught_up'))
LIVE = Rule('conditional', ('journal_valid',), ('replay_idle', 'caught_up'))
OPERATOR = Rule('suspended-only', ('approved', 'suspended'), ('replay_idle',))
RULES = {
    'frontend': WEB,
    'backend': WEB,
    'cloudflared': Rule('manual', ('approved', 'tunnel_safe')),
    'cart-worker': Rule('drain', ('single_worker', 'redis_ok', 'drain_supported')),
    'conversion-request-worker': Rule('drain', ('single_worker', 'metrics_valid', 'drain_supported')),
    'live-decision': LIVE,
    'redis-consumer': STREAM,
    'spark': STREAM,
    'spark-nov-full': STREAM,
    'delta': STREAM,
    'feedback-bronze-1216': STREAM,
    'spark-decision': OPERATOR,
    'spark-delta': OPERATOR,
    'airflow': Rule('conditional', ('quality_ok', 'runtime_ok', 'output_ok', 'env_current'),
                    ('dags_idle', 'replay_idle')),
    'airflow-worker-release': Rule('next-run', (), ()),
    'airflow-task-release': Rule('next-run', ('quality_ok', 'runtime_ok', 'output_ok', 'env_current'),
                                 ('replay_idle', 'dags_idle')),
    'replay': Rule('next-run', ('quality_ok',), ('replay_idle',)),
    'day-close': Rule('next-run', ('quality_ok',), ('replay_idle', 'dags_idle')),
    'mlflow': Rule('conditional', (), ('tracking_idle',)),
}

# A manifest in gitops-main.yaml describes an intended app, not a completed handover.
# Expand only after verifying its live source, synchronization and recovery path.
CUTOVER_APPS = frozenset({'frontend', 'backend', 'cloudflared', 'feedback-bronze-1216'})
APP = {'airflow-worker-release': 'airflow'}


def backend_revision():
    # Optional first rollout pin, set by Jenkins only. Never accept a candidate override.
    pin = os.getenv('CD_BACKEND_ONLY_REVISION')
    if pin is not None and (os.getenv('CD_GITOPS_ENABLED') != 'true' or not re.fullmatch('[0-9a-f]{40}', pin)):
        raise ValueError('Backend-only release requires GitOps and a full reviewed dev SHA')
    return pin


# Provisioning an Application never authorizes it. Jenkins opts in by reviewed app name.
IMAGE_APPS = frozenset({
    'frontend', 'backend', 'cart-worker', 'conversion-request-worker', 'mlflow',
    'airflow', 'airflow-task-release', 'replay', 'day-close',
    'live-decision', 'redis-consumer', 'spark-nov-full', 'delta', 'feedback-bronze-1216',
})


def unit(app):
    if app in ('airflow', 'airflow-task-release'):
        return 'airflow'
    if app in ('spark-nov-full', 'delta'):
        return 'spark-nov-full'
    return app


def missing_sources(candidate):
    # This optional field only subtracts targets from a verified shared image receipt.
    names = candidate.get('gitops_missing_sources', [])
    if (not isinstance(names, list) or any(not isinstance(n, str) for n in names)
            or names != sorted(set(names)) or not set(names) <= IMAGE_APPS | {'cloudflared'}
            or (names and 'gitops_revision' not in candidate)):
        raise ValueError('Invalid GitOps missing source list')
    return set(names)


def configured_apps(raw):
    if raw is None:
        return CUTOVER_APPS & IMAGE_APPS
    if not isinstance(raw, str):
        raise ValueError('Invalid GitOps image scope')
    names = [name.strip() for name in raw.split(',')]
    apps = frozenset(names)
    if len(apps) != len(names) or not apps <= IMAGE_APPS:
        raise ValueError('Invalid GitOps image scope')
    return apps


def image_apps():
    apps = configured_apps(os.getenv('CD_GITOPS_IMAGE_APPS'))
    if not backend_revision():
        return apps
    if 'backend' not in apps:
        raise ValueError('Backend-only release is outside GitOps image scope')
    return frozenset({'backend'})


def gitops_targets(streams):
    """Names in CI receipts, including aliases owned by the same Argo Application."""
    apps = image_apps()
    return {name for name, rule in RULES.items()
            if APP.get(name, name) in apps and rule is not OPERATOR
            and name != 'spark' and (streams or rule not in (STREAM, LIVE))}


def require_cutover(plan, app, item):
    if 'gitops_revision' not in plan:
        return
    config = plan.get('kind') == 'config-release' and not item['images']
    apps = CUTOVER_APPS if config else image_apps()
    if app not in apps or any(APP.get(target, target) != app for target in item['images']):
        raise ValueError('GitOps handover incomplete or mismatched target: ' + app)


def lock_rule(scopes):
    return Rule('scoped-lock', wait_for=release_lock.activity_fields(scopes))


def decide(rule, facts):
    """Only explicit booleans are evidence. Never turn an absent reading into idle."""
    blocked, waiting = [], []
    for key in rule.required + rule.wait_for:
        value = facts.get(key)
        if type(value) is not bool:
            blocked.append('unknown:' + key)
        elif not value:
            if key in rule.required:
                blocked.append('unsafe:' + key)
            else:
                waiting.append('pending:' + key)
    return dict(mode=rule.mode, decision='BLOCK' if blocked else 'WAIT' if waiting else 'ALLOW',
                reasons=blocked + waiting)


def targets(plan):
    """Derive scope from the validated CD plan, never from fields supplied by CI."""
    selected, excluded = {}, {}
    for app, item in plan['applications'].items():
        action = item['action']
        if action in ('inactive-profile', 'hold-stream', 'needs-task-image', 'hold-cutover'):
            excluded[app] = action
            continue
        if app not in RULES or RULES[app] is OPERATOR or app == 'airflow-worker-release':
            raise ValueError('unexpected release target')
        require_cutover(plan, app, item)
        stream = RULES[app] in (STREAM, LIVE)
        if action != ('guarded' if stream else 'sync') or (stream and not item['images']):
            raise ValueError('invalid release action')
        selected[app] = RULES[app]
        # Argo syncs the whole airflow Application, even for an ML-only patch.
        if app == 'airflow' and 'airflow-worker-release' in item['images']:
            selected['airflow-worker-release'] = RULES['airflow-worker-release']
    for app in plan.get('suspended_operator', {}):
        if RULES.get(app) is not OPERATOR:
            raise ValueError('unknown suspended target')
        selected[app] = OPERATOR
    for app in plan.get('manual_manifests', []):
        if app not in selected:
            excluded[app] = 'manual-only'
    validate_image_scope(plan, selected)
    return selected, excluded


def validate_image_scope(plan, selected):
    pin = backend_revision()
    if 'gitops_revision' in plan and plan.get('suspended_operator'):
        raise ValueError('Operator is not a GitOps image target')
    if pin and ('gitops_revision' not in plan or plan['commit'] != pin or set(selected) != {'backend'}):
        raise ValueError('Only the reviewed backend release is allowed')


def evaluate(plan, observations):
    selected, excluded = targets(plan)
    services = {name: decide(rule, observations.get(name, {})) for name, rule in selected.items()}
    # Excluded targets never join the sync queue, nor can they veto an independent release.
    decisions = [item['decision'] for item in services.values()]
    for scope in release_lock.scopes_for(selected):
        name = 'lock/' + scope
        lock = decide(lock_rule((scope,)), observations.get(name, {}))
        services[name] = lock
        decisions.append(lock['decision'])
    for app, reason in excluded.items():
        services[app] = dict(mode='excluded', decision='BLOCK', reasons=[reason])
    result = 'BLOCK' if 'BLOCK' in decisions else 'WAIT' if 'WAIT' in decisions else 'ALLOW'
    return dict(decision=result if selected else 'SKIP', services=services)
