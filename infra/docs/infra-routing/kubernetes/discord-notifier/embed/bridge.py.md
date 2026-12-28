# kubernetes/discord-notifier/embed/bridge.py

| 항목 | 내용 |
|---|---|
| 경로 | [bridge.py](../../../../../srcs/kubernetes/discord-notifier/embed/bridge.py) |
| 시그니처 | `<module>` · `def init(db)` · `def _identity(event)` · `def _send_card(send, mid, message, closed)` · `def _skip(row, closed, stamp, body_hash)` · `def process(db, event, send)` · `def _restore(db, raw)` · `class Receiver` · `def Receiver.__init__(self, api)` · `def Receiver.flush(self)` · `def Receiver.handle(self, event, send)` · `def discord(mid, message)` · `def deliver(base, mid, message)` · `class Handler(BaseHTTPRequestHandler)` · `def Handler.setup(self)` · `def Handler.log_message(self, *args)` · `def Handler.do_GET(self)` · `def Handler.do_POST(self)` |
| 파라미터 | Alertmanager 그룹, 상태, 수신한 경보 목록, 메시지 번호 |
| 호출 | cards.alert, state.ConfigMap, sqlite3, Discord 웹훅 |
| 기능 | 같은 그룹의 중복 전송을 건너뛰고 내용 변경이나 해제 시 기존 메시지를 수정한다. |
