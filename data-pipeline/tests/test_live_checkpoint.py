"""Run the production path policy against the JDK without needing Spark."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class LiveCheckpointTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('javac') and shutil.which('java'), 'JDK required')
    def test_scope(self):
        root = Path(__file__).resolve().parents[1]
        policy = root / 'data06' / 'live_checkpoint' / 'ChangelogScope.java'
        self.assertTrue(policy.is_file())
        with tempfile.TemporaryDirectory() as work:
            subprocess.run(
                ['javac', '-d', work, str(policy), str(root / 'tests' / 'ScopeTest.java')],
                check=True,
            )
            subprocess.run(['java', '-cp', work, 'team5.live.ScopeTest'], check=True)
