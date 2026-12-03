"""Recalculate the published estimate from raw sample bytes; no services needed."""
import json
from pathlib import Path

folder = Path(__file__).resolve().parent
data = json.loads((folder / 'memory-definitions.json').read_text(encoding='utf-8'))
factor = data['population'] / data['interest_users']
for name in ('one_definition', 'two_definitions'):
    row = data[name]
    used = row['used_memory_dataset_delta'] * factor / 1_000_000_000
    rss = row['used_memory_rss'] * factor / 1_000_000_000
    assert abs(used - row['projected_used_delta_decimal_gb']) < 1e-10
    print(f'{name}: used delta {used:.6f} GB; RSS {rss:.6f} GB; 6.2GB margin {6.2-used:+.6f} GB')
print('Planning estimate; missing runtime keys, replication and persistence buffers remain excluded.')
