import time

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, InterfaceError, OperationalError, close_old_connections, connection
from redis.exceptions import RedisError

from store.db_retry import is_transient, run_db_retry
from store.projection import ProjectionBusy, process_one, restore_redis_from_db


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
        unavailable = False
        while True:
            close_old_connections()
            try:
                processed = run_db_retry(process_one)
                if unavailable:
                    self.stdout.write("저장소 연결 복구")
                    unavailable = False
                if not processed:
                    time.sleep(0.25)
            except (RedisError, DatabaseError, InterfaceError) as error:
                if isinstance(error, (DatabaseError, InterfaceError)):
                    if not is_transient(error) and not isinstance(error, (OperationalError, InterfaceError)):
                        raise
                    connection.close()
                if not unavailable:
                    self.stderr.write("저장소 연결 대기 중. 같은 행동 ID로 재시도합니다.")
                    unavailable = True
                time.sleep(1)
