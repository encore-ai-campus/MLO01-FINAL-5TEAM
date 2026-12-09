"""Boundary guards work without Spark, Delta, boto3 or a live service."""
import copy
import importlib.util
import subprocess
import sys
import json
import tempfile
import os
import shlex
import hashlib
import unittest
from pathlib import Path
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'data09' / 'publication_batch' / 'batch_runner.py'
spec = importlib.util.spec_from_file_location('publication_batch_runner', SCRIPT)
batch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(batch)
launcher_spec = importlib.util.spec_from_file_location('publication_launcher', SCRIPT.with_name('start_publication.py'))
launcher = importlib.util.module_from_spec(launcher_spec)
launcher_spec.loader.exec_module(launcher)


class PublicationBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.receipt = {
            'run_id': 'rehearsal-20261210', 'boundary_time_utc': '2019-11-02T00:00:00Z',
            'delta_version': 7, 'delta_uri': 's3a://test/silver', 'action_topic': 'actions',
            'end_offsets': {'0': 4, '1': 8},
            'completed_offsets': {name: {'0': 4, '1': 8} for name in ('decision', 'redis', 'delta')},
        }

    def validate(self, receipt):
        return batch.validate_receipt(receipt, 'rehearsal-20261210', '2019-11-02T00:00:00Z', 7)

    def test_complete_partition_positions_pass(self):
        self.assertIs(self.validate(self.receipt), self.receipt)

    def test_wrong_run_cutoff_or_version_fails(self):
        for field, value in [('run_id', 'other'), ('boundary_time_utc', '2019-11-03T00:00:00Z'), ('delta_version', 8)]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.validate(dict(self.receipt, **{field: value}))

    def test_unprocessed_partition_in_any_consumer_fails(self):
        for consumer in ('decision', 'redis', 'delta'):
            receipt = copy.deepcopy(self.receipt)
            receipt['completed_offsets'][consumer]['1'] = 7
            with self.subTest(consumer=consumer), self.assertRaises(ValueError):
                self.validate(receipt)

    def test_missing_partition_fails(self):
        receipt = copy.deepcopy(self.receipt)
        del receipt['completed_offsets']['redis']['0']
        with self.assertRaises(ValueError):
            self.validate(receipt)

    def test_empty_and_invalid_offsets_fail(self):
        for positions in ({}, {'0': True}, {'0': -1}, {'0': 1.0}):
            with self.subTest(positions=positions), self.assertRaises(ValueError):
                self.validate(dict(self.receipt, end_offsets=positions))

    def test_non_integer_and_negative_delta_versions_fail(self):
        for value in (True, 7.0, -1):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.validate(dict(self.receipt, delta_version=value))

    def test_unpinned_inputs_fail(self):
        for field in ('action_topic', 'delta_uri'):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.validate(dict(self.receipt, **{field: ''}))

    def test_publish_cannot_start_without_execute(self):
        result = subprocess.run([sys.executable, str(SCRIPT), '--publish'], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('--publish requires --execute', result.stderr)
        self.assertNotIn('ModuleNotFoundError', result.stderr)

    def test_execution_requires_boundary_receipt_before_spark_import(self):
        result = subprocess.run([sys.executable, str(SCRIPT), '--execute'], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Pinned Delta version and verified boundary receipt required', result.stderr)
        self.assertNotIn('ModuleNotFoundError', result.stderr)

    def test_launcher_preview_does_not_create_a_job_or_copy_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            receipt = base / 'receipt.json'
            receipt.write_text(json.dumps(self.receipt), encoding='utf8')
            template = {'metadata': {'name': 'test', 'labels': {}}, 'spec': {
                'template': {'spec': {'containers': [{'name': 'batch'}]}}}}
            (base / 'publisher-check-r2.job.json').write_text(json.dumps(template), encoding='utf8')
            with patch.object(sys, 'argv', ['start_publication.py', '--run-id', self.receipt['run_id'], '--release-dir', str(base), '--receipt', str(receipt)]), patch.object(launcher.subprocess, 'run') as run, redirect_stdout(StringIO()) as stdout:
                launcher.main()
            run.assert_not_called()
            self.assertFalse(json.loads(stdout.getvalue())['creates_job'])
            job = json.loads(Path(json.loads(stdout.getvalue())['preview_job']).read_text())
            self.assertIn('--execute --publish', job['spec']['template']['spec']['containers'][0]['command'][2])

    def test_launcher_rejects_another_run_before_start(self):
        with tempfile.TemporaryDirectory() as directory:
            receipt = Path(directory) / 'receipt.json'
            receipt.write_text(json.dumps(dict(self.receipt, run_id='another-run')), encoding='utf8')
            with patch.object(sys, 'argv', ['start_publication.py', '--run-id', self.receipt['run_id'], '--receipt', str(receipt), '--start']), patch.object(launcher.subprocess, 'run') as run:
                with self.assertRaises(ValueError):
                    launcher.main()
            run.assert_not_called()

    def preview(self, base, run_id, *, root='/state/batch/long-run', environment=False):
        receipt=base/('receipt-'+run_id+'.json')
        receipt.write_text(json.dumps(dict(self.receipt,run_id=run_id)),encoding='utf8')
        template={'metadata':{'name':'old','labels':{}},'spec':{'template':{'spec':{'containers':[{'name':'batch','args':['obsolete']}],'volumes':[]}}}}
        (base/'publisher-check-r2.job.json').write_text(json.dumps(template),encoding='utf8')
        argv=['start_publication.py','--receipt',str(receipt)]
        env={'DATA_PUBLICATION_RUN_ID':run_id,'DATA_PUBLICATION_WORK_ROOT':root,'DATA_PUBLICATION_RELEASE_DIR':str(base),'DATA_PUBLICATION_OCTOBER_PATH':'/shared/october.parquet'}
        if not environment:argv+=['--run-id',run_id,'--work-root',root,'--release-dir',str(base),'--october-path','/shared/october.parquet']
        with patch.dict(os.environ,env,clear=True),patch.object(sys,'argv',argv),patch.object(launcher.subprocess,'run') as call,redirect_stdout(StringIO()) as output:
            launcher.main()
        call.assert_not_called()
        result=json.loads(output.getvalue())
        return result,json.loads(Path(result['preview_job']).read_text(encoding='utf8'))

    def test_other_run_and_custom_paths_preview(self):
        with tempfile.TemporaryDirectory() as directory:
            result,job=self.preview(Path(directory),'nov-full-preview-20261212',root='/state/custom batch')
            self.assertFalse(result['creates_job'])
            self.assertEqual(result['fallback_prefix'],'fallback/nov-full-preview-20261212/')
            command=job['spec']['template']['spec']['containers'][0]
            self.assertNotIn('args',command)
            args=shlex.split(command['command'][2].split('; exec ',1)[1])
            self.assertEqual(args[2],'/state/custom batch/batch_runner.py')
            self.assertEqual(args[args.index('--work-root')+1],'/state/custom batch')
            self.assertEqual(args[args.index('--october-path')+1],'/shared/october.parquet')
            self.assertIn('/receipts/nov-full-preview-20261212/',result['receipt_target'])

    def test_environment_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            result,_=self.preview(Path(directory),'nov-env-preview',environment=True)
            self.assertEqual(result['run_id'],'nov-env-preview')
            self.assertEqual(result['work_root'],'/state/batch/long-run')

    def test_run_names_and_receipts_do_not_collide(self):
        with tempfile.TemporaryDirectory() as directory:
            base=Path(directory)
            a,_=self.preview(base,'nov-first');b,_=self.preview(base,'nov-second')
            self.assertNotEqual(a['job_name'],b['job_name'])
            self.assertNotEqual(a['receipt_target'],b['receipt_target'])

    def test_same_request_preview_is_stable(self):
        with tempfile.TemporaryDirectory() as directory:
            a,first=self.preview(Path(directory),'nov-retry')
            b,second=self.preview(Path(directory),'nov-retry')
            self.assertEqual(a,b);self.assertEqual(first,second)

    def test_invalid_run_id_rejected_before_any_command(self):
        for run_id in ('../outside','bad;touch-test','a/b','','UPPER','with.dot','with_under','a'*64,'current'):
            with self.subTest(run_id=run_id),patch.object(sys,'argv',['start_publication.py','--receipt','unused','--run-id',run_id]),patch.object(launcher.subprocess,'run') as call,redirect_stdout(StringIO()):
                with self.assertRaises(SystemExit):launcher.main()
                call.assert_not_called()

    def test_runner_rejects_the_same_invalid_ids_before_spark(self):
        for run_id in ('UPPER','with.dot','with_under','a'*64,'current'):
            with self.subTest(run_id=run_id):
                result=subprocess.run([sys.executable,str(SCRIPT),'--preview','--run-id',run_id],capture_output=True,text=True)
                self.assertNotEqual(result.returncode,0)
                self.assertIn('current is reserved',result.stderr)
                self.assertNotIn('ModuleNotFoundError',result.stderr)

    def test_maximum_length_run_id_passes_both_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            base=Path(directory);run_id='a'*63
            result,_=self.preview(base,run_id)
            self.assertLessEqual(len(result['job_name']),63)
            receipt=base/('receipt-'+run_id+'.json')
            process=subprocess.run([sys.executable,str(SCRIPT),'--preview','--run-id',run_id,'--delta-version','7','--boundary-receipt',str(receipt)],capture_output=True,text=True)
            self.assertEqual(process.returncode,0,process.stderr)

    def test_batch_preview_needs_no_spark_or_external_connections(self):
        with tempfile.TemporaryDirectory() as directory:
            base=Path(directory);r=dict(self.receipt,run_id='nov-full-preview')
            receipt=base/'receipt.json';receipt.write_text(json.dumps(r),encoding='utf8')
            result=subprocess.run([sys.executable,str(SCRIPT),'--preview','--run-id',r['run_id'],'--cutoff',r['boundary_time_utc'],'--delta-version','7','--boundary-receipt',str(receipt),'--work-root',str(base/'work'),'--october-path',str(base/'unopened.parquet')],capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            doc=json.loads(result.stdout.split('PUBLISHER_BATCH_RESULT ',1)[1])
            self.assertFalse(doc['official_publication']);self.assertEqual(doc['external_connections'],0)
            self.assertEqual(doc['fallback_prefix'],'fallback/nov-full-preview/')
            self.assertFalse((base/'work').exists())

    def test_batch_preview_rejects_wrong_run(self):
        with tempfile.TemporaryDirectory() as directory:
            receipt=Path(directory)/'receipt.json';receipt.write_text(json.dumps(self.receipt),encoding='utf8')
            result=subprocess.run([sys.executable,str(SCRIPT),'--preview','--run-id','nov-other','--delta-version','7','--boundary-receipt',str(receipt)],capture_output=True,text=True)
            self.assertNotEqual(result.returncode,0)
            self.assertIn('receipt run/cutoff/version mismatch',result.stderr)

    def test_changed_snapshot_does_not_overwrite_preview(self):
        with tempfile.TemporaryDirectory() as directory:
            base=Path(directory);result,_=self.preview(base,'nov-pinned')
            old=Path(result['preview_job']).read_bytes()
            receipt=base/'changed.json';receipt.write_text(json.dumps(dict(self.receipt,run_id='nov-pinned',delta_version=8)),encoding='utf8')
            with patch.object(sys,'argv',['start_publication.py','--run-id','nov-pinned','--work-root','/state/batch/long-run','--release-dir',str(base),'--october-path','/shared/october.parquet','--receipt',str(receipt)]),patch.object(launcher.subprocess,'run') as call:
                with self.assertRaisesRegex(ValueError,'inputs changed'):launcher.main()
            call.assert_not_called();self.assertEqual(Path(result['preview_job']).read_bytes(),old)


class PublicationStagingRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.receipt={'run_id':'nov-retry','boundary_time_utc':'2019-11-02T00:00:00Z','delta_version':7}
        self.body=json.dumps({'replay_run_id':'nov-retry','data_cutoff_at':'2019-11-02T00:00:00Z','payload':[1,2]},sort_keys=True).encode()
        self.checksum=hashlib.sha256(self.body).hexdigest().encode('ascii')

    def prepare(self,target,receipt=None,build=None):
        return batch.prepare_staged_files(target,receipt or self.receipt,build or (lambda:self.body),json.loads)

    def assert_complete(self,target):
        self.assertEqual(target.read_bytes(),self.body)
        self.assertEqual(target.with_suffix('.json.sha256').read_bytes(),self.checksum)
        self.assertEqual(json.loads((target.parent/'input-receipt.json').read_text()),self.receipt)

    def test_all_partial_file_combinations_recover(self):
        for mask in range(7):
            with self.subTest(mask=mask),tempfile.TemporaryDirectory() as directory:
                target=Path(directory)/'popular.json'
                files=[target,target.with_suffix('.json.sha256'),target.parent/'input-receipt.json']
                contents=[self.body,self.checksum,json.dumps(self.receipt).encode()]
                for index,(path,content) in enumerate(zip(files,contents)):
                    if mask&(1<<index):path.write_bytes(content)
                result=self.prepare(target)
                self.assertFalse(result[2]);self.assert_complete(target)

    def test_complete_verified_files_are_reused(self):
        with tempfile.TemporaryDirectory() as directory:
            target=Path(directory)/'popular.json';self.prepare(target)
            with patch.object(batch.os,'replace') as replace:
                result=self.prepare(target,build=lambda:self.fail('Unexpected rebuild'))
            self.assertTrue(result[2]);replace.assert_not_called();self.assert_complete(target)

    def test_actual_process_exit_after_each_install_recovers(self):
        for fail_after in (1,2,3):
            with self.subTest(fail_after=fail_after),tempfile.TemporaryDirectory() as directory:
                target=Path(directory)/'popular.json'
                child='''import importlib.util,json,os,sys
from pathlib import Path
spec=importlib.util.spec_from_file_location('batch',sys.argv[1]);batch=importlib.util.module_from_spec(spec);spec.loader.exec_module(batch)
receipt=json.loads(sys.argv[3]);body=bytes.fromhex(sys.argv[4]);kill=int(sys.argv[5]);replace=batch.os.replace;count=0
def interrupted(source,destination):
 global count
 replace(source,destination);count+=1
 if count==kill:os._exit(73)
batch.os.replace=interrupted
batch.prepare_staged_files(Path(sys.argv[2]),receipt,lambda:body,json.loads)
'''
                result=subprocess.run([sys.executable,'-c',child,str(SCRIPT),str(target),json.dumps(self.receipt),self.body.hex(),str(fail_after)],capture_output=True,text=True)
                self.assertEqual(result.returncode,73,result.stderr)
                recovered=self.prepare(target)
                self.assertEqual(recovered[2],fail_after==3)
                self.assert_complete(target)
                self.assertTrue(self.prepare(target,build=lambda:self.fail('Unexpected second rebuild'))[2])

    def test_pinned_input_change_is_rejected_even_with_partial_files(self):
        with tempfile.TemporaryDirectory() as directory:
            target=Path(directory)/'popular.json';self.prepare(target)
            target.with_suffix('.json.sha256').unlink()
            before=target.read_bytes()
            with self.assertRaisesRegex(ValueError,'Retry inputs changed'):
                self.prepare(target,receipt={**self.receipt,'delta_version':8})
            self.assertEqual(target.read_bytes(),before)

    def test_complete_corrupt_checksum_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            target=Path(directory)/'popular.json';self.prepare(target)
            target.with_suffix('.json.sha256').write_bytes(b'0'*64)
            with self.assertRaisesRegex(ValueError,'checksum mismatch'):self.prepare(target)

    def test_incomplete_legacy_receipt_write_is_rebuilt(self):
        with tempfile.TemporaryDirectory() as directory:
            target=Path(directory)/'popular.json'
            (target.parent/'input-receipt.json').write_text('{')
            self.assertFalse(self.prepare(target)[2]);self.assert_complete(target)

    def test_wrong_generated_list_is_not_installed(self):
        with tempfile.TemporaryDirectory() as directory:
            target=Path(directory)/'popular.json'
            wrong=json.dumps({'replay_run_id':'other','data_cutoff_at':self.receipt['boundary_time_utc']}).encode()
            with self.assertRaisesRegex(ValueError,'run/cutoff mismatch'):
                self.prepare(target,build=lambda:wrong)
            self.assertFalse(target.exists())


if __name__ == '__main__':
    unittest.main()
