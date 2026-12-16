"""Storage names and pinned versions; Python feature_history module stays stable."""

GOLD_TABLE = 'gold_session_feature'
LEGACY_TABLE = 'feature_history'


def ensure_gold_ready(exists):
    """A new writer must not skip old input offsets into a brand-new empty table."""
    if exists(LEGACY_TABLE) and not exists(GOLD_TABLE):
        raise ValueError('Legacy feature_history exists: stop writers and migrate to '
                         'gold_session_feature, or use a new run and checkpoint')


def pinned_versions(gold_version, other_versions=None):
    versions = dict(other_versions or {})
    if LEGACY_TABLE in versions or GOLD_TABLE in versions:
        raise ValueError('Pass the gold version explicitly; legacy/mixed keys are not allowed')
    versions[GOLD_TABLE] = gold_version
    if any(not isinstance(k, str) or not k.strip() or type(v) is not int or v < 0
           for k, v in versions.items()):
        raise ValueError('Pin nonnegative integer Delta versions; bool/float are not versions')
    return versions


def migrated_versions(versions):
    """For verified byte-preserving migrations only; never edit a published audit."""
    if LEGACY_TABLE not in versions or GOLD_TABLE in versions:
        raise ValueError('Expected exactly one legacy table key to translate')
    return pinned_versions(versions[LEGACY_TABLE],
                           {k: v for k, v in versions.items() if k != LEGACY_TABLE})
