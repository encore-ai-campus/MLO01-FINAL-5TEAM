# ML 소스 검사

| 항목 | 내용 |
|---|---|
| 경로 | [run-tests.sh](../../../../../srcs/kubernetes/ci-cd/ml/run-tests.sh) |
| 시그니처 | `run-tests.sh` |
| 파라미터 | PWD, PYTHONPATH, OMP_NUM_THREADS, OPENBLAS_NUM_THREADS, ml/conversion_model/requirements-training.txt |
| 호출 | python3 -m venv, pip install, unittest |
| 기능 | 임시 환경에서 추천 순위·판정·학습과 구매 전환 입력·로지스틱 모델을 다섯 모듈로 검사한다. |
