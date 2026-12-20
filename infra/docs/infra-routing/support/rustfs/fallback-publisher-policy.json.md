# support/rustfs/fallback-publisher-policy.json

| 항목 | 내용 |
|---|---|
| 경로 | [fallback-publisher-policy.json](../../../../srcs/support/rustfs/fallback-publisher-policy.json) |
| 시그니처 | `json` · `policy/Allow` |
| 파라미터 | `Version` · `Statement` · `Sid` · `Effect` · `Action` · `Resource` · `Condition` |
| 호출 | `s3:ListBucket` · `s3:GetObject` · `s3:PutObject` |
| 기능 | rustfs에서 사용하는 fallback-publisher-policy.json 설정의 항목과 참조를 정의한다. |
