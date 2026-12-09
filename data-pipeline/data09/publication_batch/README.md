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

- 단위 시험 19개 통과: 경계·버전·실행 불일치 차단, 각 소비자 미처리 차단, 설정값 반영, 실행별 파일 분리, 변경된 입력으로 미리보기 덮어쓰기 차단, 반복 미리보기 동일.
- 다른 실행 ID nov-full-preview-20261212로 launcher와 runner의 실제 CLI 미리보기 통과.
- 기존 Linux 이미지에서 --network none으로 같은 두 CLI를 실행해 POSIX 경로 적용 확인.
- 단위 시험과 미리보기는 합성 확인서·시험 템플릿을 사용했다. 실제 Delta 경계 도달이나 게시 권한을 검증한 결과는 아니다.
- 실제 재생 0회, 게시 0회, Kubernetes Job 생성 0회. 운영 DB·실행 중인 배포 설정 변경 없음.

## 남은 완료 기준

- 긴 재생 실행 ID 확정 후 조성현 담당과 해당 fallback/<실행 ID>/ 게시·API 읽기 권한 확인.
- 준비한 코드·라이브러리·Job 템플릿을 실제 배치 실행 환경에 반영.
- 12/11 시험에서 Airflow가 실제 경계마다 자동 호출·게시하고 경계별 처리·게시 시각을 기록하는지 확인.
- 11월 전체 재생은 PM 일정과 별도 승인 전 시작하지 않는다.
