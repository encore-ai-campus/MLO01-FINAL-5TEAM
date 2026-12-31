# kubernetes/ci-cd/frontend/price_contract.py

| 항목 | 내용 |
|---|---|
| 경로 | [price_contract.py](../../../../../srcs/kubernetes/ci-cd/frontend/price_contract.py) |
| 시그니처 | `def amount(value)` · `def price_pattern(price, *, historical=..., rate=...)` |
| 파라미터 | `value` · `price` · `historical` · `rate` |
| 호출 | `amount` · `choices.append` · `re.compile` |
| 기능 | Django와 브라우저가 함께 사용하는 정수 가격 정규식을 만든다. 일반 상품은 원화로, 과거 상품은 원래 달러 금액 또는 결제 환율로 환산한 원화로 검증한다. 천 단위 쉼표와 단위 주변 공백은 허용하고 금액 전체를 비교한다. |
