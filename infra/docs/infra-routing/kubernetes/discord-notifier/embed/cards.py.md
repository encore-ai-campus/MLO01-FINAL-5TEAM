# kubernetes/discord-notifier/embed/cards.py

| 항목 | 내용 |
|---|---|
| 경로 | [cards.py](../../../../../srcs/kubernetes/discord-notifier/embed/cards.py) |
| 시그니처 | `<module>` · `def clip(text, limit)` · `def card(title, body, color, test=...)` · `def payload(*cards)` · `def pc3(healthy, kst)` · `def is_test(labels)` · `def smoke(active)` · `def alert(event)` · `def worker_detail(active)` · `def describe(name, active, body)` · `def data_detail(labels, ann)` |
| 파라미터 | 경보 레이블과 주석, 파드·HPA·터널 정보 |
| 호출 | card, payload, clip |
| 기능 | 알림을 Discord Embed 형식으로 만든다. 경보 종류에 따라 실측값과 발동 조건을 표시한다. |
