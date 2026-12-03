# 데이터08: 실제 RustFS 체크포인트로 다른 VM에서 재기동

실행 ID: `vm195s3-41c4601195`. 2026-12-03 PM은 드라이버 프로세스 종료 시험 범위를 수용했고, 남은 요청은 **시험한 코드를 GitHub에 연결하는 것**이다. 이 PR은 최신 dev에서 데이터08 코드와 증빙만 분리한다. 기존 PR #158의 데이터05·06 보완은 이 PR에 포함하지 않는다.

| 검증 | 실제 결과 |
| --- | --- |
| 이전 → 새 드라이버 | 192.168.0.234 → 192.168.0.230 |
| 재사용 query ID | 738ede9f-5de9-464f-a29e-566bb64e1953 |
| 입력 / 정제 물리 행 / 재발행 사본 | 16 / 22 / 6 |
| 원본 위치로 접은 판정 | 통과 10·중복 4·늦음 2, 재시작 전후 차이 0 |
| Redis 실제 쓰기 ACK | 통과 10건 각각 1회, 누락·중복 0 |
| Delta 원본 / 정제 / 피처 이력 | 16 / 16 / 10, 누락·중복 0 |
| 강제 종료 → Redis 따라잡기 | 139.835초, 시계 차이 보정·재시작 전 증빙 확인 대기 포함 |
| 재시작 제출 → Redis 따라잡기 | 107.551초 |

발행 ACK 직후·Spark 배치 커밋 전에 `os._exit(93)`으로 종료했다. 새 VM은 동일 RustFS checkpoint/query ID와 두 RocksDB 상태 연산자를 이어받았다. 원본 로그는 `vm195s3-evidence.tar.gz`, 핵심 수치는 `verification.json`에 있다. VM 전체 전원 중단·NFS 장애 시험은 수행하지 않았다. 서버 전체 장애 시험은 인프라 범위이며, 이번 08번의 추가 완료 조건으로 남겨두지 않는다.

## 시험 코드와 Git 코드 대조

VM 파일은 CRLF, Git blob은 LF다. `pr158-and-dev-comparison.json`은 PM이 언급한 핵심 4개 파일이 PR #158과 **LF 정규화 후 내용이 같음**을 보여 준다. dev에는 checkpoint_paths.py가 없고 일부 호출부도 달라 이 PR로 연결한다.

`runtime-source-lock.json`은 핵심 4개와 실행·검증 파일 3개의 실제 VM SHA-256, Git LF SHA-256, 줄바꿈 형식을 고정한다. `vm195s3-tested-core.zip`에는 VM에서 사용한 7개 파일의 원래 바이트를 보존했다. redis_kafka.py는 기존 dev와 내용이 같아 변경 diff에는 없지만 잠금 검증에 포함된다. 이 대조는 7개 파일의 동일성을 증명하며 모든 배포 의존성까지 같은 해시라는 뜻은 아니다.

저장소 루트에서 실행:

```powershell
python data-pipeline/experiments/verify_vm_source_lock.py --revision HEAD
python data-pipeline/experiments/build_cross_vm_bundle.py --revision HEAD --output .deps/data08-rebuild
cd data-pipeline
python -m unittest tests.test_checkpoint_paths -v
```

소스 대조 7/7 및 경로 단위 시험 11/11 통과. VM 시험 수치는 기존 완료 실행의 원본이며, 이번 PR 포장 과정에서 새 VM 성능 시험을 수행한 것으로 쓰지 않는다. 체크포인트는 `DATA06_CHECKPOINT_ROOT`로 선택하고 같은 실행의 경로 변경·기존 체크포인트 우회는 차단한다. 기본값은 기존 NFS 경로다. 기본 owner bucket 1024와 Delta 배치 제한 기본값은 유지한다. 시험용 owner bucket을 바꾸면 새 실행·체크포인트가 필요하다.

## 재현 범위

`experiments/control_cross_vm.py`, `cross_vm_agent.py`, `launch_cross_vm.py`는 해당 VM 시험에 사용한 스크립트다. 팀 IP·이미지·기존 배포 경로·SSH 키 **경로**가 들어 있으므로 다른 환경에서는 설정을 대조해야 한다. 인증값은 저장하지 않으며 JCEKS는 컨테이너에 기존 파일을 마운트한다. `build_cross_vm_bundle.py`로 지정 커밋의 오버레이를 재구성한다. 전체 VM 시험은 공용 자원을 쓰므로 이 검증 명령에 의해 자동 시작되지 않는다.

웹·ML·mlops·인프라 소스 변경은 없다. Plane 댓글·카드 상태는 자동 변경하지 않는다.
