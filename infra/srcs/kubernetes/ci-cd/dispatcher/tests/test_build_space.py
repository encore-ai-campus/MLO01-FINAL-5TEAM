"""Offline batch-agent storage tests. Docker is always a shell stub."""
from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class DockerStorage:
    marker: bool = True
    mount: str = '/docker-data'
    daemon: str = '/var/lib/docker'
    capacity: int = 55


class BuildSpace(unittest.TestCase):
    def probe(self, phase='start', *, free='30 30', storage=DockerStorage(), failure='none'):
        shell = str(Path(os.environ['ProgramFiles']) / 'Git/bin/bash.exe') if os.name == 'nt' else 'sh'
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            if storage.marker:
                (root / 'marker').touch()
            (root / 'mounts').write_text(f'1 2 8:1 {storage.mount} /var/lib/docker rw - ext4 /dev/sdc rw\n')
            script = (HERE / 'build-space.sh').read_text(encoding='utf8')
            script = script.replace('/proc/self/mountinfo', 'mounts').replace('$root/.team5-jenkins-build', 'marker')
            stub = r"""
PATH=/usr/bin:/bin
export PATH
df() {
    [ "$FAIL" != df ] || return 9
    echo "/dev/sdc $CAP 0 $(head -1 free) 10% /var/lib/docker"
    tail -n +2 free > rest && mv rest free
}
docker() {
    [ -z "${DOCKER_HOST:-}${DOCKER_CONTEXT:-}${BUILDX_BUILDER:-}${BUILDKIT_HOST:-}" ] || exit 91
    [ "$1" = "--host=unix:///var/run/docker.sock" ] || exit 92
    shift
    echo "$*" >> trace
    case "$*" in
        info*) echo "$DAEMON" ;;
        "builder prune --all --force"|"builder prune --force --filter until=24h")
            [ "$FAIL" != prune ] || return 7 ;;
        *) exit 93 ;;
    esac
}
"""
            (root / 'free').write_text(''.join(f'{int(v)*1024**2}\n' for v in free.split()), newline='\n')
            (root / 'guard').write_text(stub + script, encoding='utf8', newline='\n')
            (root / 'trace').touch()
            result = subprocess.run([shell, 'guard', phase], cwd=root, timeout=12, text=True, capture_output=True,
                                    env=dict(os.environ, FAIL=failure, CAP=str(storage.capacity * 1024**2),
                                             DAEMON=storage.daemon,
                                             DOCKER_HOST='invalid', DOCKER_CONTEXT='invalid',
                                             BUILDKIT_HOST='invalid', BUILDX_BUILDER='invalid'))
            trace = (root / 'trace').read_text().splitlines()
            return result, trace

    def test_start_maintains_old_cache_only(self):
        r, trace = self.probe(free='30 24')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(trace[1:], ['builder prune --force --filter until=24h'])

    def test_pressure_rechecks_before_continuing(self):
        r, trace = self.probe(free='6 15 25')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(trace), 3)
        self.assertEqual(trace[-1], 'builder prune --all --force')

    def test_next_threshold(self):
        r, trace = self.probe('next', free='10')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(trace), 1)
        r, trace = self.probe('next', free='9 10')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(trace[1:], ['builder prune --all --force'])

    def test_insufficient_after_cleanup(self):
        for phase, free in [('start', '6 8 23'), ('next', '6 9')]:
            with self.subTest(phase=phase):
                r, trace = self.probe(phase, free=free)
                self.assertIn('insufficient space', r.stderr)
                self.assertNotEqual(r.returncode, 0)
                self.assertEqual(trace[-1], 'builder prune --all --force')

    def test_invalid_environment_never_prunes(self):
        for case in [dict(storage=DockerStorage(marker=False)), dict(storage=DockerStorage(mount='/')),
                     dict(storage=DockerStorage(capacity=38)), dict(storage=DockerStorage(daemon='/other')),
                     dict(failure='df'), dict(phase='unknown'), dict(free='80')]:
            with self.subTest(case=case):
                r, trace = self.probe(**case)
                self.assertNotEqual(r.returncode, 0)
                self.assertFalse(any('prune' in cmd for cmd in trace))

    def test_prune_errors_stop_build(self):
        for phase in ['start', 'next']:
            with self.subTest(phase=phase):
                r, _ = self.probe(phase, failure='prune', free='5')
                self.assertEqual(r.returncode, 7)

    def test_batch_only_before_credentials_and_build(self):
        job = (HERE / 'Jenkinsfile').read_text(encoding='utf8')
        block = job[job.index('for (target in group)'):job.index('def buildCmd')]
        self.assertIn('if (leaders.size() > 1)', block)
        self.assertIn("firstImage ? 'start' : 'next'", block)
        self.assertIn('build-space.sh ${phase}', block)
        self.assertNotIn('withCredentials', block)
