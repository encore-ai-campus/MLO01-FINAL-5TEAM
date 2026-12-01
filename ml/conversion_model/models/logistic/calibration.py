"""Fit and apply a monotonic calibration of purchase probabilities."""

import numpy as np


CALIBRATION_FORMAT = 'logit-sigmoid-v1'


def log_odds(probabilities):
    values = np.clip(probabilities, 1e-15, 1 - 1e-15)
    return np.log(values) - np.log1p(-values)


def validate_calibration(settings, model_hash):
    if settings['format'] != CALIBRATION_FORMAT or settings['model_sha256'] != model_hash:
        raise ValueError('The calibration file does not match the selected model')
    if not np.isfinite([settings['slope'], settings['intercept']]).all() or settings['slope'] <= 0:
        raise ValueError('Calibration must preserve increasing purchase scores')


def apply_calibration(probabilities, settings):
    logits = settings['slope'] * log_odds(probabilities) + settings['intercept']
    return np.exp(-np.logaddexp(0, -logits)).tolist()


def fit_calibration(probabilities, labels, model_hash):
    if set(labels) != {0, 1}:
        raise ValueError('Calibration needs confirmed purchase and nonpurchase labels')
    from sklearn.linear_model import LogisticRegression

    fitter = LogisticRegression(penalty=None, solver='lbfgs', max_iter=1000)
    fitter.fit(log_odds(probabilities).reshape(-1, 1), labels)
    settings = {'format': CALIBRATION_FORMAT, 'model_sha256': model_hash,
                'slope': float(fitter.coef_[0, 0]), 'intercept': float(fitter.intercept_[0])}
    validate_calibration(settings, model_hash)
    return settings
