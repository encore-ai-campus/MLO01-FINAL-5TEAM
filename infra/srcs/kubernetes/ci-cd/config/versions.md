# Kubernetes 이미지와 실행 설정 대조

2026-12-17 17:29 KST에 저장한 점검 기록을 기준으로 한다. 비교 당시 dev 커밋은 `05fb1b2`다. 이 기록은 그 시점의 이미지 기준이며, 새 배포의 성공이나 현재 서비스 상태를 보장하지 않는다.

## 버전 기준

기본 YAML에는 태그와 SHA-256 digest를 함께 적는다. 표에는 digest 앞 12자리만 표시했다. Deployment는 실행 중이던 파드별 이미지 ID, Job은 같은 접두사의 가장 최근 성공 실행에 기록된 이미지 참조, 학습 파드는 Airflow 실행 템플릿을 대조했다.

| 대상 | 태그 | digest 앞 12자리 |
| --- | --- | --- |
| Django와 정적 파일 복사 | `web-sha-05fb1b2` | `9d3c07106037` |
| Nginx와 브라우저 검사 | `stable-alpine` | `e34b30a4e365` |
| 추천 API | `api-sha-05fb1b2` | `239899866b59` |
| 장바구니 워커 | `web-v1` | `a44bf18a6516` |
| 구매 전환 워커 | `api-sha-ab54bdf` | `5e50dd185b23` |
| Redis 컨슈머와 재생기 | `data06-sha-38d0e69` | `1712f3a3f306` |
| 행동 판정과 Delta 적재 | `spark-stream-sha-38d0e69` | `d1ac1ad15932` |
| 일 마감 | `daily-batch-v1` | `1990c3911c5c` |
| Airflow 서버 | `airflow-control-sha-27e1cbd` | `91612146323d` |
| Airflow 학습 파드 | [학습 버전 파일](../../airflow/worker-release.yaml)의 전체 커밋 태그 | `b9ce8c3e0abe` |
| MLflow | `mlflow-v1` | `7d91d40b1a39` |
| Cloudflare 터널 | `2026.11.2` | `55c7e3e8d89d` |

- Deployment 10개에서 파드 14개를 비교했다. 두 Nginx 파드의 상위 인덱스는 달랐지만 두 인덱스가 가리키는 `linux/amd64` 이미지는 같았다. 이 환경의 하위 manifest를 고정했다. 다른 CPU 아키텍처를 추가할 때는 다시 선택한다.
- 재생기 `event-replay-nov-full-20261212`의 producer는 data06 이미지를 사용했다. 일 마감은 `day-close-3c79479bb778-2019-11-30-a1-auto`를 기준으로 했다. 공통 Job에 없는 `verify-full-input`, `wait-for-processing`, `interest`는 해당 실행에서 별도로 추가됐다.
- Airflow는 학습 이미지와 Git 커밋을 함께 관리한다. `ML_REQUIRE_CUTOFF_MANIFESTS=1`로 마감별 입력 명세를 요구한다. 기존 실행의 ID와 시각은 기본값에 넣지 않는다.

## 같은 이미지에서 달랐던 실행 코드

[비교용 Kustomize 구성](observed-20261217/bindings.yaml)은 외부 ConfigMap 이름과 마운트 경로를 기록한다. 기본 배포와 Argo CD에는 연결하지 않았다. 단독으로 적용하지 않는다.

| 대상 | 점검 당시 코드 ConfigMap |
| --- | --- |
| Django 화면 시계 | `screen-live-clock-0756393dad8d` |
| 구매 전환 워커 | `conversion-worker-code-a202b7cb4f83` |
| Redis 컨슈머 | `nov-full-redis-writes-e8a80e59a2` |
| Spark 행동 판정 | `nov-full-key-order-3643d7a24b51` |
| Delta 적재 | `nov-full-delta-event-prune-4baecc647ec9` |

기본 YAML만 적용하면 이미지에 내장된 코드가 실행될 수 있다. 다음 배포 전에는 위 파일이 새 이미지에 포함됐는지와 기존 마운트를 유지할지 확인한다. 현재 파드의 실행 코드와 새 이미지 파일의 동등성은 이미지 ID만으로 판정할 수 없다.

- 세 데이터 처리 서비스의 실행 설정은 `nov-full-20261212-run`의 키를 참조한다. 이 ConfigMap의 값은 변경될 수 있다. 과거 오프셋이나 Secret 값은 기록하지 않았다. 기존 실행을 이어갈 때는 [실행 설정 검사](README.md)로 현재 체크포인트와 입력을 별도로 확인한다.
- Redis 컨슈머의 `provide-prometheus-client`는 보조 이미지와 마운트가 기록에 남아 있었다. 원래 명령은 수집되지 않아 비교용 복사 명령을 작성했다. 로컬에서 라이브러리가 복사되는 것까지 확인했다.
- 실행별 리소스와 Delta 옵션은 참고용이다. 비교 검사는 일부 환경변수의 실제 값, 실행 인수, 외부 데이터, Spark 실행기 파드, 관리 대상 이외의 임시 서비스까지 검증하지 않는다.

## 오프라인 검사

저장소 루트에서 [검사 환경](README.md)을 준비하고 실행한다.

```sh
python infra/srcs/kubernetes/ci-cd/config/versions.py
python -m unittest discover -s infra/srcs/kubernetes/ci-cd/config/tests
```

점검 당시 로컬 파일이 있는 경우에만 아래 명령으로 대조한다. 원본 점검 파일은 Git에 올리지 않는다.

```sh
python infra/srcs/kubernetes/ci-cd/config/versions.py --snapshot outputs/audit338-20261217-1726/live.json
```

`Airflow snapshot review`는 [현재 동기화 기준](README.md#airflow-동기화-범위)과 과거 점검 기록의 차이를 표시한다. 12월 17일 기록은 학습 이미지와 마감 검사 값이 같아도 예전 비교 예외, `airflow-executor`의 전체 파드 템플릿 패치, `airflow-training`의 마감 검증 패치가 남아 있었다. 기록에는 패치 대상과 경로만 있어 기존 패치 원문은 전환 전에 별도로 검토한다.

`snapshot only`는 해당 선택적 배포 파일이 체크아웃한 커밋에 없어 검사하지 못한 코드 마운트다. #343 배포 파일이 없을 때 `feedback-bronze-1216`의 3개 마운트가 여기에 해당한다. 파일이 포함되면 일반 서비스와 같은 기준으로 대조한다.

검사는 클러스터와 통신하지 않는다. 스냅샷의 `inventory`에서 워크로드, ConfigMap 참조와 버전을 읽고 `status`에서 파드별 준비 상태와 이미지 ID, Job 성공 시각을 확인한다. 새 릴리스에서 기존 점검 기록과 차이가 생기면 새 기록과 변경 사유를 검토한다. Jenkins가 Argo CD에 지정하는 이미지 재정의는 Git 기본값보다 우선할 수 있다.

## 12월 20일 구매 전환 워커 이관

12월 17일 비교표는 과거 기록으로 유지한다. 12월 20일 확인한 전용 이미지 conversion-worker-258-13c31b88f54f의 digest 앞 12자리는 de092f88706d다. 초기 이관에서만 이 태그와 전체 digest 조합을 허용한다. 새 CI 후보에는 conversion-worker-sha-<7자리>와 게시 digest가 필요하다. 기존 API·워커 공동 후보는 새 규칙에서 거절되므로 전용 이미지로 다시 검사한다. 과거 비교용 코드 마운트는 배포에 포함하지 않는다.
