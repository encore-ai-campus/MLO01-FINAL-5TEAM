from pathlib import Path
import signal
from threading import Event

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, InterfaceError, OperationalError, close_old_connections, connection
from redis.exceptions import RedisError

from store.db_retry import is_transient, run_db_retry
from store.projection import ProjectionBusy, process_one, restore_redis_from_db


DRAIN_DIR = Path('/tmp/team5-worker-drain')


def run_worker(stop, drain_dir, stdout, stderr):
    drain_dir.mkdir(mode=0o700, exist_ok=True)
    (drain_dir / 'ready').touch()
    unavailable = False
    while not stop.is_set():
        try:
            token = (drain_dir / 'request').read_text(encoding='ascii')
        except FileNotFoundError:
            (drain_dir / 'ack').unlink(missing_ok=True)
        else:
            # process_one and its DB transaction return before this loop can acknowledge.
            ack = drain_dir / 'ack'
            try:
                acknowledged = ack.read_text(encoding='ascii')
            except FileNotFoundError:
                acknowledged = None
            if acknowledged != token:
                temp = drain_dir / 'ack.tmp'
                temp.write_text(token, encoding='ascii')
                temp.replace(ack)
            stop.wait(0.1)
            continue
        close_old_connections()
        try:
            processed = run_db_retry(process_one)
            if unavailable:
                stdout.write("저장소 연결 복구")
                unavailable = False
            if not processed:
                stop.wait(0.25)
        except (RedisError, DatabaseError, InterfaceError) as error:
            if isinstance(error, (DatabaseError, InterfaceError)):
                if not is_transient(error) and not isinstance(error, (OperationalError, InterfaceError)):
                    raise
                connection.close()
            if not unavailable:
                stderr.write("저장소 연결 대기 중. 같은 행동 ID로 재시도합니다.")
                unavailable = True
            stop.wait(1)


class Command(BaseCommand):
    help = "커밋된 장바구니 행동을 Redis에 반영하는 로컬 워커"

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="준비된 행동 한 건만 처리")
        parser.add_argument("--restore", action="store_true", help="시작 전 DB 기준 applied 행동으로 Redis 복원")

    def handle(self, *args, **options):
        if options["restore"]:
            try:
                restored = run_db_retry(restore_redis_from_db)
            except ProjectionBusy as exc:
                raise CommandError(str(exc)) from exc
            self.stdout.write(f"Redis 장바구니 복원 완료: {restored}건")
        if options["once"]:
            run_db_retry(process_one)
            return
        stop = Event()
        registrations = {sig: signal.signal(sig, lambda *_: stop.set()) for sig in (signal.SIGINT, signal.SIGTERM)}
        try:
            run_worker(stop, DRAIN_DIR, self.stdout, self.stderr)
        finally:
            for sig, handler in registrations.items():
                signal.signal(sig, handler)
