"""Read the trial registration inputs and score both models without contacting team services."""
import argparse
from importlib import import_module
from importlib.metadata import version
import json
from pathlib import Path

from ml.official_sample import validate_official_training
from ml.conversion_model.models.logistic.bundle_registry import ServingBundle
from ml.rec_model.relation_provenance import read_generation_report, relation_times
from ml.trial_registry import (
    REGISTRY_NAMES, check_relation_cutoff, probe_score, read_ranker, recommendation_contract, tags_for, training_files,
)


def check_worker(inputs):
    inputs = Path(inputs)
    for name, directory in [('conversion_model', 'conversion'), ('rec_model', 'recommendation')]:
        folder = inputs / directory
        receipt = json.loads((folder / 'receipt.json').read_bytes())
        validate_official_training(name, folder, receipt)
    # Load the native PostgreSQL driver and the clients used by the real commands.
    # Reading package metadata alone would also pass for an unusable native library.
    for module, entrypoint in [('mlflow', 'MlflowClient'), ('psycopg', 'connect'), ('boto3', 'client')]:
        getattr(import_module(module), entrypoint)
    import_module('ml.rec_model.load_postgres_relations')
    export = json.loads((inputs / 'relations' / 'manifest.json').read_bytes())
    generation = read_generation_report(inputs / 'relations')
    boundary, last = relation_times(export, generation)
    relation = {'retriever_version': export['retriever_version'],
                'data_cutoff_at': boundary.isoformat(), 'train_cutoff_at': last.isoformat()}
    probes = {}
    for name, directory in [('conversion_model', 'conversion'), ('rec_model', 'recommendation')]:
        folder = inputs / directory
        receipt = json.loads((folder / 'receipt.json').read_bytes())
        tags = tags_for(name, receipt)
        if name == 'rec_model':
            check_relation_cutoff(relation, tags)
        files, _ = training_files(name, folder, receipt, relation)
        if name == 'conversion_model':
            model = ServingBundle(files['purchase.json'])
        else:
            model = read_ranker(files['ranker.txt'], recommendation_contract()[0])
        score = probe_score(name, model)
        probes[REGISTRY_NAMES[name]] = {'deploy_version': tags['deploy_version'],
                                       'model_sha256': receipt['model_sha256'], 'probe_score': score}
    return {'scope': 'offline_worker_preflight', 'models': probes, 'relation': relation,
            'packages': {pkg: version(pkg) for pkg in
                         ('mlflow-skinny', 'boto3', 'psycopg', 'lightgbm', 'numpy', 'scipy', 'narwhals')}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inputs', required=True, type=Path, help='Directory containing both trial models and relations')
    print(json.dumps(check_worker(parser.parse_args().inputs), indent=2))


if __name__ == '__main__':
    main()
