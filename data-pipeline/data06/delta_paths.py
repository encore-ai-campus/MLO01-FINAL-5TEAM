"""Resolve pipeline Delta tables without requiring a Spark process."""

import os

from session_feature_tables import GOLD_TABLE, LEGACY_TABLE


ACTION_TABLE_LAYERS = {
    'bronze_behavior': 'bronze',
    'bronze_behavior_live': 'bronze',
    'raw': 'bronze',
    'silver_behavior': 'silver',
    'silver_behavior_live': 'silver',
    'refined': 'silver',
    'rejected': 'silver',
    GOLD_TABLE: 'gold',
    LEGACY_TABLE: 'gold',
}


def action_table(root, name):
    layer_roots = {layer: os.getenv(f'DATA06_{layer.upper()}_DELTA_URI')
                   for layer in ('bronze', 'silver', 'gold')}
    if any(uri is not None for uri in layer_roots.values()):
        for layer, uri in layer_roots.items():
            if not uri or not uri.strip():
                raise ValueError(f'Missing DATA06_{layer.upper()}_DELTA_URI in tiered Delta configuration')
        if name not in ACTION_TABLE_LAYERS:
            raise ValueError(f'Unknown Delta action table: {name!r}')
        location = layer_roots[ACTION_TABLE_LAYERS[name]].strip()
    else:
        location = os.getenv('DATA06_ACTION_DELTA_URI')
    return f'{location.rstrip("/")}/{root.name}/{name}' if location else root / name
