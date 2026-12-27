"""Offline severity adapter; does not send notifications or change job gates."""
from collections import Counter
from hashlib import sha256
import json
import math
from pathlib import Path

from drift_monitor import validate_policy
from quality_summary import load_distribution_limits

DEFAULT_POLICY = Path(__file__).with_name('alert-policy.local.json')
PRIORITY = {'normal': 0, 'unmeasured': 1, 'warning': 2, 'critical': 3}


def load_policy(path=DEFAULT_POLICY):
    path=Path(path)
    policy=json.loads(path.read_text(encoding='utf8'))
    if policy.get('schema_version') != 1:
        raise ValueError('Unsupported alert policy')
    if policy.get('delivery') != {'mode':'disabled','warning_destination':None,'critical_destination':None}:
        raise ValueError('This local evaluator does not configure a notification sender')
    validate_policy(policy['drift'])
    names=policy['drift_features']
    if not names or any(not isinstance(n,str) or not n for n in names) or len(set(names))!=len(names):
        raise ValueError('Unique nonempty drift feature IDs are required')
    numeric_names=policy['drift_numeric_features']
    if not isinstance(numeric_names,list) or any(not isinstance(n,str) or n not in names for n in numeric_names) or len(set(numeric_names))!=len(numeric_names):
        raise ValueError('Numeric feature IDs must be unique and declared')
    required_path=path.parent/policy['required_checks_file']
    names=required_path.read_text(encoding='utf8').split()
    if not names or len(set(names))!=len(names):raise ValueError('Required check IDs must be unique')
    limits_path=path.parent/policy['quality_limits_file']
    policy['quality_limits']=load_distribution_limits(limits_path)
    policy['required_check_ids']=names
    policy['quality_limits_sha256']=sha256(limits_path.read_bytes()).hexdigest()
    return policy


def signal(identifier,level,reason,**details):
    return {'id':identifier,'level':level,'reason':reason,**details}


def result(signals,*,measured=True,gate=None):
    level=max((s['level'] for s in signals),key=PRIORITY.get,default='normal' if measured else 'unmeasured')
    return {'state':level,'signals':sorted(signals,key=lambda s:(s['id'],s['reason'])),
            'quality_gate_recommendation':gate}


def assess_quality(rows,policy):
    if rows is None:return result([],measured=False)
    if not isinstance(rows,(list,tuple)):
        return result([signal('quality_payload','critical','invalid_check_records')],gate='block')
    blocking=set(policy['required_check_ids'])
    expected=blocking|policy['quality_limits'].keys()
    optional={'soda_execution','distribution_execution'}
    signals=[];blocked=False
    counts=Counter(r['check_id'] for r in rows if isinstance(r,dict) and isinstance(r.get('check_id'),str))
    for name in sorted(expected):
        if counts[name]!=1:
            signals.append(signal(name,'critical','missing_check' if counts[name]==0 else 'duplicate_check_id'))
            blocked=True
    for row in rows:
        if not isinstance(row,dict) or not isinstance(row.get('check_id'),str):
            signals.append(signal('quality_payload','critical','invalid_check_record'));blocked=True;continue
        name=row['check_id'];outcome=row.get('result');severity=row.get('severity')
        if name not in expected|optional:
            signals.append(signal(name,'critical','unexpected_check_id'));blocked=True;continue
        if outcome not in {'pass','warning','violation','missing_check','execution_error'} or severity not in {'block','warning'}:
            signals.append(signal(name,'critical','invalid_check_result'));blocked=True;continue
        if outcome in {'violation','missing_check','execution_error'}:
            signals.append(signal(name,'critical',outcome));blocked=True;continue
        if name in blocking and (severity!='block' or outcome=='warning'):
            signals.append(signal(name,'critical','required_check_not_passed'));blocked=True;continue
        if name in policy['quality_limits']:
            rule=policy['quality_limits'][name];value=row.get('measurement')
            if value is not None and (type(value) not in (int,float) or not math.isfinite(value)
                    or value<0 or name.endswith('_rate') and value>1):
                signals.append(signal(name,'critical','invalid_measurement'));blocked=True;continue
            expected_outcome='pass' if value is not None and value<=rule['max'] else ('warning' if rule['severity']=='warning' else 'violation')
            if outcome!=expected_outcome or severity!=rule['severity']:
                signals.append(signal(name,'critical','limit_contract_mismatch'));blocked=True;continue
        if outcome=='warning':
            rule=policy['quality_limits'].get(name,{})
            signals.append(signal(name,'warning','quality_threshold_exceeded',measurement=row.get('measurement'),
                                  threshold=rule.get('max'),comparison='> or null'))
    return result(signals,gate='block' if blocked else 'allow')


def assess_drift(report,policy):
    if report is None:return result([],measured=False)
    if not isinstance(report,dict):return result([signal('drift_payload','critical','invalid_report')])
    signals=[]
    for name in ('reference_rows','current_rows'):
        if type(report.get(name)) is not int or report[name]<0:
            return result([signal('drift_payload','critical','invalid_row_count')])
    if min(report['reference_rows'],report['current_rows'])<policy['drift']['min_rows']:
        observed=result([],measured=False)
        observed['observation_status']='insufficient_data'
        observed['row_counts']={name:report[name] for name in ('reference_rows','current_rows')}
        return observed
    features=report.get('features')
    if not isinstance(features,dict):return result([signal('drift_payload','critical','missing_feature_results')])
    for name in sorted(set(policy['drift_features'])-features.keys()):
        signals.append(signal(name,'critical','missing_feature_result'))
    for name in sorted(features.keys()-set(policy['drift_features'])):
        signals.append(signal(name,'critical','unexpected_feature_result'))
    for name in policy['drift_features']:
        if name not in features:continue
        feature=features[name]
        if not isinstance(feature,dict) or not isinstance(feature.get('metrics'),dict):
            signals.append(signal(name,'critical','invalid_drift_measurement'));continue
        values={metric:feature['metrics'].get(metric) for metric in ('psi','js_bits')}
        values.update({metric:feature.get(metric) for metric in ('missing_rate_increase','unseen_rate')})
        for metric,value in values.items():
            if value is None and metric=='unseen_rate' and name in policy['drift_numeric_features']:continue
            if (type(value) not in (int,float) or not math.isfinite(value) or value<0
                    or metric!='psi' and value>1):
                signals.append(signal(name+':'+metric,'critical','invalid_drift_measurement'));continue
            threshold=policy['drift'][metric]
            level=('critical' if value>=threshold['critical'] else 'warning' if value>=threshold['warning'] else None)
            if level:signals.append(signal(name+':'+metric,level,'drift_threshold_exceeded',measurement=value,threshold=threshold[level]))
    return result(signals)


def assess(quality_rows,drift_report,policy):
    quality=assess_quality(quality_rows,policy);drift=assess_drift(drift_report,policy)
    state=max((quality['state'],drift['state']),key=PRIORITY.get)
    return {'state':state,'quality':quality,'drift':drift,
            'alert_requested':state in {'warning','critical'},'notification_sent':False,
            'delivery':policy['delivery'],'approval':policy['approval'],
            'quality_limits_sha256':policy['quality_limits_sha256'],
            'job_gate_changed':False,'automatic_retraining_requested':False}
