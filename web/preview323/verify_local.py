import os
os.environ["SHOP_CHAT_PORT"]="18326"
os.environ["CHAT_ENDPOINT"]=""
os.environ.pop("CHAT_API_KEY",None)
import json
import threading
import time
import subprocess
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
import server
import reason_route
from shopping import Conversation, reply, AUDIT, AT, snapshot, BY_ID, MODEL, CHECKS, parse_provider
from search323 import local, ordered, reference
from resources323 import ITEMS, DAY


class Fake(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def do_POST(self):
        req=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        seen.append(req)
        kind=req["response_format"]["json_schema"]["name"]
        payload=json.loads(req["messages"][-1]["content"])
        if self.path=="/slow" or (self.path=="/slow-explanation" and kind=="explanation"):
            time.sleep(5.5)
        if kind=="interpretation":
            message=local("가방",False)
            if self.path=="/broken":
                message["intent"]="bad"
        else:
            if self.path=="/explain-fail":
                self.send_error(503)
                return
            reasons=[dict(product_id=p["product_id"],evidence_id=p["facts"][0]["evidence_id"],
                          text="가격은 {값}달러예요." if self.path!="/lie" else "무조건 999달러예요.")
                     for p in payload["evidence"]["products"]]
            message=dict(schema_version="explanation.v1",intro="가방 상품이에요.",reasons=reasons)
        content=json.dumps(message)
        if self.path=="/duplicate":
            content='{"intent":"filter",'+content[1:]
        if self.path=="/bad-unicode":
            message["changes"][0]["value"]="\\ud800".encode().decode("unicode_escape")
            content=json.dumps(message)
        if self.path=="/deep":
            content="["*1200+"]"*1200
        if self.path=="/private-intro" and kind=="explanation":
            content=json.dumps(dict(message,intro="test@example.com"))
        data=json.dumps({"choices":[{"message":{"content":content}}]}).encode()
        try:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(data)
        except OSError:
            pass


def start(handler,port=0):
    srv=ThreadingHTTPServer(("127.0.0.1",port),handler)
    threading.Thread(target=srv.serve_forever,daemon=True).start()
    return srv


def checks():
    chat=Conversation()
    assert reply(chat,"그중에 싼 순")["mode"]=="clarify"
    r=reply(chat,"여행 추천")
    assert list(Counter(BY_ID[k]["category_display"] for k in r["ids"]).values())==[3]*4
    groups=chat.search.groups
    follow=reply(chat,"가격은 상관없어")
    assert follow["ids"] and all(BY_ID[k]["category_display"] in groups for k in follow["ids"])
    r=reply(chat,"물에 강한 운동화")
    assert len(r["ids"])==10 and all("방수=예" in BY_ID[i]["tags"] for i in r["ids"])
    original=list(chat.shown)
    assert all(x["price"]==BY_ID[x["id"]]["price"] for x in chat.shown)
    lower=reply(chat,"1번보다 싼 거")
    assert lower["relaxed"] or all(BY_ID[x]["amount"]<original[0]["amount"] for x in lower["ids"])
    r=reply(chat,"삼성 냉장고 1000달러 이하")
    assert all(BY_ID[i]["brand"]=="samsung" for i in r["ids"])
    r=reply(chat,"말고 LG로")
    assert r["relaxed"] and all(BY_ID[i]["brand"]=="lg" for i in r["ids"])
    assert not reply(chat,"가격은 상관없어")["relaxed"]
    chat.viewed=dict(original[0],amount=0)
    assert not reply(chat,"아까 본 것보다 싼 거")["ids"]
    chat.viewed=original[0]
    assert reply(chat,"아까 본 것보다 싼 거")["ids"]
    assert not reply(chat,"방수 냉장고")["ids"]
    assert not reply(chat,"가격 100 이상 50 이하")["ids"]
    assert not reply(chat,"1번 2번보다 싼 거")["ids"]
    reply(chat,"가방")
    assert chat.search.displayed
    chat.end()
    assert chat.search is None and not chat.shown and chat.viewed is None
    assert not reply(chat,"그중에 싼 순")["ids"]
    print("PASS",DAY,len(ITEMS),MODEL.num_feature())


def contact_checks():
    reason = dict(product_id="100026076", evidence_id="price-100026076", text="가격은 {값}달러예요.")
    sample = dict(schema_version="explanation.v1", intro="가방 상품이에요.", reasons=[reason])

    def parse(value):
        envelope = {"choices": [{"message": {"content": json.dumps(value)}}]}
        return parse_provider(json.dumps(envelope).encode(), "explanation")

    assert parse(sample) == sample
    for contact in ("010-1234-5678", "test@example.com"):
        for bad in (dict(sample, intro=contact), dict(sample, reasons=[dict(reason, text=contact)])):
            try:
                parse(bad)
            except ValueError:
                continue
            raise AssertionError("Contact in display text accepted")
    print("PASS nine-digit ID and four intro/reason contact rejection cases")


seen=[]
def provider_tests():
    srv=start(Fake)
    results=[]
    try:
        bad_turns={"broken","duplicate","deep","bad-unicode","slow"}
        for path in ("ok","lie","broken","explain-fail","slow","slow-explanation",
                     "duplicate","deep","bad-unicode","private-intro"):
            seen.clear()
            os.environ["CHAT_ENDPOINT"]="http://127.0.0.1:"+str(srv.server_port)+"/"+path
            start_time=time.monotonic()
            token=reason_route.evaluation.set(dict(method="base",content={"question":"가방"}))
            try:
                r=reply(Conversation(),"가방 010-1234-5678 test@example.com")
            finally:
                reason_route.evaluation.reset(token)
            elapsed=time.monotonic()-start_time
            assert elapsed<5 and len(r["ids"])==10 and "999달러" not in str(r)
            log=json.loads((AUDIT/"turns.jsonl").read_text(encoding="utf8").splitlines()[-1])
            for raw in (str(log),str(seen)):
                assert "1234-5678" not in raw and "test@example" not in raw and "user_id" not in raw
            assert "[전화]" in log["question"] and "[이메일]" in log["question"]
            assert len(seen)==2
            assert "test@example.com" not in str(r)
            if path=="ok":
                assert not any(x.startswith("가격:") for x in r["reasons"].values()),str(r)[:300]
                (AUDIT/"provider-sample.json").write_text(json.dumps(seen,ensure_ascii=False,indent=2),encoding="utf8")
            elif path in ("lie","explain-fail","slow-explanation","private-intro"):
                assert all(x.startswith("가격:") for x in r["reasons"].values())
            else:
                assert r["mode"]=="fallback"
            results.append(dict(case=path,ms=round(elapsed*1000),calls=len(seen),mode=r["mode"],
                                reasons=log["reason_failures"]))
            print(results[-1])
    finally:
        os.environ["CHAT_ENDPOINT"]=""
        srv.shutdown()
        srv.server_close()
    (AUDIT/"faults.json").write_text(json.dumps(results,indent=2))


if __name__=="__main__":
    contact_checks()
    checks()
    if DAY=="09":
        provider_tests()
        http=start(server.Handler,server.PORT)
        missing=Conversation()
        missing.viewed=dict(snapshot(ITEMS[0]),amount=0)
        server.SESSIONS["0"*36]=[time.monotonic(),missing,threading.Lock()]
        try:
            subprocess.run(["node","screen.cjs"],check=True,timeout=95)
            assert len(server.SESSIONS)==2 and all(not x[1].shown for x in server.SESSIONS.values())
        finally:
            http.shutdown()
            http.server_close()
