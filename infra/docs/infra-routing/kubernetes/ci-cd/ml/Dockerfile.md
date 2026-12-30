# ML 학습 이미지 의존성

| 항목 | 내용 |
|---|---|
| 경로 | [Dockerfile](../../../../../srcs/kubernetes/ci-cd/ml/Dockerfile) |
| 시그니처 | `ARG` · `FROM` · `USER` · `RUN` |
| 파라미터 | ML_BASE_IMAGE, ml/conversion_model/requirements-training.txt, ml/requirements-trial-registry.txt |
| 호출 | $ML_BASE_IMAGE, pip install, pip check |
| 기능 | 원천 테이블 조회용 deltalake 1.7.0을 설치한다. 학습·실험 등록 라이브러리와 pandas, pyarrow를 설치하고 의존성 검사 후 ubuntu 사용자로 전환한다. |
