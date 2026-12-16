"""Reject premature or mismatched completion snapshots before downstream publication."""
from datetime import datetime, timezone
import json
from pathlib import Path


def utc(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError('A timezone-aware timestamp is required')
    return value.astimezone(timezone.utc)


def require_versions(versions):
    if not isinstance(versions, dict) or not versions or any(
            not isinstance(k, str) or not k or type(v) is not int or v < 0 for k, v in versions.items()):
        raise ValueError('PINNED_DELTA_VERSIONS_REQUIRED')
    return versions


def completion_document(path):
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    if data.get('all_stages_drained') is not True:
        raise ValueError('PROCESSING_NOT_COMPLETE')
    if not isinstance(data.get('replay_run_id'), str) or not data['replay_run_id']:
        raise ValueError('COMPLETION_RUN_MISSING')
    require_versions(data.get('delta_versions'))
    utc(data['complete_before_utc'])
    source = data.get('source_end_offsets')
    if not isinstance(source, dict) or not source:
        raise ValueError('SOURCE_BOUNDARY_REQUIRED')
    normalized = {}
    for partition, value in source.items():
        if not str(partition).isdigit():
            raise ValueError('INVALID_SOURCE_PARTITION')
        low, high = value if isinstance(value, list) and len(value) == 2 else (0, value)
        if type(low) is not int or type(high) is not int or not 0 <= low <= high:
            raise ValueError('INVALID_SOURCE_BOUNDARY')
        normalized[str(partition)] = [low, high]
    return {**data, 'source_end_offsets': normalized}


def require_coverage(boundary, observed):
    """Check committed, pinned rows cover every original offset exactly once."""
    by_partition = {str(r['partition']): r for r in observed}
    if len(by_partition) != len(observed) or set(by_partition) - set(boundary):
        raise ValueError('UNEXPECTED_SOURCE_PARTITION')
    for partition, (low, high) in boundary.items():
        row = by_partition.get(partition, {'rows': 0, 'distinct_offsets': 0, 'minimum': None, 'maximum': None})
        size = high - low
        if (row['rows'] != size or row['distinct_offsets'] != size
                or size and (row['minimum'] != low or row['maximum'] != high - 1)):
            raise ValueError('DELTA_BEHIND_OR_DUPLICATED_SOURCE_BOUNDARY')


def publish_completion(path, document, raw_coverage, clean_coverage):
    require_coverage(document['source_end_offsets'], raw_coverage)
    require_coverage(document['source_end_offsets'], clean_coverage)
    result = {**document, 'coverage_checked': True,
        'raw_coverage': sorted(raw_coverage, key=lambda row: str(row['partition'])),
        'clean_coverage': sorted(clean_coverage, key=lambda row: str(row['partition']))}
    output = Path(path)
    if output.exists():
        if json.loads(output.read_text(encoding='utf-8')) != result:
            raise ValueError('IMMUTABLE_COMPLETION_ALREADY_PUBLISHED')
        return result
    temporary = output.with_suffix('.tmp')
    temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(output)
    return result
