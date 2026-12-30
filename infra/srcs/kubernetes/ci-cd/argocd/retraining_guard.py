"""Read the scheduler's Airflow 3.4 metadata in one snapshot. No task payloads or secrets."""
from contextlib import closing
import os
import sys
from pathlib import Path
import time


# A running DagRun spans the gaps between KubernetesExecutor pods. Also cover
# outstanding tasks and the replay task about to submit a new training request.
QUERY = """
SELECT is_stale, has_import_errors,
       EXISTS (
           SELECT 1 FROM dag_run
           WHERE dag_id IN ('common_model_retraining', 'performance_decline_retraining')
             AND (state IS NULL OR state NOT IN ('success', 'failed'))
       ),
       EXISTS (
           SELECT 1 FROM task_instance
           WHERE (dag_id IN ('common_model_retraining', 'performance_decline_retraining')
                  OR (dag_id = 'replay_automation' AND task_id IN
                      ('export_retraining', 'refresh_materials', 'trigger_training')))
             AND ((dag_id = 'performance_decline_retraining' AND state IS NULL)
                  OR state NOT IN ('success', 'failed', 'removed', 'skipped', 'upstream_failed'))
       )
FROM dag WHERE dag_id = 'common_model_retraining'
  AND NOT EXISTS (
      SELECT 1 FROM dag
      WHERE dag_id = 'performance_decline_retraining'
        AND (is_stale IS NOT FALSE OR has_import_errors IS NOT FALSE)
  )
"""


def status(connection):
    with closing(connection.cursor()) as cursor:
        cursor.execute(QUERY)
        row, = cursor.fetchall()
    stale, errors, unfinished_run, pending_task = row
    if stale or errors or any(value not in (False, True) for value in row):
        raise ValueError('training DAG is not ready')
    return 'BUSY' if unfinished_run or pending_task else 'IDLE'


def main():
    from sqlalchemy import create_engine

    engine = create_engine(os.environ['AIRFLOW__DATABASE__SQL_ALCHEMY_CONN'], hide_parameters=True)
    if engine.dialect.name != 'postgresql':
        raise ValueError('unexpected metadata backend')
    with closing(engine.raw_connection()) as connection:
        with connection.cursor() as cursor:
            cursor.execute('SET TRANSACTION READ ONLY')
            cursor.execute("SET LOCAL statement_timeout = '10s'")
        return status(connection)


GATE_PATH = '/opt/airflow/shared/.ml-image-release'
GATE = Path(GATE_PATH)
TEMPLATE = Path('/opt/airflow/executor/pod_template_file.yaml')
DAGS = Path('/opt/team-dags')


def begin(image):
    # Require both task-side checks before relying on the admission gate.
    for dag in ('common_model_retraining', 'replay_automation'):
        if GATE_PATH not in (DAGS / (dag + '.py')).read_text(encoding='utf8'):
            raise ValueError('deploy the guarded DAGs first')
    with GATE.open('x', encoding='ascii') as marker:
        marker.write(image)
    try:
        state = main()
    except Exception:
        GATE.unlink()
        raise
    if state != 'IDLE':
        GATE.unlink()
    return state


def finish(image, owner=None):
    import yaml

    # Argo sync completion can precede the ConfigMap projection into the scheduler.
    commit = image.split('@')[0].rsplit('-', 1)[-1]
    for attempt in range(61):
        if GATE.read_text(encoding='ascii') != (owner or image):
            raise ValueError('unexpected release owner')
        pod = yaml.safe_load(TEMPLATE.read_bytes())
        base, = [c for c in pod['spec']['containers'] if c['name'] == 'base']
        version, = [v['value'] for v in base['env'] if v['name'] == 'ML_TRAINING_GIT_COMMIT']
        if base['image'] == image and version == commit:
            GATE.unlink()
            return 'READY'
        if attempt < 60:
            time.sleep(3)
    raise TimeoutError('new task template not projected')


if __name__ == '__main__':
    try:
        if len(sys.argv) == 1:
            print(main())
        else:
            action, *images = sys.argv[1:]
            print({'begin': begin, 'finish': finish}[action](*images))
    except Exception:
        # Never write a database URL or driver error into a CI/CD log.
        sys.exit('ML release blocked: check Airflow metadata, DAGs, shared gate and worker template')
