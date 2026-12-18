"""Service-level admission decisions. No cluster access, waits or mutations here."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Rule:
    mode: str
    # Safety invariants must be true. Only known, temporary conditions may wait.
    required: tuple[str, ...] = ()
    wait_for: tuple[str, ...] = ()


WEB = Rule('rolling', ('rolling_safe', 'two_ready'), ('surge_capacity',))
STREAM = Rule('conditional', ('single_writer', 'matching_run', 'checkpoint_valid', 'quality_ok'),
              ('jobs_idle', 'replay_idle', 'batches_committed', 'caught_up'))
OPERATOR = Rule('suspended-only', ('approved', 'suspended'), ('jobs_idle', 'replay_idle'))
RULES = {
    'frontend': WEB,
    'backend': WEB,
    'cloudflared': Rule('manual', ('approved', 'tunnel_safe')),
    'cart-worker': Rule('conditional', ('single_worker', 'redis_ok'), ('jobs_idle', 'cart_idle')),
    'conversion-request-worker': Rule('conditional', ('single_worker', 'metrics_valid'),
                                      ('requests_idle', 'published_and_committed')),
    'redis-consumer': STREAM,
    'spark': STREAM,
    'spark-nov-full': STREAM,
    'delta': STREAM,
    'feedback-bronze-1216': STREAM,
    'spark-decision': OPERATOR,
    'spark-delta': OPERATOR,
    'airflow': Rule('conditional', ('quality_ok',),
                    ('jobs_idle', 'tasks_idle', 'training_idle', 'dags_idle', 'replay_idle')),
    'airflow-worker-release': Rule('next-run', (), ('training_idle', 'tasks_idle')),
    'airflow-task-release': Rule('next-run', ('quality_ok',),
                                 ('tasks_idle', 'jobs_idle', 'replay_idle', 'dags_idle')),
    'replay': Rule('next-run', ('quality_ok',), ('jobs_idle', 'replay_idle')),
    'day-close': Rule('next-run', ('quality_ok',), ('jobs_idle', 'tasks_idle', 'replay_idle', 'dags_idle')),
    'mlflow': Rule('conditional', (), ('training_idle', 'tracking_idle')),
}
# 10-5 will split the Kubernetes lock. Until then every actual sync shares these checks.
LOCK = Rule('shared-lock', (), ('jobs_idle', 'tasks_idle', 'training_idle'))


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
        if action in ('inactive-profile', 'hold-stream', 'needs-task-image'):
            excluded[app] = action
            continue
        if app not in RULES or RULES[app] is OPERATOR or app == 'airflow-worker-release':
            raise ValueError('unexpected release target')
        stream = RULES[app] is STREAM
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
    return selected, excluded


def evaluate(plan, observations):
    selected, excluded = targets(plan)
    services = {name: decide(rule, observations.get(name, {})) for name, rule in selected.items()}
    # Excluded targets never join the sync queue, nor can they veto an independent release.
    decisions = [item['decision'] for item in services.values()]
    if selected:
        lock = decide(LOCK, observations.get('shared-lock', {}))
        services['shared-lock'] = lock
        decisions.append(lock['decision'])
    for app, reason in excluded.items():
        services[app] = dict(mode='excluded', decision='BLOCK', reasons=[reason])
    result = 'BLOCK' if 'BLOCK' in decisions else 'WAIT' if 'WAIT' in decisions else 'ALLOW'
    return dict(decision=result if selected else 'SKIP', services=services)
