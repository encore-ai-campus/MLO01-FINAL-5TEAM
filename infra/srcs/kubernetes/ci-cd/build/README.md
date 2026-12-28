# 서비스별 로컬 이미지 빌드

저장소 루트에서 실행한다. Git, Python 3.12, `dispatcher/requirements.txt`의 PyYAML, POSIX 셸,
Docker Buildx Bake가 필요하다. Windows에서는 Git Bash와 Docker Desktop의 Linux 엔진을 사용한다.
실행 전에 `docker context show`로 로컬 엔진을 선택했는지 확인한다.

## 변경된 서비스만 빌드

```sh
python infra/srcs/kubernetes/ci-cd/build/build_selected.py --base HEAD^
python infra/srcs/kubernetes/ci-cd/build/build_selected.py --base HEAD^ --build
```

위 예시는 바로 전 커밋과 현재 HEAD의 차이를 사용한다. Jenkins에서 여러 커밋을 한 번에 처리할 때는
`HEAD^` 자리에 직전 CI 성공 SHA를 넣는다. 첫 번째 명령은 Buildx가 해석한 대상과 태그만 출력한다.
두 번째 명령은 해당 이미지와 의존 단계를 빌드하고 로컬 Docker에 적재한다. 변경이 없거나 문서,
설정, 테스트만 변경된 경우에는 Docker를 호출하지 않는다. 비교 기준이 없거나 미분류 경로가 있으면
전체 계획을 미리 볼 수 있고 선택 빌드는 중단된다. 작업 트리에 변경이 있거나 HEAD가 달라졌을 때도
선택 빌드를 중단한다. 이 검사는 Git에서 무시한 파일까지 검사하지 않으므로 CI는 깨끗한 체크아웃을 사용한다.

## 같은 커밋에서 특정 이미지만 확인

```sh
sh infra/srcs/kubernetes/ci-cd/build/build.sh print "$(git rev-parse HEAD)" frontend backend
sh infra/srcs/kubernetes/ci-cd/build/build.sh build "$(git rev-parse HEAD)" frontend backend
```

`build.sh`는 Git이 없는 Docker 에이전트에서도 동작한다. 호출자가 검사한 커밋을 체크아웃하고
40자리 SHA를 넘긴다. 직접 실행하면 작업 트리의 내용이 빌드된다. 로컬 시험 전용 태그와
`org.opencontainers.image.revision` 라벨에는 전달받은 SHA가 들어간다. 기본 저장소 이름은
`team5-ci-local`이며 병렬 작업 시 `CI_IMAGE_REPO`로 작업별 로컬 이름을 지정한다.
이미지 태그는 `<역할>-sha-<앞 7자리>`이고 Airflow가 사용하는 ML 학습 이미지에만 전체 SHA를 쓴다.

| 빌드 대상 | 역할 | 빌드 입력 및 사용처 |
|---|---|---|
| `frontend` | `web` | Django, 정적 파일, 장바구니 워커 |
| `backend` | `api` | 추천 API. 현재 피처와 추천 모듈을 별도 컨텍스트로 전달 |
| conversion-worker | conversion-worker | 구매 전환 요청 소비 전용. Dockerfile.worker에 고정한 Kafka 클라이언트와 단일 실행 파일을 사용 |
| `redis-consumer` | `data06` | 공통 데이터 처리 코드, 재생기, 탐색 집계기, Redis 소비 지연 수집기 |
| `spark` | `spark-stream` | data06 공통 단계와 같은 커넥터를 쓰는 행동 판정, Delta 적재 |
| `day-close` | `daily-batch` | 같은 소스에서 만든 Spark 이미지와 일 배치 코드 |
| `spark-decision` | `spark-decision` | 11월 재현 전용. 지정된 베이스 digest와 패치, 체크섬 유지 |
| `ml` | `ml-train` | 학습 마감 입력 확인, 재학습 요청, 모델 학습 코드와 의존성 |
| `airflow-task` | `airflow-task` | 날짜 경계 확인, 일 배치 요청, 품질 결과 확인과 재생 재개 |
| `airflow` | `airflow-control` | 공통 Airflow 런타임 위에 Kubernetes 실행기, DAG 구성과 품질 검사에 필요한 파일만 추가 |
| `mlflow` | `mlflow` | MLflow 서버 |

Spark의 테이블 경로는 `data06/delta_paths.py`에서 처리한다. 기존 `table-paths.patch`를 다시 적용하지 않는다.
API의 `team_model`은 기존 Git 커밋을 유지한다. 통합 CI는 게시 전에 [학습 모델을 API 이미지에서 읽고 예측 결과를 대조한다](../dispatcher/README.md#api와-학습-모델-호환성). 11월 재현 이미지는 비공개 베이스를 읽을 수 있어야 한다.
학습과 Airflow가 공유하는 품질 검사 파일은 `ml/retraining/parquet_quality.py`의
`CHECKER_FILES`를 따른다. 두 이미지의 빌드에서 각각 해시 계산을 확인한다. 실제 비밀 값과 운영 설정은 빌드 인수에 넣지 않는다.

## 검증과 게시 경계

```sh
python -m unittest discover -s infra/srcs/kubernetes/ci-cd/build/tests
python -m unittest discover -s infra/srcs/kubernetes/ci-cd/dispatcher/tests
python -m unittest discover -s infra/srcs/kubernetes/ci-cd/config/tests
```

빌드 테스트의 Bake 검사는 Docker CLI가 설치돼 있어야 실행된다. 새 이미지가 생기면
[변경 감지 규칙](../dispatcher/services.yaml), [빌드 정의](docker-bake.hcl), [대상 목록](build.sh)의
이름을 맞춘다. 공통 단계와 의존 관계가 바뀔 때는 파생 이미지의 선택 테스트도 갱신한다.

[통합 Jenkins 잡](../dispatcher/Jenkinsfile)은 같은 빌드 명령을 사용한다. 웹은 브라우저에서 확인한 컨테이너의 이미지 ID를, API는 HTTP 검사를 통과한 이미지 ID를 게시용으로 태그한다. 다른 8종도 빌드한 이미지에서 [실행 검사](../dispatcher/smoke.sh)를 거친다. 이 디렉터리의 빌드 명령은 이미지 게시와 배포를 수행하지 않는다. 두 수집기의 배포 설정은 별도 작업이다.
