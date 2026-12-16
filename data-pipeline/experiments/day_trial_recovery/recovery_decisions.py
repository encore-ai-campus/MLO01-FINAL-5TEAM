"""Keep physical redeliveries as evidence; compare one original event per ID."""
def unique_source_decisions(rows):
    selected={}
    for row in rows:
        key=row['event_id']
        if key not in selected:selected[key]=row;continue
        previous=selected[key]
        if row['judge_result']=='duplicate':continue
        if previous['judge_result']=='duplicate':selected[key]=row;continue
        raise ValueError('More than one non-duplicate decision for source event '+key)
    return [selected[k] for k in sorted(selected)]
