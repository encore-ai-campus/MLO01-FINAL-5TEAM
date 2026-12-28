"""Check a read_committed Kafka snapshot against raw and clean Delta offsets."""


MODE = 'kafka_read_committed_v1'


def verify_sparse_coverage(completion, bounds):
    """Require the same disjoint offset ranges and one row per committed action."""
    source = completion['source_offset_ranges']
    if set(source) != set(bounds):
        raise ValueError('Kafka snapshot partitions differ from the boundary')
    sizes = {}
    for partition, (low, high) in bounds.items():
        previous = None
        count = 0
        for start, end in source[partition]:
            if (type(start) is not int or type(end) is not int or not low <= start < end <= high
                    or previous is not None and start <= previous):
                raise ValueError('Invalid or non-canonical committed Kafka offset ranges')
            count += end - start
            previous = end
        sizes[partition] = count
    for label in ('raw_coverage', 'clean_coverage'):
        rows = completion[label]
        if len(rows) != len(bounds) or len({str(row['partition']) for row in rows}) != len(bounds):
            raise ValueError('Invalid Delta coverage partition count')
        for row in rows:
            key = str(row['partition'])
            if (key not in bounds or row['offset_ranges'] != source[key]
                    or row['rows'] != sizes[key] or row['distinct_offsets'] != sizes[key]):
                raise ValueError('Committed Kafka and Delta offsets differ or have duplicate rows')
