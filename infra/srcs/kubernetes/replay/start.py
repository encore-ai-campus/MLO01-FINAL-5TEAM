"""Start one approved replay from its release ConfigMap. Never replace an existing Job."""
import json
from pathlib import Path
import re
import subprocess
import sys

import yaml


def prepare(data, run, expected):
    if not re.fullmatch('[a-z0-9][a-z0-9-]{0,62}', expected) or run['RUN_ID'] != expected:
        raise ValueError('Unexpected replay ID')
    job = yaml.safe_load(data['job.yaml'])
    original = yaml.safe_load(Path(__file__).with_name('job.yaml').read_bytes())
    image = data['image']
    if not re.fullmatch(r'seonghyeonjo2/final-project:data06-sha-[a-f0-9]{7}@sha256:[a-f0-9]{64}', image):
        raise ValueError('Invalid replay image')
    original['spec']['template']['spec']['containers'][0]['image'] = image
    if original != job:
        raise ValueError('Unexpected replay command, image or configuration')
    for entry in job['spec']['template']['spec']['containers'][0]['env']:
        ref = entry['valueFrom']['configMapKeyRef']
        if ref['name'] == 'redis-consumer-run':
            value = run[ref['key']]
            if not value:
                raise ValueError('Empty replay setting')
            del entry['valueFrom']
            entry['value'] = value
    job['metadata']['annotations'] = {'team5.io/run-id': expected}
    return job


def main(run_id):
    kube = ['kubectl', '-n', 'default', '--request-timeout=20s']
    def read(name):
        return json.loads(subprocess.check_output(kube + ['get', 'configmap', name, '-o', 'json']))['data']
    job = prepare(read('replay-template'), read('redis-consumer-run'), run_id)
    subprocess.run(kube + ['create', '-f', '-'], input=json.dumps(job).encode(), check=True)


if __name__ == '__main__':
    main(*sys.argv[1:])
