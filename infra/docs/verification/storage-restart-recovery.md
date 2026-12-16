# [3주-인프라-09] 저장소 재시작 복구 시험 기록

- 요구사항: FR-INF-05, NFR-21
- 측정 항목: T-RST-01
- 결과 인계: 3주-PM-04
- 시험 상태: 12월 7일 현행 배치에서 Kafka·Redis 복구, PostgreSQL 자동 전환과 성공 응답 쓰기 유실 0건, RustFS 컨테이너 재시작과 시험 모델 보존을 확인했습니다. 12월 1일 사전 확인은 당시 환경 기록입니다.

## 1. 시험 환경

| 항목 | 기록 |
| --- | --- |
| 실행 일시 (시간대 포함) | |
| 시험 담당자 및 측정 클라이언트 | |
| Kafka 브로커 VM | |
| Redis VM | |
| RustFS 실행 위치 및 재시작 단위 | 83번 PC의 WSL `Ubuntu-24.04`에서 `rustfs` 컨테이너만 재시작 |
| PostgreSQL Primary 및 Replica의 VM·물리 PC 배치 | |
| 시험 전 동기 복제 및 etcd 상태 | |
| HAProxy 쓰기 주소 | |

### 재시작 전 사전 확인 · 2026-12-01 17:27 KST

| 대상 | 확인한 기준값 | 실제 시험에서 확인할 항목 |
| --- | --- | --- |
| Kafka | `192.168.0.230`, `.231`, `.234`의 브로커 3대가 실행 중이다. KRaft voter 3개, 조회 시 follower lag 최대 0이다. 실제 컨테이너 3개는 모두 Docker 재시작 정책 `no`다. | 부팅 후 자동 기동과 시험 토픽 이벤트 ID 대조 |
| Redis | `192.168.0.232:6379`의 컨테이너가 실행 중이고 `/data`에 Docker 볼륨이 있다. 실제 재시작 정책은 `no`다. | 부팅 후 자동 기동, 시험 키 유지와 동일 입력 재적재 결과 대조 |
| RustFS·MLflow | RustFS `192.168.0.83:9000/health`는 HTTP 200을 반환했다. MLflow `192.168.0.233:5000`에서 `rec_conversion`과 `rec_recommendation` 버전 1이 모두 `READY`이고 아티팩트 10개를 읽었다. | RustFS의 실제 재시작 단위를 확인하고 같은 버전의 파일을 다시 읽어 해시 대조 |
| PostgreSQL·etcd | Primary `db-02(.237)`, 동기 대기 `db-01(.236)`·`db-03(.238)`. 두 대기 모두 `streaming`, 조회 시 lag 0. Patroni는 `quorum`과 동기 대기 수 1을 사용하고, etcd 3개 모두 헬스 체크에 응답했다. | 물리 PC 배치 재확인, VM별 재합류, 전환 시간과 커밋 성공 쓰기 유실 측정 |
| HAProxy | `192.168.0.231:5000`으로 SQL 접속 시 `.237` Primary에 연결됐고, `synchronous_commit=on`과 기존 174번 관계표 `ready`, 12행을 조회했다. | 자동 전환 시험에서 `.231`을 유지하고 같은 주소로 첫 새 커밋 시각 기록 |

| 모델 버전 | 아티팩트 파일 | 재시작 전 SHA-256 |
| --- | --- | --- |
| `rec_conversion/1` | `model/purchase.json` | `c6446399ada784f825afa5815af8e95414e67459f232f0deaca0652a4aca48f5` |
| `rec_recommendation/1` | `model/ranker.txt` | `4625942a121650259df97dcf7225089f3c4c749fd6339a3e735d62d1361d1c17` |

## 2. 저장소별 결과

| 대상 | 시험 전 기준값 | 재시작 후 확인 항목 | 판정 | 근거 로그 |
| --- | --- | --- | --- | --- |
| Kafka | 브로커별 복제 상태, 시험 이벤트 ID·건수 | 브로커별 자동 기동·재합류, 이벤트 재조회 및 누락 건수 | 3대 순차 재부팅, 시험 이벤트 원본·정제 각 21건 일치 | 5절 |
| Redis | 시험 키·값·건수, 재적재 입력 | 자동 기동, 기존 키·값 유지, 별도 시험 키 공간에 재적재한 결과와 기준값의 일치 여부 | 재부팅 후 시험 키 3개 유지, 재적재 값 불일치 0건 | 5절 |
| RustFS | 모델 버전, 객체 경로, SHA-256 | 컨테이너 재시작 후 준비 상태, 같은 버전의 모델 객체 재다운로드 및 SHA-256 일치 여부 | HTTP 200 복구, 모델 버전·객체 경로·SHA-256 일치 | [RustFS 모델 보존 검증](#rustfs-모델-보존-검증) |
| PostgreSQL | 세 DB 노드의 역할·복제 상태 | VM별 자동 기동·재합류, 기존 Primary의 Replica 복귀, 성공 응답 쓰기 보존 | 3대 재합류 확인, 종료 전 성공 응답 12건 중 유실 0건 | [PostgreSQL 재시험](#postgresql-자동-전환-재시험) |

## 3. T-RST-01 측정값

세 시각은 같은 측정 클라이언트에서 기록합니다.

| 측정 항목 | 값 | 근거 로그 |
| --- | --- | --- |
| T0 · Primary VM 종료 요청 시각 | 12:15:49.596 KST | `T0_request` |
| T1 · Patroni에서 새 Primary 확인 시각 | 12:15:51.427 KST | `T1_new_primary` |
| T2 · 같은 HAProxy 쓰기 주소로 새 연결을 열어 첫 커밋에 성공한 시각 | 12:15:57.992 KST | `T2_first_commit` |
| Patroni 자동 전환 시간 (T1 − T0) | 1.831초 | `summary.automatic_failover_seconds` |
| 서비스 쓰기 복구 시간 (T2 − T0) | 8.395초 | `summary.write_recovery_seconds` |
| 종료 전 동기 복제 상태에서 커밋 성공 응답을 받은 쓰기 건수 | 12건 | `summary.success_before` |
| 위 성공 응답 건 중 새 Primary에서 조회되지 않은 건수 (합격 기준 0건) | 0건 | `summary.lost_before` |
| 연결 단절 등으로 커밋 응답 여부가 불명확한 건수 | 0건 | `summary.unknown` |

## 4. PM 전달 요약

| 항목 | 결과 |
| --- | --- |
| 서비스 쓰기 복구 시간 (T-RST-01) | 8.395초 |
| 커밋 성공 응답 쓰기 유실 건수 | 종료 전 성공 12건 중 0건 |
| 전체 판정 | Kafka·Redis 복구, PostgreSQL 자동 전환·유실 0건, RustFS 컨테이너 복구·시험 모델 보존 확인 |
| 시험 범위 | 공유 RustFS는 컨테이너 재시작으로 검증했습니다. 호스트 재부팅 후 자동 기동은 별도 검증 항목입니다. |
| 시험 로그 및 결과 링크 | [PostgreSQL 재시험](#postgresql-자동-전환-재시험) · [RustFS 모델 보존 검증](#rustfs-모델-보존-검증) |
| PM 전달 일시 | |

## 5. 현행 배치 검증 · 2026-12-07 KST

관리 PC의 WSL에서 대상 VM을 한 대씩 정상 재부팅했습니다. 각 다음 작업은 직전 대상의 자동 기동과 클러스터 재합류를 확인한 뒤 진행했습니다. Kafka 시험 데이터는 기존 #211 테스트 토픽에서 읽었습니다. 새 메시지를 발행하지 않았습니다.

| 대상 | 재시작 요청 → 복구 확인 | 결과 |
| --- | --- | --- |
| Kafka `kafka-01`, PC 2 `.237` | 11:53:16 → 11:53:41 | 부팅 ID 변경, Kafka 자동 기동, 시험 토픽 6개 파티션 모두 ISR 3 |
| Kafka `kafka-02`, PC 3 `.238` | 11:53:56 → 11:54:34 | 부팅 ID 변경, Kafka 자동 기동, 시험 토픽 6개 파티션 모두 ISR 3 |
| Kafka `kafka-03`, PC 4 `.239` | 11:54:45 → 11:55:18 | 부팅 ID 변경, Kafka 자동 기동, 시험 토픽 6개 파티션 모두 ISR 3 |
| Redis VM, PC 1 `.233` | 11:55:58 → 11:56:21 | 부팅 ID 변경, `redis-server` 자동 기동, 사전 `aof_enabled:1` 확인 |
| RustFS, 83번 PC의 WSL `rustfs` 컨테이너 | 13:11:47 → 13:11:49 | 컨테이너 시작 시각 변경, S3 준비 상태 HTTP 200, 모델 버전·SHA-256 일치 |

Kafka는 각 재부팅 뒤 원본·정제 토픽에서 `read_committed`로 21건씩 다시 읽었습니다. 레코드 본문을 정렬한 SHA-256이 아래 기준값과 매번 일치했습니다.

| 시험 토픽 | 재시작 전후 SHA-256 |
| --- | --- |
| `nov-sample-01-actions` | `8609fba6ff1842e82773a7e33daf1b00b6edb6998482f549bda08a980c40191f` |
| `nov-sample-01-refined` | `e1c7e1d59bbaf281fed3cfa41edc5bd18e0f169cac1679fc69501ce1c439f5de` |

Redis는 격리된 `team5:rst146:1796612156` 아래 시험 키 3개의 값이 재부팅 뒤 그대로 유지됐습니다. 같은 입력을 `reload` 키 공간에 다시 넣어 건수 3개와 값 불일치 0건을 확인했습니다. 시험 키에는 24시간 TTL을 적용했습니다.

PostgreSQL 사전 확인에서는 Primary `postgresql-02`(PC 3, `.235`), 동기 대기 `postgresql-01`(PC 2, `.234`)·`postgresql-03`(PC 4, `.236`), 두 대기의 복제 지연 0과 etcd 3/3 정상 응답을 확인했습니다. 전환 시험의 고정 쓰기 주소는 Primary와 다른 호스트의 `192.168.0.234:5000`입니다.

### PostgreSQL 재시작과 자동 전환 관측

| VM | 확인한 부팅 시각 (KST) | 최종 역할 |
| --- | --- | --- |
| `postgresql-01` | 11:58:26 | Primary |
| `postgresql-03` | 11:58:58 | 동기 대기, `streaming`, 지연 0 |
| `postgresql-02` | 11:59:38 | 기존 Primary가 재부팅 후 동기 대기로 재합류, `streaming`, 지연 0 |

세 VM에서 재부팅 후 `etcd`, `patroni`, `haproxy-postgresql`의 활성 상태를 확인했습니다. `postgresql-02`의 Patroni 서비스 종료 시작 로그는 11:59:22, `postgresql-01`의 승격 로그는 11:59:26.858입니다. 이 두 시각은 서버 로그입니다. T-RST-01에 필요한 클라이언트의 종료 요청 시각·새 Primary 확인 시각·첫 성공 커밋의 전체 출력은 회수하지 못했습니다.

고정 HAProxy 쓰기 주소 `192.168.0.234:5000`에 전환 후 SQL로 연결해 Primary 읽기와 `synchronous_commit=on`을 확인했습니다. 시험 실행 `rst146-1796612355`의 DB 잔존 행은 86건이며 첫 8개 ID가 모두 존재합니다. 연속 시험 번호 중 `13`, `14`, `15`, `17`이 없지만 클라이언트 응답 기록이 없어서 이 요청을 성공 응답 유실, 응답 불명, 연결 실패 중 어느 것으로 분류할지는 미확인입니다. 동기 커밋 성공 응답 전체의 유실 0 판정과 같은 주소의 최초 쓰기 복구 시간은 보류합니다.

### PostgreSQL 자동 전환 재시험

2026-12-07 KST, 실행 ID `rst146-1796613325`. 이전 시험에서 쓴 `.234`가 이번 시험의 Primary였으므로, 재부팅 대상과 분리된 `192.168.0.235:5000`을 시험 시작부터 마지막 조회까지 고정했습니다. `postgresql-01` VM만 정상 재부팅했고 `postgresql-02`가 자동 승격했습니다. 승격 관측 시 생존 etcd 2대가 모두 정상 응답했고, 재부팅한 VM은 복제 지연 0의 대기로 복귀했습니다. 최종 etcd 상태는 3/3 정상입니다.

시험 테이블에 고유 ID를 기록할 때마다 `synchronous_commit=on`과 동기 대기 설정을 확인했습니다. 종료 전 성공 12건과 전환 후 성공 5건을 같은 HAProxy 주소로 재조회해 17건 모두 일치했습니다. 연결 단계에서 타임아웃이 발생해 쓰기 명령을 보내지 않은 시도는 4건이며, 커밋 응답 불명은 0건입니다.

자동 전환은 1.831초, 같은 HAProxy 주소에서 관측한 첫 성공 커밋까지는 8.395초였습니다. 첫 성공 뒤에도 연결 타임아웃이 한 번 있었고, 이어진 4회 쓰기는 연속 성공했습니다. 경과 시간은 클라이언트의 반올림 전 시각으로 계산했습니다. 원본 로그는 관리 PC의 `outputs/rst146/rst146-1796613325.jsonl`에 보관했습니다.

### RustFS 모델 보존 검증

2026-12-07에 로그인된 RustFS 콘솔에서 `current.json`과 그 포인터가 가리키는 `purchase.json`을 재시작 전후에 각각 새로 내려받았습니다. 83번 PC의 `Ubuntu-24.04`에서 `rustfs` 컨테이너만 13:11:47 KST에 재시작했습니다. 첫 준비 상태 요청은 HTTP 503이었고, 13:11:49 KST에 HTTP 200으로 복구됐습니다. Docker가 기록한 컨테이너 시작 시각도 13:03:23.248에서 13:11:47.757 KST로 바뀌었습니다.

| 대상 | 재시작 전후 일치한 값 |
| --- | --- |
| 버킷 | `team5-shop-test` |
| 구매 전환 모델 평가 버전 | `conversion-2026.12.03-1` |
| 버전 포인터 | `trials/official-202-177-evaluation-20261203/conversion_model/current.json` |
| 모델 객체 | `trials/official-202-177-evaluation-20261203/conversion_model/bundles/conversion-2026.12.03-1/purchase.json` |
| 모델 객체 크기 | 8,947바이트 |
| 모델 객체 SHA-256 | `e6d348dc36da8ee6cadac998034378025c4f2efc5ee816fc6dd36220bc9aacc3` |

포인터와 모델 객체는 각각 재시작 전 13:10:12·13:10:38, 재시작 후 13:12:15·13:12:28 KST에 내려받았습니다. 두 모델 파일에서 직접 계산한 SHA-256은 각각 포인터의 `bundle_sha256`과 일치했고, 포인터 파일 자체의 SHA-256도 전후 일치했습니다. 비교 결과는 관리 PC의 `outputs/rst146/rustfs-restart-20261207.json`에 보관했습니다.

## 6. 시연 환경 검증 · 2026-12-07 KST

| 항목 | 관측 결과 | 판정 |
| --- | --- | --- |
| 1. Cloudflare 공개 추천 API | 최초 시험에서는 FastAPI Deployment가 없어 `/api/recommendations/`가 HTTP 503이었습니다. FastAPI가 Ready인 상태에서 재시험한 결과, 새 공개 주소에서 `/store/`와 `/api/recommendations/` 모두 HTTP 200이었고 추천은 대체 목록 10건을 반환했습니다. | 공개 API 응답과 대체 목록 확인. 개인화 추천은 미검증. |
| 2. 화면 서버·API 재시작 후 데이터와 모델 유지 | 12:25:56에 `frontend` 롤링 재시작을 요청하고 12:26:13에 완료를 확인했습니다. 교체된 Django 파드에서 같은 DB의 `Product` 테이블 4행 및 상품 ID `1004767`, `1004856`, `1005115`, `4804056`가 일치했습니다. 화면 서버가 사용하는 상품 이력 전체와 FastAPI의 모델 버전은 미검증입니다. | 화면 서버의 시험 테이블 조회 확인, API 재시작 검증 대기 |
| 4. 시연 날짜 구간 적재·재생 시작 및 준비 시간 | 기존 샘플 `nov-sample-01`은 10:52:47에 Job 시작, 10:53:42에 완료했습니다. 10배속으로 재생해 Kafka가 21건을 확인했습니다. 별도 `pct2-6h-dbd25e4b-start` 초기화 Job은 12:24:59~12:25:03에 완료했고 예정 행 수 50,754건을 기록했습니다. | 샘플 재생 55초와 별도 초기화 Job 4초 확인. 시연 대상 구간의 적재 및 전체 준비 시간은 미측정 |
| 5. 시연 환경 가동 | 12:26:44에 `frontend`와 `cloudflared`가 각각 1/1 Ready였습니다. 같은 점검 구간에서 Kubernetes 노드 5/5 Ready를 확인했습니다. `spark-decision`, `delta-loader`, `redis-consumer`의 설정 복제 수는 0이었습니다. | 화면·터널 가동 기록 확보, 전체 시연 가동 판정 보류 |

화면 재시작 로그는 관리 PC의 `outputs/rst146/demo-frontend-restart.log`에 보관했습니다. 시연 대상 구간의 준비 시간은 확정 구간 입력의 적재 시작부터 해당 재생의 첫 Kafka 발행 확인까지 같은 클라이언트에서 측정합니다. 시연 시작·종료 시각, 시작 시점의 파드 Ready 상태, 종료 시점의 Job 상태와 공개 응답을 가동 기록에 남깁니다.

### Cloudflare Tunnel 재시작 검증

2026-12-07에 `cloudflared` Deployment만 롤링 재시작했습니다. 재시작 전 FastAPI는 1/1 Ready였고, 기존 공개 주소로 요청한 추천 API는 대체 목록 10건을 반환했습니다.

| 증빙 항목 | 결과 |
| --- | --- |
| 재시작 전 Quick Tunnel 주소 | `garden-obtained-affairs-unavailable.trycloudflare.com` |
| 재시작 요청 | 14:06:21.490 KST |
| 새 파드와 Cloudflare 연결 등록 | `cloudflared-7448dc7885-qsltr`, 14:06:33 KST |
| 재시작 후 Quick Tunnel 주소 | `weekends-invest-differences-trading.trycloudflare.com` |
| 관리 PC 기본 DNS 기준 공개 접속 복구 | 14:07:39.813 KST, 재시작 요청 후 **78.323초**에 쇼핑몰 HTTP 200 및 추천 응답 수신 |
| 공개 DNS로 HTTP 상태 재확인 | 14:07:44.069 KST `/store/` HTTP 200, 14:07:45.192 KST `/api/recommendations/` HTTP 200 |
| 공개 추천 응답 | `is_fallback=true`, 목록 10건, 버전 `pop-20191101T000000Z-r2`, 요청 ID `64f26571-073b-4c10-931f-7fd9738ba79c` |

새 파드가 Cloudflare에 연결된 직후 관리 PC 기본 DNS는 새 호스트명을 해석하지 못했습니다. 기본 DNS에서 접속 가능한 시점까지 재시도해 위 복구 시간을 기록했습니다. HTTP 상태 재확인에는 공개 DNS `1.1.1.1`이 반환한 IP를 사용하고 TLS 호스트명 검증을 유지했습니다. 측정 로그는 관리 PC의 `outputs/rst146/cloudflare-retest.jsonl`에 보관했습니다. 이 시험은 공개 경로와 대체 추천 응답을 확인했습니다.

### 208 구매 전환 예측 검증 · 2026-12-07 20:57 KST

**완료 기준 1의 구매 전환 경로를 확인했습니다.** 공개 쇼핑몰 상품 목록에서 상품 `60500007`의 상세를 한 번 열었습니다. 브라우저가 보낸 조회 행동과 같은 이벤트 ID가 Kafka 원본·정제·예측 요청 토픽과 PostgreSQL의 예측 한 행에서 일치했습니다.

- 실행 ID는 `rehearsal-20261209`입니다. 웹 재생 시계는 `operator_paused`이고 재생 기준 시각은 `2019-11-01T00:00:00Z`였습니다. 아래 시각은 실제 처리 시각입니다.
- `redis-consumer`는 `--prediction-topic rec_conversion_request --prediction-input-calculator libs.features.redis_purchase_inputs:calculate --prediction-input-version sequence-input-v1`로 실행 중이었습니다.
- `default/conversion-request-worker`는 기존 이미지와 Kafka 소비 그룹을 유지하고, [dev 커밋 fadbf6d의 워커](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/fadbf6d7cac3d2b1ee09ba4bc103a3f69b1e66be/web/recommendation_api/conversion_request_worker.py)를 읽기 전용 ConfigMap `conversion-request-worker-dev-fadbf6d`에서 실행했습니다. 파드 안 파일과 Git 원본의 SHA-256은 모두 `f09d6fa7ab752681f06c93e7bd060497d379312f368a18747434ee6f7f87b285`였습니다.

| 확인 위치 | 이번 행동에서 확인한 값 |
| --- | --- |
| 워커 | `conversion-request-worker-5cbcc96b7-wvg4s` Ready 1/1, 재시작 0회. 20:56:41 KST에 파티션 0~5 할당 |
| 프론트 Nginx | 20:57:29 KST `GET /store/products/60500007/` 200, `POST /api/behavior/view/` 200 |
| Kafka | 같은 이벤트 `web:d84f3539-3f41-46f5-9b6c-8fe371772934`가 `rec_behavior` 파티션 1·오프셋 0 → `rec_behavior_clean` 1·0 → `rec_conversion_request` 4·0 순으로 확인됨 |
| 구매 전환 API | 워커가 예측 토픽·파티션·오프셋으로 생성한 요청 ID `2fcc2859-b7fd-55ec-ac14-31aa7c8cc434`가 `POST /internal/conversion-predictions`의 FastAPI 성공 로그와 일치 |
| PostgreSQL | `team5_shop.conversion.prediction`에서 해당 실행 ID·이벤트 ID·`source=web`에 해당하는 행 1개. `prediction_id=5ad4bc6f-c942-4687-afe0-e19d3c494b0f`, `status=ok`, 저장 시각 20:57:34.448 KST |
| 예측값 | 구매 확률 7.4607%, 모델 `conversion-2026.12.03-1`, 묶음 SHA-256 `e6d348dc36da8ee6cadac998034378025c4f2efc5ee816fc6dd36220bc9aacc3` |

FastAPI 로그 한 줄과 새 워커의 처리 카운터를 함께 기록했습니다. 로그의 `Z`는 UTC입니다.

```text
2026-12-07T11:57:34.476607391Z INFO:     conversion request_id=2fcc2859-b7fd-55ec-ac14-31aa7c8cc434 status=200 elapsed_ms=35.846
rec_conversion_request_received_total 1
rec_conversion_request_stored_total 1
rec_conversion_request_committed_offset{partition="4"} 1
```

같은 기록을 다시 확인하려면 `team5_shop`에서 조회합니다.

```sql
SELECT prediction_id, status, created_at, purchase_probability, conversion_model_version
FROM conversion.prediction
WHERE source = 'web'
  AND replay_run_id = 'rehearsal-20261209'
  AND event_id = 'web:d84f3539-3f41-46f5-9b6c-8fe371772934';
```

쿠폰의 실제 화면 노출은 4주-PM-03에서 별도로 판정합니다.

### 객체 저장소의 현재 모델 버전 전환 검증

4주-백엔드-06에서 FastAPI가 RustFS의 현재 모델 버전 포인터를 읽고, 4주-인프라-04에서 API 배포의 모델 PVC 마운트를 제거하고 객체 저장소 설정을 연결합니다. 두 작업 완료 후 모델 전환 증빙을 이 문서에 추가합니다. Redis는 추천에 쓰는 온라인 피처 저장소이며, 이 검증의 모델 버전 비교는 RustFS 포인터와 FastAPI 응답에서 수행합니다.

1. 현재 포인터가 가리키는 모델 A의 버전과 묶음 SHA-256을 기록하고 FastAPI가 보고한 버전·해시와 대조합니다.
2. 시연용 RustFS 포인터를 검증된 모델 B로 전환합니다. 배포 방식에 따라 API가 새 포인터를 읽는 시점과 API 재시작 여부를 기록합니다.
3. 새 버전 B와 SHA-256을 API에서 확인하고, 같은 시험 입력으로 Cloudflare 공개 추천 응답을 기록합니다. 기존 모델 파일을 손으로 복사하지 않아도 B로 바뀌는지 확인합니다. 결과에는 포인터 전환 시각, API가 B를 확인한 시각, 공개 요청 ID를 남깁니다.
