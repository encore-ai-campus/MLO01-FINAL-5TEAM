"""Fixed Airflow DAG release unit shared by CI and the approved GitOps writer."""
import hashlib

NAMES = ('common_model_retraining.py', 'replay_automation.py', 'rustfs_d_backup_daily.py')


def daily_template(source):
    if source.count('name: airflow-dag\n') != 1:
        raise ValueError('Unexpected daily DAG source')
    return source.replace('name: airflow-dag\n', 'name: airflow-managed-dags\n')


def bundle(directory):
    directory = directory.absolute()
    data = {}
    for name in NAMES:
        path = directory / name
        if path.resolve() != path or not path.is_file():
            raise ValueError('Missing or redirected Airflow DAG: ' + name)
        body = path.read_text(encoding='utf8').encode()
        if not body.strip():
            raise ValueError('Empty Airflow DAG: ' + name)
        compile(body, name, 'exec')
        data[name] = body
    return data


def hashes(directory):
    return {name: hashlib.sha256(data).hexdigest() for name, data in bundle(directory).items()}


def promote(source, destination, approved):
    data = bundle(source)
    if {n: hashlib.sha256(b).hexdigest() for n, b in data.items()} != approved:
        raise ValueError('Airflow DAGs differ from approval')
    before = bundle(destination)
    for name in NAMES:
        if before[name] != data[name]:
            (destination / name).write_bytes(data[name])
