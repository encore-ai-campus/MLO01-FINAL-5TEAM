"""Run inside the unmodified API image. Only synthetic object bytes cross the boundary."""
from io import BytesIO
import json
import sys

import numpy as np

from bundle_storage import BundleStorage
from conversion_model import ConversionBundleVersion, load_conversion_assets
from ml.conversion_model.models.logistic.features import sequence_inputs
from online_ranking import prepare_ranking_assets
from request_bundle import RequestBundles
from serving_runtime import _read_components


class Objects:
    """Stand in for the S3 transport, not for any model or checksum check."""

    def __init__(self, objects):
        self.objects = objects

    def get_object(self, *, Bucket, Key):
        return {'Body': BytesIO(self.objects[Key].encode())}


def recommendation(case):
    store = BundleStorage(Objects(case['objects']), 'ci')

    def load(version, manifest):
        parts = _read_components(store, version, manifest)
        return prepare_ranking_assets(parts, version=version)

    bundle = RequestBundles('rec/current.json', store.read_object, load)._read_candidate(None)
    assets = bundle.assets
    scores = assets.predictor().predict(np.asarray(case['probe'], dtype=np.float32), num_threads=1)
    if (assets.selection['mode'] != 'hybrid' or scores.shape != (2,) or not np.isfinite(scores).all()
            or scores[1] <= scores[0]):
        raise ValueError('Expected a reviewed hybrid ranker with distinct scores')
    np.testing.assert_allclose(scores, case['scores'], rtol=1e-7, atol=1e-9)
    print('Recommendation: model, selection, schema, input hash and scores OK',
          bundle.version.feature_schema_version)


def conversion(case):
    store = BundleStorage(Objects(case['objects']), 'ci')
    bundles = RequestBundles('conversion/current.json', store.read_object, load_conversion_assets,
                             parse_version=ConversionBundleVersion.from_current)
    bundle = bundles._read_candidate(None)
    model = bundle.assets
    probabilities = []
    for request, row, expected in zip(case['requests'], case['rows'], case['expected'], strict=True):
        if sequence_inputs(**request) != row:
            raise ValueError('API and training purchase features differ')
        actual = model.scorer.predict(row)
        if (actual['conversion_model_version'] != bundle.version.conversion_model_version
                or actual['model_bundle_sha256'] != bundle.version.bundle_sha256
                or actual['coupon_eligible'] != expected['coupon_eligible']):
            raise ValueError('Conversion model identity or coupon decision differs')
        probabilities.append(actual['purchase_probability'])
    values = np.asarray(probabilities)
    if (len(values) != 4 or not np.isfinite(values).all() or np.any((values < 0) | (values > 1))
            or np.allclose(values, case['raw']) or max(values[:2]) >= min(values[2:])):
        raise ValueError('Expected distinct calibrated purchase probabilities')
    np.testing.assert_allclose(values, [row['purchase_probability'] for row in case['expected']],
                               rtol=1e-7, atol=1e-9)
    print('Conversion: model, input features, calibration and coupon decisions OK', model.input_version)


if __name__ == '__main__':
    case = json.load(sys.stdin)
    recommendation(case['recommendation'])
    conversion(case['conversion'])
    if 'next' in case:
        recommendation(case['next']['recommendation'])
        conversion(case['next']['conversion'])
