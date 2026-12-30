"""Read the current #430 training and optional dedicated bastion outputs."""
import ipaddress
import json
from pathlib import Path
import re
import sys


def validate_host(data, kind):
    role = re.fullmatch(r'arn:aws:iam::([0-9]{12}):role/mlo430-hybrid-' + kind + '-power', data['role_arn'])
    if not role or data['region'] != 'ap-northeast-2':
        raise ValueError(f'Expected the #430 {kind} role in Seoul')
    principal = rf'arn:aws:iam::{role[1]}:(role|user)/([A-Za-z0-9+=,.@_-]+/)*[A-Za-z0-9+=,.@_-]+'
    if not re.fullmatch(principal, data['principal_arn']) or data['principal_arn'] == data['role_arn']:
        raise ValueError('Expected a separate trusted IAM identity in the same account')
    if not re.fullmatch('i-[a-f0-9]{17}', data['instance_id']):
        raise ValueError('Unexpected EC2 instance id')
    if type(data['max_minutes']) is not int or data['max_minutes'] < 1:
        raise ValueError('Expected positive whole minutes')
    ipaddress.IPv4Address(data['private_ip' if kind == 'training' else 'public_ip'])


def checked(data):
    validate_host(data, 'training')
    if 'public_ip' in data:
        raise ValueError('Training must use the private address')
    if 'bastion' in data:
        jump = data['bastion']
        validate_host(jump, 'bastion')
        if jump['instance_id'] == data['instance_id'] or jump['principal_arn'] != data['principal_arn']:
            raise ValueError('Require distinct targets controlled by the same Airflow principal')
    return data


def public_fields(plan):
    return {k: plan[k] for k in ('instance_id', 'region', 'principal_arn', 'role_arn', 'max_minutes')}


def bastion_target(outputs, jump):
    host = outputs['bastion']
    control = outputs.get('power_control', {})
    if host.get('sensitive') or control.get('sensitive') or host['value']['public_ip'] != jump:
        raise ValueError('Expected public bastion output matching ProxyJump')
    plan = control.get('value')
    if plan is None:
        return {}
    if host['value']['id'] != plan['instance_id']:
        raise ValueError('Bastion power target does not match the fixed jump')
    return {'bastion': public_fields(plan) | {'public_ip': jump}}


def contract(outputs, address, bastion=None, jump=None):
    if any(outputs[key].get('sensitive') for key in ('power_control', 'instances')):
        raise ValueError('Use only the public Terraform outputs')
    node = outputs['instances']['value']['training']
    plan = outputs['power_control']['value']
    if not plan or node['role'] != 'training' or node['private_ip'] != address or node['id'] != plan['instance_id']:
        raise ValueError('Hybrid inventory and training power target must match')
    extra = bastion_target(bastion, jump) if bastion is not None else {}
    return checked(public_fields(plan) | {'private_ip': address} | extra)


def credentials(folder):
    # Never use the worker's default AWS environment: it points to on-premises RustFS.
    def read(name):
        value = (folder / name).read_text(encoding='utf8').strip()
        if not value:
            raise ValueError('Empty bootstrap credential')
        return value
    creds = dict(aws_access_key_id=read('AWS_ACCESS_KEY_ID'),
                 aws_secret_access_key=read('AWS_SECRET_ACCESS_KEY'))
    if (folder / 'AWS_SESSION_TOKEN').exists():
        creds['aws_session_token'] = read('AWS_SESSION_TOKEN')
    return creds


def caller_matches(expected, actual):
    if ':user/' in expected:
        return actual == expected
    account = expected.split(':')[4]
    prefix = f"arn:aws:sts::{account}:assumed-role/{expected.rsplit('/', 1)[1]}/"
    return actual.startswith(prefix) and bool(actual[len(prefix):]) and '/' not in actual[len(prefix):]


def connect(plan):
    import boto3
    from botocore.config import Config

    region = plan['region']
    options = Config(connect_timeout=4, read_timeout=10, retries={'total_max_attempts': 2},
                     ignore_configured_endpoint_urls=True)
    session = boto3.Session(region_name=region, **credentials(Path('/run/hybrid-aws')))
    sts = session.client('sts', config=options, endpoint_url=f'https://sts.{region}.amazonaws.com')
    if not caller_matches(plan['principal_arn'], sts.get_caller_identity()['Arn']):
        raise ValueError('Unexpected Airflow power principal')
    grant = sts.assume_role(RoleArn=plan['role_arn'], RoleSessionName='airflow-hybrid-training',
                            DurationSeconds=900)['Credentials']
    return session.client('ec2', config=options, endpoint_url=f'https://ec2.{region}.amazonaws.com',
                          aws_access_key_id=grant['AccessKeyId'], aws_secret_access_key=grant['SecretAccessKey'],
                          aws_session_token=grant['SessionToken'])


def matches_host(node, plan):
    if node['InstanceId'] != plan['instance_id']:
        return False
    if 'public_ip' in plan:
        return node['State']['Name'] != 'running' or node.get('PublicIpAddress') == plan['public_ip']
    return node['PrivateIpAddress'] == plan['private_ip']


def describe(client, plan):
    response = client.describe_instances(InstanceIds=[plan['instance_id']])
    node, = [i for r in response['Reservations'] for i in r['Instances']]
    if not matches_host(node, plan):
        raise ValueError('EC2 identity or address has changed')
    tags = {t['Key']: t['Value'] for t in node['Tags']}
    expected = ('bastion', 'bastion') if 'public_ip' in plan else ('hybrid', 'training')
    if tags.get('Project') != 'mlo430' or (tags.get('Mode'), tags.get('Role')) != expected:
        raise ValueError('Unexpected #430 EC2 tags')
    return node['State']['Name'], node['LaunchTime'].timestamp()


def healthy(client, plan):
    rows = client.describe_instance_status(InstanceIds=[plan['instance_id']])['InstanceStatuses']
    if len(rows) != 1 or rows[0]['InstanceId'] != plan['instance_id']:
        return False
    return all(rows[0][k]['Status'] == 'ok' for k in ('InstanceStatus', 'SystemStatus'))


if __name__ == '__main__':
    try:
        source = json.loads(Path(sys.argv[1]).read_text(encoding='utf8'))
        jump_output = json.loads(Path(sys.argv[3]).read_text(encoding='utf8')) if sys.argv[3] else None
        print(json.dumps(contract(source, sys.argv[2], jump_output, sys.argv[4])))
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        sys.exit('Check the #430 hybrid output JSON, IAM role, instance and matching inventory.')
