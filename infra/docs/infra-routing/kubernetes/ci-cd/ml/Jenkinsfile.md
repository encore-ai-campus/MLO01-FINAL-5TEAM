# ML 단독 검사 파이프라인

| 항목 | 내용 |
|---|---|
| 경로 | [Jenkinsfile](../../../../../srcs/kubernetes/ci-cd/ml/Jenkinsfile) |
| 시그니처 | `pipeline` · `stage/소스 및 설정 검사` · `stage/이미지 빌드 및 실행 검사` |
| 파라미터 | CI_REVISION, CI_TAG, .ci-source.tar |
| 호출 | dispatcher/plan-agent.yaml, config/check.sh airflow, ml/run-tests.sh, ml/ml-build-agent.yaml, dispatcher/build-image.sh ml |
| 기능 | 설정과 모델 테스트 통과 후 같은 커밋의 소스로 학습 이미지를 빌드하고 실행 검사한다. |
