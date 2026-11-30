"""Time provenance shared by the PostgreSQL importer and trial model registration."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path, PureWindowsPath


def read_generation_report(bundle):
    bundle = Path(bundle)
    path = bundle / 'export_report.json'
    if not path.is_file() and bundle.parent.name == 'bundles':
        path = bundle.parent.parent / f'export-relations-{bundle.name}.json'
        if not path.is_file():
            manifest = json.loads((bundle / 'manifest.json').read_bytes())
            boundary = manifest['retriever_snapshots'][0]['cutoff_ts']
            if type(boundary) is not int:
                raise ValueError('Invalid snapshot cutoff')
            path = bundle.parent.parent / f'build-{boundary}.json'
    return json.loads(path.read_bytes())


def utc_time(value):
    if not isinstance(value, str):
        raise ValueError('Expected an explicit UTC timestamp')
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() != timedelta(0):
        raise ValueError('Expected an explicit UTC timestamp')
    return parsed


def relation_times(manifest, report):
    """Bind the generation report to this exact export and recover both UTC instants."""
    snapshots = manifest['retriever_snapshots']
    support = report['support']
    version = manifest['retriever_version']
    if (len(snapshots) != 1 or snapshots[0]['version'] != version
            or report['manifest_sha256'] != manifest['data_version']):
        raise ValueError('Relation generation report does not match the export')
    boundary = snapshots[0]['cutoff_ts']
    if 'event_db_sha256' in manifest or 'relation_rows' in manifest:
        if (report['retriever_version'] != version or report['bundle_version'] != manifest['bundle_version']
                or report['event_db_sha256'] != manifest['event_db_sha256']
                or report['relation_csv_sha256'] != manifest['checksums']['item_neighbors.csv']
                or not (support['relations'] == report['relation_rows'] == manifest['relation_rows'])):
            raise ValueError('Relation generation report does not match the export')
    else:
        # Team dev encodes the snapshot, sample and data manifest in the bundle name.
        snapshot = manifest['checksums']['neighbors.json'][:20]
        bundle_id = f"{boundary}-{snapshot}-{manifest['data_version'][:12]}-{manifest['sample']}"
        if (PureWindowsPath(report['bundle']).name != bundle_id or manifest['bundle_version'] != 'replay-' + bundle_id
                or version != 'cf-' + snapshot or report['sample'] != manifest['sample']):
            raise ValueError('Team build report does not match the export')
    last = support['newest_event_ts']
    if (type(boundary) is not int or support['cutoff_ts'] != boundary
            or type(last) is not int or last >= boundary):
        raise ValueError('Invalid relation cutoff or last input action')
    cutoff = datetime.fromtimestamp(boundary, timezone.utc)
    if utc_time(report['cutoff']) != cutoff:
        raise ValueError('Relation cutoff differs from the generation report')
    return cutoff, datetime.fromtimestamp(last, timezone.utc)
