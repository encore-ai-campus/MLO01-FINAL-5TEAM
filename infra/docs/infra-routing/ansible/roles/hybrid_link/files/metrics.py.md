# metrics.py

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/files/metrics.py](../../../../../../srcs/ansible/roles/hybrid_link/files/metrics.py) |
| 시그니처 | `def sources(values)`, `def permitted(address, allowed)`, `def tunnel_state()`, `def read_metrics()`, `class Relay(HTTPServer)`, `class Handler(BaseHTTPRequestHandler)`, `def Handler.log_message(self, format, *args)`, `def Handler.reply(self, status, body=b'', content_type='text/plain')`, `def Handler.discover(self, state)`, `def Handler.do_GET(self)`, `def main(bind, values)` |
| 파라미터 | hybrid_prometheus_sources, values, address, allowed, self, format, args, status, body, content_type, state, bind |
| 호출 | systemctl, ipaddress.IPv4Network, subprocess.run, http.client.HTTPConnection, Handler.discover, Handler.reply, read_metrics, permitted, sources, tunnel_state, Relay.serve_forever |
| 기능 | 사설 출발지만 허용하고 터널 상태에 따라 수집 목록과 루프백 지표를 제공한다. 정상 중지와 오류를 구분한다. |

<!-- routing-signature: def Handler.reply(self, status, body=..., content_type=...) -->
