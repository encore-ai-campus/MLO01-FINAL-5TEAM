"""Offline checks for the Airflow power path. No clients or network are needed."""
import importlib.util
import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch


def config():
    account = '1' * 12
    return dict(instance_id='i-' + '1' * 17, region='ap-northeast-2',
                principal_arn=f'arn:aws:iam::{account}:role/airflow',
                role_arn=f'arn:aws:iam::{account}:role/mlo430-hybrid-training-power',
                max_minutes=80, private_ip='192.0.2.7')


def outputs():
    source = config()
    host = dict(id=source['instance_id'], private_ip=source.pop('private_ip'), role='training')
    return dict(power_control=dict(value=source), instances=dict(value=dict(training=host)))


def bastion():
    node = dict(id='i-' + 'b' * 17, public_ip='192.0.2.50')
    plan = outputs()['power_control']['value']
    plan.update(instance_id=node['id'], role_arn=plan['role_arn'].replace('training', 'bastion'))
    return dict(power_control=dict(value=plan), bastion=dict(value=node))


class Contract(unittest.TestCase):
    def test_shared_bastion_has_no_control_authority(self):
        import power
        data = bastion()
        del data['power_control']
        for obj in (data, data | dict(power_control=dict(value=None))):
            self.assertEqual(power.contract(outputs(), config()['private_ip'], obj, '192.0.2.50'), config())

    def test_dedicated_bastion_must_match_jump_and_role(self):
        import power
        source = bastion()
        plan = power.contract(outputs(), config()['private_ip'], source, '192.0.2.50')
        self.assertEqual(plan['bastion']['public_ip'], '192.0.2.50')
        with self.assertRaises(ValueError):
            power.contract(outputs(), config()['private_ip'], source, '192.0.2.49')
        source['power_control']['value']['role_arn'] = config()['role_arn']
        with self.assertRaises(ValueError):
            power.contract(outputs(), config()['private_ip'], source, '192.0.2.50')

    def test_dedicated_bastion_requires_correct_tags_and_eip(self):
        import power
        from datetime import datetime, timezone
        plan = power.contract(outputs(), config()['private_ip'], bastion(), '192.0.2.50')['bastion']
        node = dict(InstanceId=plan['instance_id'], PublicIpAddress=plan['public_ip'], State=dict(Name='running'),
                    LaunchTime=datetime.now(timezone.utc), Tags=[dict(Key=k, Value=v)
                    for k, v in [('Project','mlo430'), ('Mode','bastion'), ('Role','bastion')]])
        client = Mock()
        client.describe_instances.return_value = dict(Reservations=[dict(Instances=[node])])
        self.assertEqual(power.describe(client, plan)[0], 'running')
        node['PublicIpAddress'] = '192.0.2.9'
        with self.assertRaises(ValueError):
            power.describe(client, plan)

    def test_only_training_instance_from_matching_inventory(self):
        import power
        self.assertEqual(power.contract(outputs(), config()['private_ip']), config())
        with self.assertRaises(ValueError):
            power.contract(outputs(), '192.0.2.6')

    def test_reject_bastion_and_unbound_inputs(self):
        import power
        for item in ['instance_id', 'principal_arn', 'role_arn', 'max_minutes', 'region']:
            data = outputs()
            data['power_control']['value'][item] = 'bastion'
            with self.subTest(item=item), self.assertRaises(ValueError):
                power.contract(data, config()['private_ip'])

    def test_explicit_credentials_only(self):
        import power
        with TemporaryDirectory() as folder:
            with self.assertRaises(FileNotFoundError):
                power.credentials(Path(folder))
            self.assertEqual(len(list(Path(folder).iterdir())), 0)
            for name in ('AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY', 'AWS_SESSION_TOKEN'):
                (Path(folder) / name).write_text('test-only-' + name)
            self.assertEqual(power.credentials(Path(folder))['aws_session_token'], 'test-only-AWS_SESSION_TOKEN')

    def test_verify_iam_user_and_assumed_role(self):
        import power
        arn = config()['principal_arn']
        session = arn.replace(':iam:', ':sts:').replace(':role/', ':assumed-role/') + '/run'
        self.assertTrue(power.caller_matches(arn, session))
        self.assertFalse(power.caller_matches(arn, session.replace('/airflow/', '/other/')))
        user = arn.replace(':role/', ':user/')
        self.assertTrue(power.caller_matches(user, user))
        self.assertFalse(power.caller_matches(user, arn))

    @unittest.skipUnless(importlib.util.find_spec('boto3'), 'Run with the approved Airflow worker')
    def test_worker_assumes_both_roles_without_default_endpoint_or_credentials(self):
        import power
        from botocore.client import BaseClient
        plan = power.contract(outputs(), config()['private_ip'], bastion(), '192.0.2.50')
        session = plan['principal_arn'].replace(':iam:', ':sts:').replace(':role/', ':assumed-role/') + '/run'
        grant = dict(AccessKeyId='test-only', SecretAccessKey='test-only', SessionToken='test-only')
        with patch.dict(os.environ, {'AWS_ENDPOINT_URL': 'http://storage.invalid'}), \
             patch.object(power, 'credentials', return_value={'aws_access_key_id':'test-only-source',
                          'aws_secret_access_key':'test-only-source', 'aws_session_token':'test-only-source'}), \
             patch.object(BaseClient, '_make_api_call', autospec=True) as api:
            for host in (plan['bastion'], plan):
                api.side_effect = [dict(Arn=session), dict(Credentials=grant)]
                client = power.connect(host)
                sts, action, request = api.call_args.args
                self.assertEqual(sts.meta.endpoint_url, 'https://sts.ap-northeast-2.amazonaws.com')
                self.assertEqual(action, 'AssumeRole')
                self.assertEqual(request['RoleArn'], host['role_arn'])
                self.assertEqual(client.meta.endpoint_url, 'https://ec2.ap-northeast-2.amazonaws.com')
                self.assertEqual(client._request_signer._credentials.access_key, grant['AccessKeyId'])
            api.side_effect = [dict(Arn=session.replace('/airflow/', '/different/'))]
            with self.assertRaises(ValueError):
                power.connect(plan)

    def test_must_not_control_another_instance(self):
        import power
        client = Mock()
        client.describe_instances.return_value = dict(Reservations=[dict(Instances=[dict(InstanceId='other')])])
        with self.assertRaises(ValueError):
            power.describe(client, config())


@unittest.skipUnless(os.name == 'posix', 'Training EC2 uses Linux')
class Readiness(unittest.TestCase):
    def setUp(self):
        import execute
        self.probe = execute.check_ready
        self.release = dict(image='test-only-image', gitCommit='c' * 40)
        self.run = self.enterContext(patch.object(execute.subprocess, 'run'))
        self.http = self.enterContext(patch.object(execute, 'HTTPConnection'))
        self.enterContext(patch.object(execute.sys, 'stdin', io.StringIO(self.release['gitCommit'])))
        self.output = self.enterContext(patch.object(execute.sys, 'stdout', io.StringIO()))

    def test_checks_image_and_all_three_data_paths(self):
        self.http.return_value.getresponse.return_value.status = 200
        self.probe(self.release)
        self.assertEqual(self.output.getvalue(), 'ok\n')
        first, last = self.run.call_args_list
        self.assertEqual(first.args[0], ['docker', 'image', 'inspect', self.release['image']])
        self.assertEqual(last.args[0][:5], ['pg_isready', '-h', '127.0.0.1', '-p', '5500'])
        self.assertEqual([call.args for call in self.http.call_args_list],
                         [('127.0.0.1', 9000), ('127.0.0.1', 5000)])

    def test_unhealthy_path_never_announces_ready(self):
        self.http.return_value.getresponse.return_value.status = 503
        with self.assertRaises(RuntimeError):
            self.probe(self.release)
        self.assertFalse(self.output.getvalue())

    def test_wrong_worker_release_never_runs_docker(self):
        with self.assertRaises(ValueError):
            self.probe(self.release | dict(gitCommit='d' * 40))
        self.run.assert_not_called()


class PowerCycle(unittest.TestCase):
    def setUp(self):
        import lifecycle
        self.cycle = lifecycle
        self.client = Mock()
        self.started = dict(StartingInstances=[dict(PreviousState=dict(Name='stopped'))])
        self.client.start_instances.return_value = self.started
        self.record = {}
        self.ti = Mock()
        self.ti.xcom_push.side_effect = lambda key, value: self.record.update({key: value})
        self.ti.xcom_pull.side_effect = lambda task_ids, key: self.record.get(key)
        self.target = config()
        self.calls = []
        self.control = self.mock('control')
        self.control.side_effect = lambda action, *_: self.calls.append(action)
        self.connect = self.mock('connect')
        self.connect.return_value = self.client
        self.state = self.mock('describe')
        self.mock('sleep')
        self.mock('time').return_value = 1000
        self.mock('healthy').return_value = True
        self.ready = self.mock('ready')
        self.mock('target').return_value = self.target

    def mock(self, name):
        obj = patch.object(self.cycle, name)
        self.addCleanup(obj.stop)
        return obj.start()

    def test_one_start_then_verified_stop(self):
        self.state.side_effect = [('stopped', 0), ('pending', 1000), ('running', 1000),
                                  ('running', 1000), ('stopping', 1000), ('stopped', 1000)]
        self.cycle.begin(self.ti, 'run1')
        self.cycle.finish(self.ti, 'run1')
        self.client.start_instances.assert_called_once_with(InstanceIds=[self.target['instance_id']])
        self.client.stop_instances.assert_called_once_with(InstanceIds=[self.target['instance_id']])
        self.assertEqual(self.calls, ['claim', 'open', 'close'])

    def test_no_takeover_of_running_host(self):
        self.state.return_value = ('running', 900)
        with self.assertRaises(RuntimeError):
            self.cycle.begin(self.ti, 'run2')
        self.cycle.finish(self.ti, 'run2')
        self.client.stop_instances.assert_not_called()
        self.client.start_instances.assert_not_called()
        self.control.assert_not_called()

    def test_docker_probe_retried_then_ready(self):
        self.ready.side_effect = [RuntimeError(), None]
        self.state.side_effect = [('stopped', 0), ('running', 1000), ('running', 1000)]
        self.cycle.begin(self.ti, 'run1')
        self.assertEqual(self.ready.call_count, 2)
        self.client.start_instances.assert_called_once()

    def test_failed_link_cleanup_also_attempts_ec2_stop(self):
        self.state.side_effect = [('stopped', 0), ('running', 1000), ('running', 1000), ('stopped', 1000)]
        self.cycle.begin(self.ti, 'r')
        self.control.side_effect = RuntimeError('tunnel error')
        with self.assertRaises(RuntimeError):
            self.cycle.finish(self.ti, 'r')
        self.client.stop_instances.assert_called_once()

    def test_late_cleanup_cannot_stop_new_boot(self):
        self.state.side_effect = [('stopped', 0), ('running', 1000), ('running', 1002)]
        self.cycle.begin(self.ti, 'r')
        with self.assertRaises(RuntimeError):
            self.cycle.finish(self.ti, 'r')
        self.client.stop_instances.assert_not_called()

    def test_failed_start_response_after_side_effect(self):
        self.state.side_effect = [('stopped', 0), ('running', 1000), ('stopped', 1000)]
        self.client.start_instances.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.cycle.begin(self.ti, 'r')
        self.client.stop_instances.assert_called_once()
        self.cycle.finish(self.ti, 'r')
        self.assertEqual(self.calls, ['claim', 'close'])

    def test_remote_stop_failure_then_retry(self):
        self.state.side_effect = [('stopped', 0), ('running', 1000), ('running', 1000),
                                  ('running', 1000), ('stopped', 1000)]
        self.cycle.begin(self.ti, 'r')
        self.client.stop_instances.side_effect = [TimeoutError(), {}]
        with self.assertRaises(TimeoutError):
            self.cycle.finish(self.ti, 'r')
        self.cycle.finish(self.ti, 'r')
        self.assertEqual(self.client.stop_instances.call_count, 2)

    def test_never_start_if_tunnel_reservation_denied(self):
        self.control.side_effect = RuntimeError('busy')
        self.state.return_value = ('stopped', 0)
        with self.assertRaises(RuntimeError):
            self.cycle.begin(self.ti, 'r')
        self.client.start_instances.assert_not_called()

    def test_concurrent_start_not_owned(self):
        self.state.return_value = ('stopped', 0)
        self.started['StartingInstances'][0]['PreviousState']['Name'] = 'pending'
        with self.assertRaises(RuntimeError):
            self.cycle.begin(self.ti, 'r')
        self.cycle.finish(self.ti, 'r')
        self.client.stop_instances.assert_not_called()

    def test_startup_link_failure_stops_previously_started_instance(self):
        self.state.side_effect = [('stopped', 0), ('running', 1000), ('running', 1000), ('stopped', 1000)]
        self.ready.side_effect = RuntimeError('no Docker')
        with self.assertRaises(TimeoutError):
            self.cycle.begin(self.ti, 'r')
        self.cycle.finish(self.ti, 'r')
        self.client.stop_instances.assert_called_once()
        self.assertEqual(self.calls[-1], 'close')

    def test_no_action_for_failed_upstream(self):
        self.cycle.finish(self.ti, 'r')
        self.client.stop_instances.assert_not_called()
        self.control.assert_not_called()

    def dedicated(self):
        import power
        self.target.update(power.contract(outputs(), config()['private_ip'], bastion(), '192.0.2.50'))
        jump = Mock()
        self.connect.side_effect = lambda plan: jump if 'public_ip' in plan else self.client
        jump.start_instances.side_effect = lambda **k: self.calls.append('start bastion') or self.started
        jump.stop_instances.side_effect = lambda **k: self.calls.append('stop bastion')
        self.client.start_instances.side_effect = lambda **k: self.calls.append('start training') or self.started
        self.client.stop_instances.side_effect = lambda **k: self.calls.append('stop training')
        return jump

    def test_dedicated_bastion_wraps_training(self):
        self.dedicated()
        self.state.side_effect = [('stopped', 0)]*2 + [('running', 1000)]*2 + [
            ('running', 1000), ('stopped', 1000)]*2
        self.cycle.begin(self.ti, 'r')
        self.cycle.finish(self.ti, 'r')
        self.assertEqual(self.calls, ['claim', 'start bastion', 'start training', 'open', 'close',
                                      'stop training', 'stop bastion'])

    def test_partial_start_releases_bastion(self):
        jump = self.dedicated()
        self.state.side_effect = [('stopped', 0)]*2 + [('running', 1000)]*2 + [('stopped', 1000)]
        self.cycle.healthy.side_effect = RuntimeError('status failed')
        with self.assertRaises(RuntimeError):
            self.cycle.begin(self.ti, 'r')
        jump.stop_instances.assert_called_once()
        self.client.start_instances.assert_not_called()
        self.client.stop_instances.assert_not_called()

    def test_bastion_started_training_start_fails(self):
        jump = self.dedicated()
        self.state.side_effect = [('stopped', 0)]*2 + [('running', 1000)] + [('stopped', 0)]*4 + [
            ('running', 1000), ('stopped', 1000)]
        self.client.start_instances.side_effect = RuntimeError('insufficient capacity')
        with self.assertRaisesRegex(RuntimeError, 'insufficient capacity'):
            self.cycle.begin(self.ti, 'r')
        self.client.stop_instances.assert_not_called()
        jump.stop_instances.assert_called_once()

    def test_busy_training_never_starts_bastion(self):
        jump = self.dedicated()
        self.state.side_effect = [('stopped', 0), ('running', 950)]
        with self.assertRaises(RuntimeError):
            self.cycle.begin(self.ti, 'r')
        self.cycle.finish(self.ti, 'r')
        jump.start_instances.assert_not_called()
        jump.stop_instances.assert_not_called()

    def test_training_stop_error_does_not_leave_bastion_running(self):
        jump = self.dedicated()
        self.state.side_effect = [('stopped', 0)]*2 + [('running', 1000)]*4 + [('stopped', 1000)]
        self.cycle.begin(self.ti, 'r')
        self.client.stop_instances.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.cycle.finish(self.ti, 'r')
        jump.stop_instances.assert_called_once()


if __name__ == '__main__':
    unittest.main()
