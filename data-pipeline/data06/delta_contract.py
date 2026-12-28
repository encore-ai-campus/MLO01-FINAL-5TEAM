"""Wire and Delta field names from glossary section 9.6."""
from datetime import datetime, timezone


ACTION = {
    'schema_version': 'string', 'event_id': 'string', 'source': 'string',
    'replay_run_id': 'string', 'event_type': 'string', 'event_time_utc': 'timestamp',
    'replay_time_utc': 'timestamp', 'produced_at_utc': 'timestamp', 'sequence': 'bigint',
    'source_file': 'string', 'source_row': 'bigint', 'user_id': 'string',
    'raw_session_id': 'string', 'product_id': 'string', 'category_id': 'string',
    'category_code': 'string', 'brand': 'string', 'price': 'double',
}
JUDGE = {
    'behavior_partition': 'int', 'behavior_offset': 'bigint', 'session_id': 'string',
    'judge_result': 'string', 'judge_run_id': 'string', 'judge_batch_number': 'bigint',
    'judged_replay_time_utc': 'timestamp',
}
RESULT = {'accepted': 'passed', 'late': 'late', 'duplicate': 'duplicate', 'invalid': 'schema_error'}
FEEDBACK = {
    'schema_version': 'string', 'log_id': 'string', 'log_type': 'string', 'request_id': 'string',
    'source': 'string', 'replay_run_id': 'string', 'event_time_utc': 'timestamp',
    'replay_time_utc': 'timestamp', 'produced_at_utc': 'timestamp', 'user_id': 'string',
    'raw_session_id': 'string', 'impression_id': 'string', 'prediction_id': 'string',
    'product_id': 'string', 'position': 'int', 'rec_model_version': 'string', 'is_fallback': 'boolean', 'is_exploration': 'boolean',
    'feature_revision': 'string', 'feature_as_of_utc': 'timestamp', 'session_id': 'string',
    'feature_read_at': 'timestamp', 'interest_day_revisions': 'variant', 'interest7d_as_of_at': 'timestamp',
    'conversion_model_version': 'string', 'event_id': 'string', 'sequence': 'bigint',
    'event_type': 'string', 'input_event_id': 'string', 'input_time_utc': 'timestamp',
    'input_version': 'string', 'inputs': 'variant', 'status': 'string', 'reason': 'string',
    'purchase_probability': 'double', 'coupon_eligible': 'boolean', 'model_format': 'string',
    'model_artifact_sha256': 'string', 'model_bundle_sha256': 'string', 'coupon_rule_version': 'string',
    'label_version': 'string', 'coupon_shown': 'boolean', 'coupon_shown_at_utc': 'timestamp',
}


def batch_replay_time(events):
    def as_utc(value):
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return (parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)

    times = []
    for event, status in events:
        if status == 'invalid':
            continue
        for value in (event.get('replay_time_utc'), event.get('event_time_utc'), event.get('event_time')):
            if value:
                try:
                    times.append(as_utc(value))
                    break
                except ValueError:
                    continue
    return max(times).isoformat() if times else None


def _parsed(frame, types, aliases):
    from pyspark.sql import functions as F

    def field(name):
        values = [F.get_json_object('value', '$.' + key) for key in (name, *aliases.get(name, ()))]
        result = F.coalesce(*values) if len(values) > 1 else values[0]
        renamed = {'event_time_utc': 'occurred_at', 'replay_time_utc': 'replay_clock_at',
                   'produced_at_utc': 'produced_at', 'input_time_utc': 'input_occurred_at',
                   'feature_as_of_utc': 'feature_as_of_at', 'coupon_shown_at_utc': 'coupon_shown_at'}
        if name in renamed:
            version = F.get_json_object('value', '$.schema_version')
            renamed_wire = version.isin('2', '3') if types is FEEDBACK else version == '2'
            return F.when(renamed_wire,
                          F.get_json_object('value', '$.' + renamed[name])).otherwise(result)
        return result

    return {name: F.try_parse_json(field(name)) if kind == 'variant' else field(name).try_cast(kind)
            for name, kind in types.items()}


def behavior_rows(frame, run_id, *, clean=False):
    from pyspark.sql import functions as F

    columns = _parsed(frame, ACTION, {'event_time_utc': ('occurred_at', 'event_time'),
                                    'replay_time_utc': ('replay_clock_at',), 'produced_at_utc': ('produced_at',),
                                    'source_row': ('event_seq',),
                                    'sequence': ('source_row', 'event_seq'), 'raw_session_id': ('user_session',)})
    original = columns['source']
    legacy = ~original.isin('replay', 'web', 'loadtest')
    columns['source_file'] = F.coalesce(columns['source_file'], F.when(legacy, original))
    columns['source'] = F.when(legacy, 'replay').otherwise(original)
    columns['replay_run_id'] = F.when(legacy, F.coalesce(columns['replay_run_id'], F.lit(run_id))
                                      ).otherwise(columns['replay_run_id'])
    location = 'clean' if clean else 'behavior'
    if clean:
        judge = _parsed(frame, JUDGE, {'behavior_partition': ('origin_partition',),
                                     'behavior_offset': ('origin_offset',), 'judge_batch_number': ('decision_batch',)})
        columns.update(judge)
    return frame.select(*(col.alias(name) for name, col in columns.items()),
                        F.col('partition').alias(location + '_partition'),
                        F.col('offset').alias(location + '_offset'),
                        F.current_timestamp().alias('ingested_at_utc'))


def feedback_rows(frame):
    from pyspark.sql import functions as F

    columns = _parsed(frame, FEEDBACK, {'event_time_utc': ('occurred_at', 'event_time'),
                                        'replay_time_utc': ('replay_clock_at', 'replay_time'),
                                        'produced_at_utc': ('produced_at',),
                                        'input_time_utc': ('input_occurred_at',),
                                        'coupon_shown_at_utc': ('coupon_shown_at',),
                                        'feature_as_of_utc': ('feature_as_of_at', 'feature_as_of'),
                                        'purchase_probability': ('prediction_probability',)})
    # A legacy message cannot turn an ordinary recommendation into exploration.
    marker = F.try_parse_json(F.col('value'))
    flag = F.try_variant_get(marker, '$.is_exploration', 'variant')
    columns['is_exploration'] = F.when(
        (columns['schema_version'] == '3') & (F.schema_of_variant(flag) == 'BOOLEAN'),
        columns['is_exploration'])
    return frame.select(*(col.alias(name) for name, col in columns.items()),
                        F.col('partition').alias('feedback_partition'), F.col('offset').alias('feedback_offset'),
                        F.current_timestamp().alias('ingested_at_utc'))
