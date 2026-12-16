# 4주 데이터 01 — 리허설 대체 목록 게시 배치

공용 정제 Delta의 고정 버전과 공용 10월 입력으로 최근 7일 인기 목록을 생성·게시하는 **별도 배치 실행**을 준비한다. 기본 명령은 미리보기/검사이며, 실제 경계 처리 완료 영수증과 명시적 실행 옵션이 있어야 게시한다. 기존 스트리밍 Deployment와 웹·ML·Airflow·infra 소스는 변경하지 않는다.

## 실행 파일

| 저장소 파일 | VM에서 사용하는 위치 |
|---|---|
| `data09/publication_batch/batch_runner.py` | `/state/batch/data01-publisher-20261209/batch_runner.py` |
| `data09/publication_batch/start_publication.py` | `.228:/home/control-plane/pipeline-releases/data01-publisher-20261209/start_publication.py` |
| `data09/fallback_popularity.py` | `/state/batch/data01-publisher-20261209/code/fallback_popularity.py` |
| `data09/publish_fallback_popularity.py` (기존·변경 없음) | 같은 `code/` 아래 |
| `publication_batch/requirements-publish.lock.txt` | 해당 릴리스의 `vendor/` 전용 라이브러리 고정값 |

위 경로는 이번 리허설용 준비 경로다. 배치 실행은 `local[1]`, 드라이버 1GiB, 컨테이너 CPU 상한 1·메모리 상한 2304Mi로 검사했다. 라이브러리는 격리된 `vendor/`에 두고 이미지의 기존 PYTHONPATH를 보존한다. 공용 이미지에 pip install하지 않는다. 전체 집계의 시간·최대 메모리를 이 소량 검사 값으로 추정하지 않는다.

## 입력과 인증

- 공용 10월 전체: `/state/batch/data01-publisher-20261209/inputs/2019-Oct.parquet`, 42,448,764행, 1,457,943,169바이트.
- SHA-256: `661b839041abcbd79f2b152db5ccbbf23e6bd826e20f036b1cfb0809b8aa4b09` (공용 Parquet 변환 검증 기록과 일치).
- 정제 입력: 경계 처리 완료를 확인한 실제 Delta URI와 정수 버전을 영수증에 고정한다. 현재 최신 버전을 임의로 쓰지 않는다.
- `fallback_popularity.build()`는 `replay_run_id` 열이 있으면 요청 실행만 집계한다. 새 게시 배치는 `strict_run_scope=True`로 호출하여 실행 열 누락도 거부한다. 명시적으로 분리해 만든 구형 단일 실행 검증 입력은 기본 strict=False 호출로 계속 사용할 수 있다.
- 인증: 기존 Kubernetes `default/delta-rustfs-credentials`의 `/etc/delta-credentials/rustfs-spark.jceks`; Hadoop 설정 `/opt/hadoop/conf/core-site.xml`. 인증값은 메모리에서만 boto3로 전달한다. 키·비밀번호를 보고서·저장소에 넣지 않는다.
- 게시 버킷/접두사: `team5-shop-test/fallback/rehearsal-20261210/`. 계정의 실제 IAM 표시명은 Secret 발급 기록을 가진 인프라 담당 확인 사항이다. 이 인증으로 지정 경로 쓰기·읽기와 API 두 파드의 읽기·체크섬 일치를 확인했다.
- 준비 Job의 서비스 계정은 `delta-driver`다. Kubernetes 서비스 계정 이름이 RustFS IAM 계정 이름이라는 뜻은 아니다.

## 최신 07번 경계와의 연결

재생은 계속 진행한다. 경계 원장의 원본 토픽 파티션별 `next_offset_exclusive`까지 판정·Redis·Delta가 처리했는지 확인하고, 그 경계와 연결된 Delta 버전을 고정한다. `boundary-receipt.example.json`의 빈 항목을 **실제 관측 결과**로 채운다. 실행 ID·경계 시각·Delta 버전 불일치, 빈 위치, 어느 소비자의 미도달 위치도 게시 실행 전에 거부한다. 영수증을 읽는 것은 실제 위치를 자동 측정하는 작업의 대체가 아니다.

첫 하루는 2019-11-02T00:00:00Z이며 최근 7일 [10/26 00:00, 11/2 00:00) 구매를 10월 원본과 해당 실행의 정제 입력으로 계산한다. 첫 하루 미도달이면 기존 base를 유지한다. 목록·SHA-256·manifest를 기존 게시기로 순서대로 게시하고, 실패하면 같은 staged 파일과 판본으로 재시도한다. 재생 재개를 배치 성공에 묶지 않는다.

## 실제 실행 — 컨트롤 플레인 .228

```bash
# 기본은 Job 설정 미리보기만; 실제 경계 영수증을 전달한다.
python3 /home/control-plane/pipeline-releases/data01-publisher-20261209/start_publication.py \
  --receipt /절대경로/실제_경계영수증.json

# 실제 처리 완료 후에만: 별도 생성·게시 Job 시작
python3 /home/control-plane/pipeline-releases/data01-publisher-20261209/start_publication.py \
  --receipt /절대경로/실제_경계영수증.json --start

kubectl -n default logs -f job/data01-publish-20191102-a1
```

재시도는 동일 영수증으로 `--attempt 2`를 지정한다. staged 파일이 있으면 입력 영수증과 체크섬을 대조하여 같은 바이트를 재사용한다. 이번 실행 명령은 `rehearsal-20261210` 범위로 제한한다. 실행 ID가 달라지면 게시 경로·API 읽기 권한과 명령 설정을 먼저 확인해야 한다.

VM 준비 시 사용한 `publisher-check-r2.job.json` 템플릿은 별도 준비 환경에 저장되어 있다. 재배포 시 기존 delta-loader의 Secret/Hadoop 설정/PVC 참조를 **새 배치 Job에만** 연결하고, 위 코드 파일 배치와 라이브러리 고정값을 재현한다. 이 PR은 infra YAML이나 자동 Airflow DAG 배포를 제공하지 않는다.

## 검증과 남은 일

Spark 없는 로컬:

```bash
cd data-pipeline
python -m unittest tests.test_publication_batch -v
```

11개 시험은 경계 위치·실행·버전 검사, 미리보기의 무실행, 실제 실행 전 영수증 누락 차단을 확인한다. VM 증빙은 `verification/`에 별도 기록한다. 원본 전체 행 수/체크섬 확인과 소량 순위 생성 시험을 실제 하루 전체 집계 완료로 해석하지 않는다.

리허설에서 남은 것은 실제 경계 영수증·Delta 버전 확정, 공식 실행 목록 게시 및 manifest·목록·체크섬 확인, **API가 실제 선택한 실행 ID·판본·시각** 확인과 종단 부하 측정이다. 공식 목록 게시·전체 11월 재생·Airflow 자동 호출 연결은 이번 검증에서 실행하지 않았다. 이 문서는 Plane 답글을 대신 게시하지 않는다.

최종 검증: 로컬 11개 통과. VM Job `data01-publisher-check-r3` 성공(2026-12-09 15:48:54~15:49:51 KST). 10월 원본 전체 행 수·체크섬, 다른 실행/미래 구매 제외, 구형 단일 실행 입력 호환과 엄격 모드의 실행 열 누락 차단을 확인했다. 저장소 반영 대상 런타임 파일 4개의 VM 체크섬이 일치하고 기존 스트리밍 Deployment 4개의 generation·Ready 상태가 유지됐다.
