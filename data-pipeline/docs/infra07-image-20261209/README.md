# 파이프라인 이미지와 재생 제어 검증 (2026-12-09)

인프라-07의 이미지 파일 누락과 PM03 재생 제어 준비분을 반영했다. 수정 범위는 data-pipeline이다.

## 코드 변경

- Dockerfile에 delta_paths.py와 재생 원격 제어 모듈을 포함한다.
- pause/resume 요청은 실행별 Redis 큐로 처리하며 같은 요청은 중복 적용하지 않는다. 재생기는 --operator-control로 활성화한다. 일 경계 재개 신호(--remote-control)와 구분한다.
- 시작 스크립트에서 원격 제어 활성화와 --start/--end 구간을 설정할 수 있다.
- libs/는 그대로 포함하며 Python 의존성은 requirements-runtime.txt로 고정한다.
- 기존 인프라 이미지와 같은 Delta 4.4.1, Kafka 커넥터 4.2.0, Hadoop AWS 3.5.0, AWS SDK 2.35.4 조합을 빌드 때 넣는다.
- Bash 파일은 LF 줄바꿈·실행 권한을 적용한다. 전용 dockerignore로 데이터·비밀 설정·Git 이력을 컨텍스트에서 제외한다.

## 검증

- 최신 dev cfec958 기준 실제 linux/amd64 이미지 빌드 성공.
- 단위 시험 50개 중 44개 통과, Windows POSIX Bash 시험 6개 제외.
- 이미지 내부는 --network none 및 소스 마운트 없이 검증했다.
- 모듈 20개 import, Python 의존성 버전, 시작 스크립트 3개 문법·실제 시작 인자, Parquet 2행 읽기/쓰기를 확인했다.
- Spark 4.2.0/Java 21, UTC 및 Delta·Kafka·S3A Java 클래스를 확인하고 임시 로컬 Delta 2행 저장·읽기·버전 0을 검증했다.
- VM 배포 준비 코드와 이미지의 Python 파일 38개 SHA-256이 일치했다.
- 실제 Kafka·Redis·RustFS 연결/부하 시험은 이미지 오프라인 검증 범위에 포함되지 않는다.

## 재현

저장소 루트에서 실행한다.

```bash
docker build -f data-pipeline/data06/Dockerfile -t team5/data-pipeline:infra07-check-20261209 .
docker run --rm --network none --memory 1g --cpus 1 team5/data-pipeline:infra07-check-20261209 python3 /opt/data06/verify_image_runtime.py
docker run --rm --network none --memory 2g --cpus 2 -e SPARK_LOCAL_IP=127.0.0.1 team5/data-pipeline:infra07-check-20261209 /opt/spark/bin/spark-submit --master 'local[1]' --driver-memory 768m --conf spark.ui.enabled=false /opt/data06/verify_image_runtime.py --spark-delta
```

원격 제어 사용 예시(실제 운영 명령이므로 이 검증에서는 실행하지 않음):

```bash
python3 -m reco.replay_control --run-id <run-id> --command pause --request-id <unique-request-id>
python3 -m reco.replay_control --run-id <run-id> --command resume --request-id <another-request-id>
```

이 변경은 실제 재생을 시작하거나 실행 중인 배포를 바꾸지 않는다. VM에는 커밋별 소스 묶음을 따로 보관하고 기존 실행·설정·저장 경로를 유지한다. 레지스트리 게시와 공용 이미지 교체는 별도 작업이다.
