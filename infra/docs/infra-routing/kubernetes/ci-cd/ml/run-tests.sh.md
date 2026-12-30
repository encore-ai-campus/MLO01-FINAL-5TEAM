# ML 소스 검사

| 항목 | 내용 |
|---|---|
| 경로 | [run-tests.sh](../../../../../srcs/kubernetes/ci-cd/ml/run-tests.sh) |
| 시그니처 | `run-tests.sh [--airflow-only]` |
| 파라미터 | --airflow-only, PWD, PYTHONPATH, OMP_NUM_THREADS, OPENBLAS_NUM_THREADS, AWS_EC2_METADATA_DISABLED, ml/conversion_model/requirements-training.txt, ml/requirements-trial-registry.txt |
| 호출 | mktemp, trap, rm, python3 -m venv, pip install, unittest.defaultTestLoader.loadTestsFromName, unittest.TextTestRunner |
| 기능 | 로컬 Delta 기반 월말 분리 게시 시험을 실행한다. Delta 버전 고정과 수집·게시 재실행을 검증한다. 전체 ML 검사에서 #329 형식 시험과 재학습 경계·원천 단위 시험을 먼저 실행한다. --airflow-only는 기존 범위를 유지한다. 재생 자동화·일 배치·VM·재학습 요청·버전 인증을 검사한다. 기본 모드에서는 추천·평가·구매 전환·재학습도 검사한다. DB 생성·삭제가 필요한 PostgreSQL 관계 가져오기는 별도로 실행한다. 빈 그룹·빈 모듈·건너뛰기·실패를 차단한다. |
