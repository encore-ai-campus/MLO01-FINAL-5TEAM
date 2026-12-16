"""Separate immutable training provenance from the current evaluation executable."""

from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
import json
import re


_READ_SCOPE = ContextVar('saved_recommendation_evaluation', default=None)


def object_sha(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                             ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def commit_value(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', value):
        raise ValueError('Expected a full Git commit')
    return value


def input_commit(context):
    """Normal input gates remain strict; historical reads require an exact pinned context."""
    from ml.retraining.steps import training_commit
    scope = _READ_SCOPE.get()
    if scope is None:
        return training_commit(context)
    # Never suppress or alter the runtime image check for the new executable.
    training_commit({'code_version': scope['evaluation_code_version']})
    if ('code_version' not in context
            or context['code_version'] not in (None, scope['training_code_version'])
            or object_sha(context) not in scope['context_hashes']):
        raise ValueError('Historical input context differs from the verified training provenance')
    return scope['training_code_version']


@contextmanager
def saved_input_scope(context, evaluation_code_version):
    """Use only after artifact, input-code and evaluation-code receipts are verified."""
    from ml.retraining.steps import training_commit
    if _READ_SCOPE.get() is not None or context.get('model') != 'rec_model':
        raise ValueError('Saved evaluation scopes cannot be nested or used for another model')
    if not isinstance(context.get('targets'), dict):
        raise ValueError('Saved evaluation requires the original frozen decision targets')
    training = commit_value(context.get('code_version'))
    evaluation = training_commit({'code_version': commit_value(evaluation_code_version)})
    allowed = set()

    def collect(value):
        if isinstance(value, dict):
            if (value.get('model') == 'rec_model' and 'code_version' in value
                    and value['code_version'] in (None, training)):
                # An original null meant "use the training image commit". Authorize
                # only that exact saved request and run_inputs' resolved form;
                # never resolve historical nulls to the new evaluation image.
                for original in (value, {**value, 'code_version': training}):
                    allowed.add(object_sha(original))
                    allowed.add(object_sha({**original, 'targets': context['targets']}))
            for child in value.values():
                collect(child)
        elif isinstance(value, (list, tuple)):
            for child in value:
                collect(child)

    collect(context)
    token = _READ_SCOPE.set({'training_code_version': training,
                            'evaluation_code_version': evaluation, 'context_hashes': allowed})
    try:
        yield {'training_code_version': training, 'evaluation_code_version': evaluation}
    finally:
        _READ_SCOPE.reset(token)
