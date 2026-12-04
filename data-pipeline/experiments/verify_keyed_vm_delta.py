"""Read the final committed local/NFS Delta add/remove log and compare event IDs.

Use only after the bounded writer has exited successfully; no checkpoint/VACUUM
is present in this small test. This is not a general Delta reader.
"""
import argparse
from collections import Counter
import json
from pathlib import Path

import pyarrow.parquet as pq


def active_rows(path):
    logs=sorted((path/'_delta_log').glob('*.json'))
    if not logs or next((path/'_delta_log').glob('*.checkpoint.parquet'),None):
        raise ValueError('Expected bounded JSON-only Delta log')
    active=set()
    for log in logs:
        for line in log.read_text(encoding='utf-8').splitlines():
            record=json.loads(line)
            if 'add' in record:active.add(record['add']['path'])
            if 'remove' in record:active.discard(record['remove']['path'])
    rows=[]
    for name in sorted(active):
        file=(path/name).resolve()
        if not file.is_relative_to(path.resolve()):raise ValueError('Invalid Delta file path')
        rows.extend(pq.ParquetFile(file).read().to_pylist())
    return int(logs[-1].stem),rows


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--run',required=True)
    p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    if not a.run.startswith('vm194-'):raise ValueError('Fresh isolated data07 run required')
    root=Path('/state/split')/a.run;tables={}
    for name in ('bronze_behavior','silver_behavior','gold_session_feature'):
        version,rows=active_rows(root/name)
        ids=Counter(r['event_id'] for r in rows)
        if len(rows)!=576 or len(ids)!=576 or max(ids.values())!=1:
            raise ValueError('Unexpected coverage or duplicate event IDs: '+name)
        positions={(r['behavior_partition'],r['behavior_offset']) for r in rows}
        if len(positions)!=576:raise ValueError('Duplicate behavior position: '+name)
        tables[name]={'version':version,'rows':len(rows),'unique_event_ids':len(ids),'unique_positions':len(positions)}
        if name=='bronze_behavior':original=ids
        elif ids!=original:raise ValueError('Delta table event sets differ')
    report={'complete':True,'run_id':a.run,'tables':tables,'delta_missing':0,'delta_duplicate':0,
      'old_behavior_raw_folder_exists':(root/'behavior_raw').exists(),
      'scope':'576-event bounded committed JSON Delta logs, after successful writer exit'}
    if report['old_behavior_raw_folder_exists']:raise ValueError('Old raw contract table remains')
    a.output.write_text(json.dumps(report,indent=2),encoding='utf-8');print(json.dumps(report))


if __name__=='__main__':main()
