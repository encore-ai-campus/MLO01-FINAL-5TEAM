"""Local chat only. The provider cannot supply item IDs or unverified display text."""
import asyncio
import json
import os
import re
import threading
import time
from uuid import uuid4
import reason_route as routes
from unicodedata import normalize
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from jsonschema import Draft202012Validator
from chat_conditions import safe_question
from chat_turn import Conversation
from libs.llm.evidence_check import build_answer, describe_conditions
from resources323 import AT, BY_ID, CATS, HERE, ITEMS, OUT, MODEL
from search323 import local, plan, selection

SCHEMAS = {key:json.loads((HERE.parents[1]/"libs/llm"/(key+".schema.json")).read_text(encoding="utf8"))
           for key in ("interpretation","explanation","evidence")}
CHECKS = {k:Draft202012Validator(v) for k,v in SCHEMAS.items()}
AUDIT=Path(os.environ["CHAT_LOG_DIR"])
AUDIT.mkdir(parents=True,exist_ok=True)
WRITE=threading.Lock()


def hide(text):
    # A Korean particle immediately before an address must not expose the address.
    return re.sub(r"(?<!\d)(?:\+82[- .]?)?\(?0?\d{2,3}\)?[- .]?\d{3,4}[- .]?\d{4}(?!\d)",
                  "[전화]",safe_question(text))


def utc(d):
    return d.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00","Z")


def fact(p):
    amount=p["price"]
    data=dict(type="number",value=amount,value_num=float(amount),value_max=None,unit="")
    price=dict(evidence_id="price-"+p["id"],kind="price",label="가격",datum=data,
               source_version="product-history-4.1",cutoff_utc=utc(datetime.fromisoformat(p["observed"])),
               allowed_expressions=["가격은 {값}달러예요."])
    facts=[price]
    if p["viewed_sessions"]>30 and p["view_to_purchase"] is not None:
        rate=round(100*p["view_to_purchase"],2)
        facts.append(dict(evidence_id="rate-"+p["id"],kind="view_to_purchase",label="조회 후 구매율",
                          datum=dict(type="number",value=str(rate),value_num=rate,value_max=None,unit="%"),
                          cutoff_utc=utc(datetime.fromisoformat(p["cutoff_utc"])),source_version=p["source_version"],
                          allowed_expressions=["조회 후 구매율은 {값}{단위}예요."]))
    if p.get("daily_rate"):
        facts.reverse()
    return dict(product_id=p["id"],category_key=p["category_display"],facts=facts)


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate provider field")
    return fields


def parse_provider(body, kind):
    envelope = json.loads(body, object_pairs_hook=unique_fields)
    choices = envelope["choices"]
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise ValueError("Invalid choices")
    if choices[0].get("finish_reason") not in (None, "stop"):
        raise ValueError("Incomplete generation")
    raw = choices[0]["message"]["content"]
    result = json.loads(raw, object_pairs_hook=unique_fields)
    # Reject invalid Unicode even in opaque IDs, but never scan IDs as prose.
    decoded = json.dumps(result, ensure_ascii=False, allow_nan=False)
    decoded.encode("utf8")
    if not CHECKS[kind].is_valid(result):
        raise ValueError("Invalid provider output")
    texts = [result["intro"], *(reason["text"] for reason in result["reasons"])] if kind == "explanation" else [decoded]
    if any(hide(text) != normalize("NFKC", text) for text in texts):
        raise ValueError("Invalid provider output")
    return result


async def invoke(kind,content,seconds):
    if seconds <= 0:
        raise TimeoutError()
    endpoint=os.getenv("CHAT_ENDPOINT","")
    url=urlsplit(endpoint)
    if url.scheme!="https" and not (url.scheme=="http" and url.hostname in {"localhost","127.0.0.1"}):
        raise ValueError("HTTPS endpoint required")
    prompt=("질문을 interpretation.v1로 해석하세요. 상품을 생성하지 마세요. 통화는 USD. 가능한 분류 "+", ".join(CATS)
            if kind=="interpretation" else "explanation.v1로 답하세요. 허용된 근거 표현과 빈칸만 쓰고 숫자를 쓰지 마세요.")
    payload=dict(model=os.getenv("CHAT_MODEL","default"),temperature=0,
                 messages=[dict(role="system",content=prompt),dict(role="user",content=json.dumps(content,ensure_ascii=False))],
                 response_format=dict(type="json_schema",json_schema=dict(name=kind,schema=SCHEMAS[kind])))
    headers={}
    if os.getenv("CHAT_API_KEY"):
        headers["Authorization"]="Bearer "+os.environ["CHAT_API_KEY"]
    async with asyncio.timeout(seconds):
        async with httpx.AsyncClient(trust_env=False,timeout=seconds) as client:
            async with client.stream("POST", endpoint, json=payload, headers=headers) as r:
                r.raise_for_status()
                body = bytearray()
                async for chunk in r.aiter_bytes():
                    if len(body) + len(chunk) > 65536:
                        raise ValueError("Oversized provider output")
                    body.extend(chunk)
            parsed = parse_provider(body, kind)
            sample = routes.evaluation.get()
            if sample is not None and kind == "interpretation":
                sample["output"] = json.loads(body)["choices"][0]["message"]["content"]
            return parsed


ERRORS=(httpx.HTTPError,ValueError,KeyError,TypeError,IndexError,TimeoutError,RecursionError)


async def interpret(chat,q,record,until):
    if routes.route(routes.current(), bool(os.getenv("CHAT_ENDPOINT")))[0]:
        try:
            budget = min(3, until - time.monotonic() - .4)
            turn=await invoke("interpretation",routes.evaluation.get()["content"],budget)
            record["mode"]="model"
            return turn
        except ERRORS as e:
            record.update(mode="fallback",interpret_error=type(e).__name__)
    turn=local(q,chat.search)
    if not CHECKS["interpretation"].is_valid(turn):
        raise ValueError("검색 조건을 다시 알려 주세요.")
    return turn


async def explain(context,rows,changes,until,at):
    turn, record, groups = context
    facts=dict(schema_version="evidence.v1",request_at_utc=utc(at),
               intent=turn["intent"],products=[fact(p) for p in rows])
    CHECKS["evidence"].validate(facts)
    conditions=describe_conditions(changes,groups)
    generated=None
    sample = routes.evaluation.get()
    if sample is not None:
        sample["evidence"] = facts
    if record["explain_enabled"] and rows and until>time.monotonic():
        try:
            generated=await invoke("explanation",dict(evidence=facts,conditions=conditions),until-time.monotonic())
        except ERRORS as exc:
            record["explain_error"] = type(exc).__name__
    return build_answer(facts,generated,conditions)


def snapshot(p):
    return {key:p[key] for key in ("id","price","label","amount","code","brand")}


async def parse_turn(chat, record, until):
    started = time.monotonic()
    try:
        turn = await interpret(chat, record["question"], record, until)
        sample = routes.evaluation.get()
        if sample is not None and record["mode"] == "local":
            sample["output"] = json.dumps(turn, ensure_ascii=False)
        return turn
    finally:
        record["interpretation_ms"] = round(1000*(time.monotonic()-started), 2)


async def answer(chat,record,until,items,at):
    q=record["question"]
    turn=await parse_turn(chat,record,until)
    state=plan(chat,q,turn)
    rows,relaxed,groups=selection(state,chat,turn,items)
    if groups:
        from dataclasses import replace
        state=replace(state,groups=tuple(groups))
    record["categories"]=list(state.groups)
    changes=[dict(field=f,name=n,operator=o,value=v,upper=u,unit=unit,action="set")
             for f,n,o,v,u,unit in state.conditions]
    applied=[c for c in changes if not relaxed or c["field"]!="price"]
    checked=await explain((turn,record,list(state.groups)),rows,applied,until,at)
    record["rates"] = {p["id"]:p["view_to_purchase"] for p in rows
                       if p["viewed_sessions"]>30 and p["view_to_purchase"] is not None}
    ids=[p["id"] for p in rows]
    chat.search=state
    chat.record_display(ids)
    chat.shown=[snapshot(p) for p in rows]
    failures=[x["failed"] for x in [checked["intro"],*checked["products"]] if x["failed"]]
    record.update(intent=turn["intent"],conditions=changes,sort=state.sort,scope=turn["scope"],
                  shown=[[p["id"],p["price"]] for p in rows],relaxed=relaxed,reason_failures=failures)
    return dict(ids=ids,mode=record["mode"],message=checked["intro"]["text"],
                labels=[g[0] for g in describe_conditions(applied,groups)],
                reasons={x["product_id"]:x["text"] for x in checked["products"]},
                relaxed=relaxed,explanation_fallback=bool(failures))


def reply(chat,raw,items=ITEMS,at=AT,info=None,*,until=None):
    start=time.monotonic()
    _, enabled = routes.route(routes.current(), bool(os.getenv("CHAT_ENDPOINT")))
    log=dict(question=hide(raw.strip()),mode="local",shown=[],conditions=[],request_at=utc(at),
             request_id=routes.request_id.get() or str(uuid4()), explain_enabled=enabled,
             has_previous=chat.search is not None,
             behavior_version=info and info["version"],behavior_cutoff=info and info["cutoff_utc"])
    try:
        if not 0<len(log["question"])<=350:
            raise ValueError("질문을 350자 안에서 입력해 주세요.")
        deadline = start + 4.1
        data=asyncio.run(answer(chat,log,deadline if until is None else min(deadline,until),items,at))
    except (ValueError,ArithmeticError) as e:
        msg=str(e) if type(e)==ValueError and re.match("[가-힣]",str(e)) else "조건을 다시 확인해 주세요."
        data=dict(ids=[],labels=[],mode="clarify",message=msg)
    log.update(outcome=data["mode"],elapsed_ms=round(1000*(time.monotonic()-start),2),
               fallback=log["mode"]=="fallback" or bool(log.get("reason_failures")))
    sample = routes.evaluation.get()
    if sample is not None:
        sample["log"] = log
    data["request_id"] = log["request_id"]
    with WRITE, (AUDIT/"turns.jsonl").open("a",encoding="utf8") as f:
        f.write(json.dumps(log,ensure_ascii=False)+"\n")
    return data
