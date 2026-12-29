"""Validate the isolated broker profile without accessing any cluster."""
from pathlib import Path
import shutil
import subprocess
import unittest


PROFILE = Path(__file__).resolve().parents[1] / 'experiments' / 'kafka_gc' / 'mix74.env'


class KafkaProfileTest(unittest.TestCase):
    def test_broker_options(self):
        lines = PROFILE.read_text(encoding='ascii').splitlines()
        self.assertEqual(len(lines), 2)
        env = dict(line.split('=', 1) for line in lines)
        heap = env['KAFKA_HEAP_OPTS'].split()
        gc = env['KAFKA_JVM_PERFORMANCE_OPTS'].split()
        self.assertEqual(heap, ['-Xms1024m', '-Xmx1024m', '-XX:ActiveProcessorCount=2', '-XX:TieredStopAtLevel=1'])
        self.assertEqual(gc, ['-server', '-XX:+UseG1GC', '-XX:MaxGCPauseMillis=50',
                              '-XX:ParallelGCThreads=2', '-XX:ConcGCThreads=1', '-Djava.awt.headless=true'])
        if shutil.which('java'):
            result = subprocess.run(
                ['java', *heap, *gc, '-Xlog:gc', '-version'],
                capture_output=True, text=True, timeout=20, check=True,
            )
            self.assertIn('Using G1', result.stdout + result.stderr)
