"""Read purchase model bundles and register immutable, verified MLflow versions."""
import json
import re
from hashlib import sha256

from .calibration import apply_calibration, validate_calibration
from .features import sequence_inputs
from .model import COUPON_MAX, COUPON_MIN, MODEL_FORMAT, LogisticModel
from ml.conversion_model.storage import read_json


def encode(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False).encode('utf-8')


def serving_identity(model_sha256, calibration, input_version):
    return {'model_sha256': model_sha256, 'input_version': input_version,
            'calibration_sha256': sha256(encode(calibration)).hexdigest() if calibration is not None else None}


class ServingBundle:
    def __init__(self, payload):
        spec = json.loads(payload)
        if spec['coupon'] != [COUPON_MIN, COUPON_MAX] or not spec['input_version']:
            raise ValueError('Unsupported input or coupon policy')
        self.input_version = spec['input_version']
        self.model = LogisticModel.from_bytes(spec['model_json'].encode('utf-8'))
        if self.model.model_format != MODEL_FORMAT:
            raise ValueError('Unsupported serving model format')
        self.calibration = spec.get('calibration')
        if self.calibration is not None:
            validate_calibration(self.calibration, self.model.artifact_sha256)
        self.version = sha256(payload).hexdigest()
        self.deploy_version = None

    def identity(self):
        return serving_identity(self.model.artifact_sha256, self.calibration, self.input_version)

    def predict(self, features):
        result = self.model.predict(features)
        if self.calibration is not None:
            probability = float(apply_calibration([result['purchase_probability']], self.calibration)[0])
            result.update(purchase_probability=probability, coupon_eligible=COUPON_MIN <= probability < COUPON_MAX)
        if self.deploy_version is not None:
            result['conversion_model_version'] = self.deploy_version
        return {**result, 'model_bundle_sha256': self.version}

    def predict_actions(self, actions, *, event_time, sequence, input_version, event_id=None):
        if input_version != self.input_version:
            raise ValueError('Action input version differs from the active model')
        return self.predict(sequence_inputs(actions, event_time=event_time, sequence=sequence, event_id=event_id))


def object_bytes(s3, bucket, key):
    response = s3.get_object(Bucket=bucket, Key=key)
    try:
        return response['Body'].read(), response['ETag']
    finally:
        response['Body'].close()


def fetch_bundle(s3, bucket, manifest):
    payload, _ = object_bytes(s3, bucket, manifest['bundle_key'])
    if sha256(payload).hexdigest() != manifest['bundle_sha256']:
        raise ValueError('S3 bundle checksum mismatch')
    bundle = ServingBundle(payload)
    if manifest['settings'] != {'input_version': bundle.input_version, 'coupon': [COUPON_MIN, COUPON_MAX]}:
        raise ValueError('Bundle settings differ from the current version manifest')
    if 'conversion_model_version' in manifest:
        deploy_version = manifest.get('conversion_model_version')
        if not isinstance(deploy_version, str) or not re.fullmatch(r'conversion-\d{4}\.\d{2}\.\d{2}-[1-9]\d*', deploy_version):
            raise ValueError('Expected conversion_model_version on the current pointer')
        bundle.deploy_version = deploy_version
    return bundle


def purchase_payload(model_path, metadata, calibration_path=None):
    payload = encode({'model_json': model_path.read_bytes().decode('utf-8'), 'metadata': metadata,
                      'input_version': metadata['input_version'], 'coupon': [COUPON_MIN, COUPON_MAX],
                      'calibration': read_json(calibration_path) if calibration_path else None})
    bundle = ServingBundle(payload)
    legacy = metadata.get('models', {}).get('logistic', {})
    files = metadata.get('files_sha256', {})
    expected = [mapping[key] for mapping, key in ((legacy, 'sha256'), (files, 'logistic.json'))
                if key in mapping]
    if not expected or any(checksum != bundle.model.artifact_sha256 for checksum in expected):
        raise ValueError('Bundle must match the logistic artifact in the training report')
    return payload, bundle


def ready_model_version(client, model_name, bundle_sha256, *, match_tags=None):
    versions = client.search_model_versions(f"name = '{model_name}'")
    while True:
        for version in versions:
            if (version.tags.get('bundle_sha256') == bundle_sha256 and version.status == 'READY'
                    and all(version.tags.get(key) == value for key, value in (match_tags or {}).items())):
                return version
        if not versions.token:
            return None
        versions = client.search_model_versions(f"name = '{model_name}'", page_token=versions.token)


def submit_model_version(s3, bucket, manifest, client, model_name, source, *, tags=None, run_id=None, match_tags=None):
    """Reserve one MLflow submission for this bundle under the shared S3 prefix."""
    bundle_sha256 = manifest['bundle_sha256']
    prefix = manifest['bundle_key'].rsplit('/', 1)[0]
    key = f'{prefix}/registration/{model_name}.json'
    reservation = encode({'mlflow_model': model_name, 'bundle_sha256': bundle_sha256, 'source': source})
    try:
        s3.put_object(Bucket=bucket, Key=key, Body=reservation, ContentType='application/json', IfNoneMatch='*')
    except s3.exceptions.ClientError as exc:
        if exc.response['ResponseMetadata']['HTTPStatusCode'] not in (409, 412):
            raise
        version = ready_model_version(client, model_name, bundle_sha256, match_tags=match_tags)
        if version is None:
            raise RuntimeError(f'MLflow registration is unresolved. Check the S3 reservation {key} and MLflow before resubmitting.') from exc
        return version
    # Keep the reservation if the call times out. It may have created the version.
    options = {'run_id': run_id} if run_id else {}
    version = client.create_model_version(model_name, source=source,
                                          tags={**(tags or {}), 'bundle_sha256': bundle_sha256}, **options)
    if version.status != 'READY':
        raise RuntimeError('MLflow registration is not ready')
    return version
