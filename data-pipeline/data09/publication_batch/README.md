# 데이터 02: 실행별 대체 목록 게시 설정

2026-12-09 로컬 수정·미리보기 검증 결과. 실제 재생·게시·공용 배포 변경은 수행하지 않았다.

## 바뀐 내용

리허설 실행 ID 제한을 없애고 명령행 또는 환경변수로 실행을 선택한다. 경계 확인서의 실행 ID와 설정이 다르면 계속 거부한다. Job 이름에는 실행 ID 해시가 들어가고, 확인서와 staged 목록도 실행별로 분리한다. 기존 실행의 파일을 다른 실행이 덮어쓰지 않는다.

| 명령행 | 환경변수 | 용도 |
| --- | --- | --- |
| --run-id | DATA_PUBLICATION_RUN_ID (또는 RUN_ID) | 필수 실행 ID |
| --release-dir | DATA_PUBLICATION_RELEASE_DIR | 컨트롤 플레인 템플릿·미리보기 폴더. 기본은 스크립트 폴더 |
| --work-root | DATA_PUBLICATION_WORK_ROOT | 컨테이너 작업 폴더. launcher 기본은 /state/batch/<실행 ID> |
| --october-path | DATA_PUBLICATION_OCTOBER_PATH | 재사용할 공용 10월 Parquet 경로 |
| --template | DATA_PUBLICATION_JOB_TEMPLATE | 배치 Job 템플릿 경로 |
| --output-dir | DATA_PUBLICATION_OUTPUT_DIR | 미리보기 Job 파일 저장 폴더 |

명령행이 환경변수보다 우선한다. runner 자체의 work-root 기본은 스크립트 폴더이며 launcher는 명시적으로 넘긴다.

실행 ID는 재생 쪽과 같은 `[a-z0-9-]+`, 1~63자로 제한하고 `current`는 예약값으로 거부한다. 대문자·점·밑줄은 사용할 수 없다.

## 긴 재생용 배치 배치·실행 순서

`start_publication.py`와 `batch_runner.py`는 **같은 릴리스의 파일을 같은 폴더에 함께 올린다**. 예전 실행기와 새 배치, 새 실행기와 예전 배치를 섞지 않는다. 새 실행기는 `--work-root`를 넘기므로 예전 배치와 호환되지 않는다.

1. 컨트롤 플레인의 새 릴리스 폴더에 두 Python 파일과 승인된 배치 Job 템플릿을 함께 준비한다. 실행 중인 리허설 폴더는 덮어쓰지 않는다.
2. 배치 Job이 읽는 PVC의 새 작업 폴더에도 **같은 릴리스의 두 Python 파일**을 함께 올린다. 그 폴더 아래 `vendor/`, `code/` 라이브러리 묶음을 준비하고 Job의 PVC 마운트로 읽히는지 확인한다. 두 위치의 Python 파일 SHA-256을 대조한다.
3. 공용 10월 Parquet은 기존 파일을 `--october-path`로 참조할 수 있다. 실행 ID별 S3 게시·API 읽기 권한은 별도로 확인한다.
4. 해당 실행·경계의 실제 처리 위치와 Delta 버전이 확정된 확인서로 아래 미리보기를 실행한다. 합성 시험 확인서는 실제 게시에 사용하지 않는다.

```bash
RUN_ID=nov-full-20261212
RELEASE_DIR=/home/control-plane/pipeline-releases/publication-long-run
WORK_ROOT=/state/batch/nov-full-20261212
RECEIPT=/path/to/verified-boundary-receipt.json

python3 "$RELEASE_DIR/start_publication.py" \
  --run-id "$RUN_ID" --release-dir "$RELEASE_DIR" \
  --work-root "$WORK_ROOT" \
  --october-path /state/batch/data01-publisher-20261209/inputs/2019-Oct.parquet \
  --receipt "$RECEIPT"
```

출력의 실행 ID, 작업 폴더, Job 이름, 확인서 경로가 해당 실행을 가리키는지 확인한다. 이후 승인된 실제 게시 때만 **같은 명령에 `--start`를 추가**한다. 이 명령은 게시 배치 Job만 만들며 재생기를 시작하거나 재개하지 않는다. 동일 실행·경계의 게시 시도는 동시에 두 개를 실행하지 않는다.

기존 리허설용 명령과 작업 폴더는 그대로 둔다. 새 코드의 실행 ID는 필수이고, 기본 작업 폴더는 `/state/batch/<실행 ID>`, 확인서는 `<작업 폴더>/receipts/<실행 ID>/<경계 날짜>.json`, Job 이름은 `fallback-<축약 ID>-<ID 해시>-<경계 날짜>-a<시도>`다.

## 생성 중 중단과 재시도

`popular.json`, `popular.json.sha256`, `input-receipt.json` 세 파일이 모두 존재하고 입력·해시·실행·경계가 일치할 때만 재사용한다. 일부 파일만 남아 있으면 같은 확인서의 고정 Delta 버전으로 재생성한다. 완성된 파일은 임시 파일에서 원자적으로 교체하며 입력 확인서를 마지막에 설치한다. 프로세스가 중간 종료돼도 다음 시도에서 파일을 수동 삭제할 필요가 없다.

이미 저장된 입력 확인서와 다른 실행·경계·버전으로 바뀌면 거부한다. 세 파일이 모두 있지만 체크섬이나 입력이 깨졌다면 게시하지 않고 오류로 남긴다. 이 복구는 로컬 생성 파일의 복구이며 S3 게시 재시도는 기존 게시기의 같은 판본·불변 객체 검사로 처리한다.

## 미리보기 실행 방법

아래는 형식 예시다. 실제로 완료한 경계의 확인서가 필요하다. 동봉한 preview-receipt.json은 시험용 합성 확인서이므로 운영 실행에 사용하지 않는다.

```bash
export DATA_PUBLICATION_RUN_ID=nov-full-preview-20261212
export DATA_PUBLICATION_RELEASE_DIR=/home/control-plane/pipeline-releases/publication-preview
export DATA_PUBLICATION_WORK_ROOT=/state/batch/nov-full-preview-20261212
export DATA_PUBLICATION_OCTOBER_PATH=/state/batch/data01-publisher-20261209/inputs/2019-Oct.parquet
python3 start_publication.py --receipt /path/to/actual-boundary-receipt.json
```

--start를 붙이지 않으면 Job JSON만 만들며 kubectl·Kafka·S3를 호출하지 않는다. --start는 확인서를 복사하고 Job을 생성하므로 이번 검증에서는 사용하지 않았다.

runner의 --preview도 Spark·Delta·S3 없이 확인서 형식과 계획 경로만 검증한다.

```bash
python3 batch_runner.py --preview --run-id nov-full-preview-20261212   --work-root /state/batch/nov-full-preview-20261212   --october-path /shared/2019-Oct.parquet   --cutoff 2019-11-02T00:00:00Z --delta-version 7   --boundary-receipt preview-receipt.json
```

실제 실행 전에는 컨테이너 작업 폴더에 batch_runner.py, vendor/, code/를 준비하고 PVC 마운트가 이 경로를 노출하는지 확인해야 한다. 초기 리허설 폴더나 실행 중인 작업을 바꾸지 않았다. 기존 10월 Parquet의 SHA-256·행 수 검사와 실행·경계·Delta 버전·각 소비자의 처리 위치 검사는 유지했다.

## 검증 결과

- 단위 시험 28개 통과: 기존 경계·설정 검사에 실행 ID 거부 사례, 63자 허용, 부분 파일 조합 7가지 복구, 세 지점의 실제 프로세스 종료·재시도, 완성 파일 재사용, 입력 변경·손상 차단을 포함한다.
- 다른 실행 ID nov-full-preview-20261212로 launcher와 runner의 실제 CLI 미리보기 통과.
- 기존 Linux 이미지에서 --network none으로 같은 두 CLI를 실행해 POSIX 경로 적용 확인.
- 단위 시험과 미리보기는 합성 확인서·시험 템플릿을 사용했다. 실제 Delta 경계 도달이나 게시 권한을 검증한 결과는 아니다.
- 실제 재생 0회, 게시 0회, Kubernetes Job 생성 0회. 운영 DB·실행 중인 배포 설정 변경 없음.

## 남은 완료 기준

- 긴 재생 실행 ID 확정 후 조성현 담당과 해당 fallback/<실행 ID>/ 게시·API 읽기 권한 확인.
- 준비한 코드·라이브러리·Job 템플릿을 실제 배치 실행 환경에 반영.
- 12/11 시험에서 Airflow가 실제 경계마다 자동 호출·게시하고 경계별 처리·게시 시각을 기록하는지 확인.
- 11월 전체 재생은 PM 일정과 별도 승인 전 시작하지 않는다.
