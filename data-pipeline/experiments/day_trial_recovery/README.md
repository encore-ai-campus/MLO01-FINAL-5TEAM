# 하루치 재생·복구 시험 도구

`vm167day-582ef7cfc0`에서 실제로 사용한 시험 실행기와 발행·복구·검증 도구다. VM에서 내보낸 원본 9개 파일의 바이트를 `source-sha256.json`과 대조했다. 재생 입력 119,424건, 초기 20건, 10배속의 세 조건 시험을 끝낸 버전이다.

동결된 처리 소스 명세의 기준 커밋은 `cbc132f84b88640d2637bf01e74f7d6a02f0c042`다. 저장소 PR의 dev 기준과 VM 시험 소스 기준은 다르다. 이후 병합된 TTL·표 이름 변경까지 포함한 dev 전체를 하루치 재시험한 결과로 표시하지 않는다.

## 포함한 동작

| 파일 | 역할 |
| --- | --- |
| `runner.py` | ASAP/500ms/1초 순차 실행, 같은 체크포인트로 작업 재시작, 원본·정제·피처·Redis 반영 완료 확인 |
| `reliable_day_producer.py` | `acks=all`·멱등 발행, 120초 delivery timeout, 영수증 저널, Kafka 대조 뒤 누락 ID만 재발행 |
| `recovery_receipts.py` | 물리 Kafka 위치와 고유 이벤트 ID를 별도로 대조. 원본 전송 사본을 숨기지 않고 계산 |
| `recovery_decisions.py` | 물리 사본 판정을 보존하면서 고유 원본 ID별 비교 자료 생성. 한 ID의 비중복 판정이 두 개면 거부 |
| `verify_full_day_trigger.py` | Redis·Delta 누락/중복, 통과 이벤트별 피처, 실제 온라인 표본, 지연·동기화 검증 |
| `compare_trigger_results.py` | 동일 입력/공통 통과·동일 세션 모집단의 지연 비교. 장애 포함 여부와 물리 사본 별도 기록 |
| `recovery_manager.py` | 실행기 종료 후 제한된 재시도, 같은 실행 ID/체크포인트 재개. 검증 실패는 attention으로 남김 |
| `recovery_manager_watch.py` | VM에서 관리 프로세스 생존 감시. 데스크톱 연결과 별개로 동작 |
| `finalize_recovery_vm.py` | 종료 시 보고서·전체 증빙 ZIP·파일별 체크섬 작성 |

기존 종료 확인은 Redis 로그의 마지막 배치가 보고한 파티션만 더해, 다른 파티션의 처리 위치를 놓칠 수 있었다. 실행기는 전체 로그에서 파티션별 완료 위치의 최대값을 누적한 뒤 비교한다. Kafka 소비 위치·Redis 상태·Spark 체크포인트를 초기화해서 완료로 만드는 방식은 사용하지 않는다.

## 실행 환경과 범위

이 도구들은 **완료된 팀 VM 시험을 재현하기 위한 실행 스냅샷**이다. 시험 ID, VM 주소, 이미지 태그, `/state`·호스트 경로가 당시 값으로 고정돼 있다. 경로를 받아 임의의 운영 환경을 배포하는 범용 CLI가 아니다. 새로운 시험으로 일반화한 버전의 실행 결과로 표시하지 않는다.

- 원래 호스트: `.230`의 `/opt/team5-vm-test/state/releases/vm167day-582ef7cfc0` 및 `/home/infra-admin/data01-final-20261203`.
- `runner.py`는 `<release 경로> --adopt`를 받아 기존 실행을 잇는다. 완료 파일과 체크포인트가 있어야 하며, 기존 기록을 지우거나 같은 이름으로 재생산하지 않는다.
- `reliable_day_producer.py`는 `warm|work|recover <case 실행 ID>`를 받는다. 실제 VM에서는 release의 `tools`가 `/opt/benchmark`로 마운트되어 있다. 원본 작업 명령은 별도 증빙 ZIP에 보존했다.
- Spark/Redis/Delta 처리 소스 107개는 복구 전후 동일했다. 이 폴더의 관리·발행·검증 도구만 바꿨다.
- Redis는 이 시험의 전용 loopback `16467`이다. 시험 도구의 직접 접속은 이 격리 환경용이며, 서비스 Sentinel 접속 방식을 바꾸지 않는다.
- 당시 표 이름 `feature_history`는 실행 증빙을 재현하기 위해 유지했다. 운영 표의 `gold_session_feature` 전환은 PR #198의 별도 범위다.
- 파일에는 인증값을 넣지 않았다. 기존 VM의 비밀 설정은 증빙과 Git에 포함하지 않았다.

## 확인한 결과와 한계

ASAP/0.5초/1초 모두 완주했다. Redis·Delta 누락과 중복 반영, 통과 이벤트 피처 차이는 모두 0건이다. 0.5초의 Kafka 원본 전송 사본 1건은 보존했으며, 늦음 392건은 정제 표에 남기고 피처 반영 대상에서 제외했다.

세 조건 모두 장애가 포함돼 무장애 성능 비교에서는 제외한다. p95 3초·p99 5초와 Delta 전체 60초 동기화 목표는 미달이다. 발행·복구 보완으로 지연 목표까지 해결됐다고 보지 않는다. 1초 조건에서도 Delta Java heap 부족 1회가 발생했고 자동 재시작 후 완주했다. 브로커의 근본 자원/네트워크 원인은 미확정이다.

최종 수치와 실패·복구 기록은 `../../docs/week3-01-day-recovery-final-20261204`에 있다. 315MB 전체 ZIP은 Git에 넣지 않았고, 파일명·SHA-256·크기는 그 폴더의 `artifacts.json`으로 확인한다.

## 저장소에서 검증

`data-pipeline`에서 아래 시험을 실행한다. Spark·Kafka·Redis를 새로 띄우지 않고, 중복/누락 대조와 원본 코드 바이트·최종 보고서 정합성을 확인한다.

```bash
python -m unittest -v tests.test_day_trial_recovery
```

새 하루치 재생이나 이미지 배포를 수행한 시험은 아니다. VM 완주 증빙과 저장소의 순수 함수 회귀를 구분한다.
