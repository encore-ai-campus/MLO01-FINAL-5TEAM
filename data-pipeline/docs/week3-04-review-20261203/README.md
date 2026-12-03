# 데이터04 PR170 추가 리뷰 처리

2026-12-03 · 이재원 · 기준 dev 87246a5 · [PR170](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/pull/170)

## 결과

PM의 추가 코드 요청 세 가지(웹 호환, 압축 비용, 롤백)를 구현·검증했다. 관련 시험 **64/64, skip 0**. 웹·ML·mlops·인프라 소스는 변경하지 않았다. 실제 Redis 한도에 대한 인프라 확인은 남아 있으므로 카드 전체 용량 통과/Done을 대신 선언하지 않는다.

| 요청 | 반영 |
|---|---|
| 웹 사본의 압축 미지원 | 관심 목록 writer의 기본값을 기존 List 형식으로 유지. 수정하지 않은 실제 웹 `_interest` 경로로 읽기 확인 |
| 압축·해제 평균/p99 | 같은 2% 동결 스냅샷 사용자 상태 87,120개 전부 실측, 아래 표 참조 |
| 이전 worker로 복귀 | 무손실 기존 형식 변환 도구 추가. 실제 전용 Redis에서 TTL·포인터·큰 오프셋·중복 행동·다른 실행 키 보존, 재시도 및 게시 재개 확인 |

## 쓰기 설정과 안전한 전환

`data06/.env.example`과 로컬/클러스터 compose에서 다음 값을 전달한다.

| 환경변수 | 기본값 | 의미 |
|---|---|---|
| DATA06_INTEREST_STORAGE_FORMAT | legacy | 기존 웹과 같은 상품 List를 저장 |
| DATA06_USER_STATE_STORAGE_FORMAT | compressed | 내부 사용자 상태는 무손실 압축. 새 worker는 원문/압축 두 형식 모두 읽음 |

관심 목록 압축은 모든 소비자의 `decode_items` 지원이 확인된 뒤에만 첫 번째 값을 `compressed`로 설정한다. 웹 코드는 이 PR에서 수정하지 않았다. 저장값을 이미 압축한 실행에서 환경변수만 legacy로 바꾸면 이전 세대가 남는다. 이를 막기 위해 기존 압축 세대가 발견되면 게시 전 실패하며, 아래 변환을 먼저 해야 한다. 같은 마감 시각 재요청은 기존대로 게시하지 않는다. 이것이 기존 압축값 변환을 대신하지는 않는다.

**기존 최대 960바이트/한 세대, 두 정의 환산 6.45GB는 압축 모드의 실측이다. 기본 legacy 모드에 이 수치를 적용하면 안 된다.** legacy는 웹 반영 전 소규모 호환용이며 전체 사용자 운영 메모리 적합성은 별도로 확인해야 한다. 상품 개수·구매 제외·피처 계산은 바꾸지 않았다.

## 사용자 상태 1건당 비용

Linux Docker, Python 3.12.16, CPU 1개 제한·메모리 1GiB, 단일 Python 프로세스. 원본 DB4는 GET/SCAN만 했다. 100건 준비 후 전체 87,120개 상태·961,104개 보존 행동을 측정했다. `perf_counter_ns`로 JSON 처리·zlib·base64를 포함한 함수 1회 wall time을 쟀다. Redis 읽기·검산은 측정 구간 밖이다.

| 작업 | 평균 | p95 | p99 | 최대 |
|---|---:|---:|---:|---:|
| 상태 압축/직렬화 | 0.181601ms | 0.541964ms | 1.606613ms | 26.006818ms |
| 상태 해제/역직렬화 | 0.087907ms | 0.257809ms | 0.610413ms | 11.845748ms |

모든 복원값 차이 **0건**. 전체 측정은 읽기·검산 포함 39.401초, Python 최대 RSS 45.77MiB. 상이한 구간의 p99를 합쳐 전체 p99로 쓰지 않는다. Kafka→Redis 전체 지연이나 VM 측정은 아니며 01번 성능 목표 통과 근거로 사용하지 않는다. 직렬화 바이트는 공백 없는 JSON 기준으로 MEMORY USAGE와 다르다.

재현은 `experiments/benchmark_state_codec.py --redis-url <읽기전용 표본 URI> --pattern 'data06:*:user:*' --report <결과.json>`. 첨부 JSON의 CPU 1·메모리 1GiB 조건으로 Docker를 제한해야 한다.

## 이전 worker로 되돌리는 순서

1. 모든 실시간 반영·초기 적재·복구·관심 일 배치 writer를 정지한다. 새 reader는 변환 완료까지 유지한다. 해당 Redis DB의 복구용 백업을 Redis 밖에 확보한다. 변환하면 메모리가 늘므로 기존 형식이 들어갈 여유를 먼저 확인한다. 부족하면 별도 용량의 Redis에 이력/백업으로 재구축해 검증 후 전환한다.
2. 새 이미지의 `rewrite_storage_legacy.py`를 **dry-run**으로 실행한다. 설정의 인증값을 사용하고 명령/로그에 비밀번호를 쓰지 않는다. 재생은 DB0, 화면은 DB1을 명시한다. 두 DB에 모두 압축값을 썼다면 각각 실행한다.

```text
python /opt/data06/rewrite_storage_legacy.py --db 0 --run-id <복귀할_실행_ID> --report /state/rollback-dry.json
python /opt/data06/rewrite_storage_legacy.py --db 0 --run-id <복귀할_실행_ID> --apply --writers-stopped --report /state/rollback-applied.json
```

3. 도구는 지정한 `data06:<실행_ID>:user:*`와 그 DB의 **모든** `rec:feat:user:*:interest7d` 정의/세대를 검사·변환한다. 후자는 전역 키이므로 다른 일 배치도 모두 정지해야 한다. 사전 검사에서 해제 불가 값이 나오면 쓰기 전 중단한다. 이 도구는 데이터 변환용이며 정지 여부를 자동 보증하지 않는다.
4. `logical_sha256 == readback_sha256`, 차이/삭제/TTL 위반 0을 확인한다. 처리 위치, 세대 포인터, 다른 실행 내부 키를 바꾸지 않는다. WATCH와 KEEPTTL을 사용한다. 도중 실패하면 새 reader를 유지한 채 원인을 해결하고 재시도한다. 이미 변환한 값도 읽으므로 재시도가 가능하다. 실패한 상태로 구형 worker를 시작하지 않는다.
5. 두 환경변수를 모두 `legacy`로 정하고, 구형 reader의 원문 읽기와 새 게시를 확인한 뒤 이전 worker를 재개한다. 구형 배포에는 설정이 없어도 기존 JSON writer가 동작한다. 도구의 0건 삭제는 키 전체를 지운다는 뜻이 아니다. 정상 TTL 경과는 계속되므로 짧은 TTL 자료는 여유 있는 점검 창을 확보한다.

실제 전용 Redis 시험: dry-run 쓰기0, apply의 두 대상 키 복원값 차이0, 큰 오프셋/TTL/현재 포인터/다른 실행 유지, 재실행 변경0, 손상 형식 사전 차단, 변환 뒤 기존 List 게시 재개 통과. 공용 Redis에 이 작업을 실행하지 않았다.

## 예산과 남은 확인

기존 [전체 예산 대조](../week3-04-final-budget-20261203/README.md)는 유지한다. **압축 모드** 두 정의 추정 used_memory 6.45GB·관측 RSS 환산 7.85GB는 실제 운영 피크/복제/버퍼 여유를 제외한 계획치다. 오늘 공용 Redis 읽기전용 한도 조회는 인증 공급 VM 응답 시간 초과로 미확인(`redis-runtime-limits.json`). 이전 Docker hard limit 0은 무제한 설정이며 할당 승인이나 여유 증명이 아니다. 인프라에서 실제 한도와 여유를 확인해야 용량 수용 판정을 내릴 수 있다. 메모리 한도·공용 키·공용 배포는 변경0.

## 데이터02 문서 후속 정리

같은 담당 문서의 단순 정정도 포함했다. `week3-02-common-visits-20261203/README.md`: 방문 정책6+완료 게시3=9개, 증빙 tar.gz, DATA10으로 옮긴 시험4개의 파일/함수명과 PR168 위치를 명시했다. 02는 기존 Done 유지, 데이터/학습표/관계표 재생성이나 ML 재수신은 필요 없다.
