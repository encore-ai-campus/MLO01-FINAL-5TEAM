"""Local-only TCP switch for opt-in PostgreSQL failover integration tests."""
import select
import socket
import socketserver
from threading import Lock, Thread


class SwitchingProxy:
    def __init__(self, host, port=5432):
        self.backend = (host, port)
        self.lock = Lock()
        self.sockets = set()
        self.accepted = []
        owner = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                client = self.request
                upstream = None
                try:
                    with owner.lock:
                        backend = owner.backend
                    upstream = socket.create_connection(backend, timeout=1)
                    client.settimeout(1)
                    with owner.lock:
                        owner.sockets.update((client, upstream))
                        owner.accepted.append(backend)
                    while True:
                        readable, _, _ = select.select((client, upstream), (), (), 0.2)
                        for source in readable:
                            data = source.recv(65536)
                            if not data:
                                return
                            target = upstream if source is client else client
                            target.sendall(data)
                except (OSError, ValueError):
                    pass
                finally:
                    with owner.lock:
                        owner.sockets.discard(client)
                        owner.sockets.discard(upstream)
                    owner.close_socket(client)
                    owner.close_socket(upstream)

        class Server(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True
            block_on_close = False

        self.server = Server(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = Thread(target=self.server.serve_forever,
                             kwargs={"poll_interval": 0.05}, daemon=True)

    @staticmethod
    def close_socket(sock):
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        sock.close()

    def disconnect(self):
        with self.lock:
            sockets = tuple(self.sockets)
            self.sockets.clear()
        for sock in sockets:
            self.close_socket(sock)

    def switch(self, host, port=5432):
        with self.lock:
            self.backend = (host, port)
        self.disconnect()

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.server.shutdown()
        self.disconnect()
        self.server.server_close()
        self.thread.join(2)
