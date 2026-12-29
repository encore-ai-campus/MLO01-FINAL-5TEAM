"""Local controls and synthetic metadata. No external clients."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ci
import preflight as pf


class Preflight(unittest.TestCase):
    def test_isolated_reader(self):
        subprocess.run([sys.executable, '-I', '-B', str(Path(ci.__file__)), '--help'],
                       check=True, stdout=subprocess.PIPE)

    def test_workspace(self):
        patterns = (ci.ROOT / '.gitignore').read_text(encoding='utf8').splitlines()
        self.assertTrue({'/.ci-results/', '/.ci-gitops/', '/.cd-carry.json'} <= set(patterns))

    def test_source_guard(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in ci.CONTROL_FILES:
            (root / name).parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(ci.ROOT / name, root / name)
        self.assertEqual(pf.controls(root), pf.controls(ci.ROOT))
        file = root / ci.CONTROL_FILES[-1]
        original = file.read_bytes()
        for old, new in [(b'Deny', b'Warn'), (b"'frontend'", b"'other'"), (b"'main'", b"'dev'"),
                         (b'UPDATE', b'CREATE'), (b'!has(object.spec.sources)', b'true')]:
            with self.subTest(old=old), self.assertRaises(ValueError):
                file.write_bytes(original.replace(old, new))
                pf.controls(root)

    def test_job_bindings(self):
        for job, folder in zip(('ci', 'cd', 'config'), ('dispatcher', 'argocd', 'argocd/config-review')):
            code = (Path(ci.__file__).parents[1] / folder / 'Jenkinsfile').read_text(encoding='utf8')
            for flag in pf.FLAGS[job]:
                self.assertIn('env.' + flag, code)
            for key in pf.CREDENTIALS[job]:
                self.assertIn("credentialsId: '" + key + "'", code)

    def test_matching_image_scope(self):
        ci_env = dict(CD_GITOPS_IMAGE_APPS='backend,airflow')
        cd_env = dict(CD_GITOPS_IMAGE_APPS='airflow, backend')
        data = dict(ci=ci_env, cd=cd_env)
        self.assertNotIn('ci.cd.image_scope', pf.missing(data, 'a'*64))
        for key, value in [('CD_GITOPS_IMAGE_APPS', 'backend'), ('CD_STREAM_ENABLED', 'true'),
                           ('CD_BACKEND_ONLY_REVISION', 'a'*40)]:
            changed = dict(data, cd={**cd_env, key: value})
            self.assertIn('ci.cd.image_scope', pf.missing(changed, 'a'*64))
        cd_env['CD_GITOPS_IMAGE_APPS'] = 'cloudflared'
        self.assertIn('cd.CD_GITOPS_IMAGE_APPS', pf.missing(data, 'a'*64))

    def test_missing_review(self):
        self.assertIn('cd.CD_ARGOCD_REVIEWED_SHA256', pf.missing({}, 'a'*64))
        data = dict.fromkeys(('ci_pvc', 'cd_pvc', 'source_guard', 'restricted_ssh', 'recovery_rbac', 'argo_sources'), True)
        for job in pf.FLAGS:
            data[job] = dict.fromkeys(pf.FLAGS[job], 'true')
            data[job].update(credentials=list(pf.CREDENTIALS[job]), approvers_verified=True,
                             CD_DISCORD_PRIMARY_APPROVER_ID='1'*18, CD_DISCORD_APPROVER_IDS='2'*18,
                             CD_DISCORD_GUILD_ID='3'*18, CD_DISCORD_CHANNEL_ID='4'*18)
        self.assertEqual(pf.missing(data, 'a'*64, True).count('cd.CD_SPARK_PROFILE'), 1)
        data['cd']['CD_SPARK_PROFILE'] = 'spark-nov-full'
        for name in ('cd', 'config'):
            data[name]['CD_ARGOCD_REVIEWED_SHA256'] = 'a'*64
        self.assertEqual(pf.missing(data, 'a'*64, True), [])
        data['ci'].update(CD_TRIGGER_ENABLED='false', credentials=[])
        data['cd']['CD_DISCORD_APPROVER_IDS'] = '1'*18
        data['config']['CD_DISCORD_CHANNEL_ID'] = '5'*18
        self.assertIn('config.discord_identity', pf.missing(data, 'a'*64, True))
        data.pop('config')
        issues = pf.missing(data, 'b'*64, True)
        self.assertTrue({'cd.discord_identity', 'ci.CD_TRIGGER_ENABLED', 'ci.dockerhub-push',
                         'config.CD_CONFIG_APPLY_ENABLED', 'cd.CD_ARGOCD_REVIEWED_SHA256'} <= set(issues))
