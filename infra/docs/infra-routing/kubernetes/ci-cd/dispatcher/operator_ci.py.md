# Spark Operator 검증과 이미지 후보

| 항목 | 내용 |
|---|---|
| 경로 | [operator_ci.py](../../../../../srcs/kubernetes/ci-cd/dispatcher/operator_ci.py) |
| 시그니처 | `def selected(plan)` · `def manifest(stage, root)` · `def inputs(root)` · `def verify(plan, root=K8S)` · `def release(checked, candidate, commit, digest, root=K8S)` · `def main(action, commit)` |
| 파라미터 | 변경 계획, SparkApplication 두 개, 커밋, spark-stream 게시 digest |
| 호출 | 계획 단계의 verify와 게시 결과 수집 단계의 collect에서 호출한다. |
| 기능 | Operator 전용 검사를 실행하고 명세 해시와 이미지 버전을 대조해 이미지 교체용 JSON 패치를 만든다. |
