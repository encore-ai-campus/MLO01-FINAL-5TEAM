"""Loopback-only LOUPANG preview. Never serve the workspace or backend source."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
import re
import threading
import time
from urllib.parse import urlsplit
from shopping import Conversation, HERE, ITEMS, reply, OUT, BY_ID, snapshot

PORT=int(os.getenv("SHOP_CHAT_PORT","18324"))
CATALOG=("const catalog="+json.dumps([{k:v for k,v in p.items() if k not in ("tags","amount")}
                                      for p in ITEMS],ensure_ascii=False)+";").encode()
SESSIONS={}
LOCK=threading.Lock()
IDS={p["id"] for p in ITEMS}
STATIC={"index.html","catalog.js","app.js","style.css","logo.png","chat.js","chat.css"}

class Handler(BaseHTTPRequestHandler):
    def send(self, body, mime="application/json", status=200):
        data=body if isinstance(body,bytes) else json.dumps(body,ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type",mime+"; charset=utf-8" if mime.startswith("text") else mime)
        self.send_header("Content-Length",str(len(data)))
        self.send_header("Cache-Control","private,max-age=86400" if mime=="image/png" else "no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Content-Security-Policy","default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self,*args):
        pass

    def do_GET(self):
        name=urlsplit(self.path).path[1:] or "index.html"
        if name=="catalog.js":
            return self.send(CATALOG,"application/javascript")
        if name in STATIC:
            path=HERE/name
        elif (m:=re.fullmatch(r"products/(\d+)\.png",name)) and m[1] in IDS:
            path=OUT/"loupang-studio"/name
        else:
            return self.send({},status=404)
        if not path.is_file():
            return self.send({},status=404)
        self.send(path.read_bytes(),mimetypes.guess_type(name)[0])

    def do_POST(self):
        host=self.headers.get("Host")
        if host not in {f"127.0.0.1:{PORT}",f"localhost:{PORT}"} or self.headers.get("Origin")!="http://"+host:
            return self.send({},status=403)
        if self.path!="/api/chat" or self.headers.get_content_type()!="application/json":
            return self.send({},status=400)
        try:
            size=int(self.headers["Content-Length"])
            if not 0<size<=4096:
                raise ValueError()
            body=json.loads(self.rfile.read(size))
            key=body["session"]
            if not re.fullmatch("[a-f0-9-]{36}",key) or not isinstance(body.get("question"),str):
                raise ValueError()
        except (ValueError,TypeError,KeyError):
            return self.send({},status=400)
        now=time.monotonic()
        with LOCK:
            for k in list(SESSIONS):
                if now-SESSIONS[k][0]>1800:
                    del SESSIONS[k]
            if body.get("reset") is True:
                SESSIONS.pop(key,None)
                return self.send({"reset":True})
            if key not in SESSIONS:
                SESSIONS[key]=[now,Conversation(),threading.Lock()]
            record=SESSIONS[key]
            record[0]=now
        if not record[2].acquire(False):
            return self.send({"message":"이전 질문 처리 중이에요."},status=409)
        try:
            if isinstance(body.get("view"),str) and body["view"] in IDS:
                record[1].viewed=snapshot(BY_ID[body["view"]])
                result={"view":True}
            else:
                result=reply(record[1],body["question"])
        except ValueError as e:
            result={"message":str(e),"ids":[],"labels":[],"mode":"clarify"}
        finally:
            record[2].release()
        self.send(result)

if __name__=="__main__":
    from resources323 import vectors
    vectors()
    ThreadingHTTPServer(("127.0.0.1",PORT),Handler).serve_forever()
