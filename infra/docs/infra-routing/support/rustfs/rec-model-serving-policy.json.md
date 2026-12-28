# support/rustfs/rec-model-serving-policy.json

| 항목 | 내용 |
|---|---|
| 경로 | [rec-model-serving-policy.json](../../../../srcs/support/rustfs/rec-model-serving-policy.json) |
| 시그니처 | `json` · `policy/Allow` |
| 파라미터 | `Version` · `Statement` · `Sid` · `Effect` · `Action` · `Resource` · `Condition` |
| 호출 | `s3:ListBucket` · `s3:GetObject` |
| 기능 | rustfs에서 사용하는 rec-model-serving-policy.json 설정의 항목과 참조를 정의한다. |
