"""Run only the frozen, public ML questions. Never mirror customer sessions."""
import argparse
import json
import os
from pathlib import Path
import time

from ml.llm.chat_capture import convert, verify_trace
from ml.llm.comparison import _inputs
from ml.llm.final_audit import FINAL, DIGEST, MODES
from hashlib import sha256
import reason_route
from shopping import Conversation, reply, hide


def inputs():
    raw = FINAL.read_bytes().replace(b"\r\n", b"\n")
    if sha256(raw).hexdigest() != DIGEST:
        raise ValueError("Use the reviewed 80-question bank")
    return _inputs(json.loads(raw)["questions"])


def ask(chat, content, method):
    sample = dict(method=method, content=content)
    token = reason_route.evaluation.set(sample)
    started = time.monotonic()
    try:
        response = reply(chat, content["question"])
    finally:
        reason_route.evaluation.reset(token)
    log = sample["log"]
    elapsed = round((time.monotonic()-started)*1000, 3)
    failure = "timeout" if log.get("interpret_error") == "TimeoutError" else "failed"
    if response["request_id"] != log["request_id"]:
        raise ValueError("Response belongs to a different turn")
    return dict(call_id=log["request_id"], content=content, reply=response, log=log,
                output=sample.get("output", {"failure":failure}), evidence=sample.get("evidence"),
                elapsed_ms=elapsed)


def collect(content, method, version):
    chat = Conversation()
    if any(hide(text.strip()) != text for text in content.values()):
        raise ValueError("Question requires redaction")
    if "previous_question" in content:
        ask(chat, {"question":content["previous_question"]}, "rule")
        if chat.search is None:
            raise ValueError("Previous search unavailable")
    row = ask(chat, content, method)
    log = row["log"]
    log.update(method=method, version=version)
    raw = json.dumps(row, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    row["trace"] = dict(request_id=row["call_id"], version=version,
                        previous_applied=log["has_previous"],
                        interpretation_ms=log["interpretation_ms"],
                        row_sha256=sha256(raw.encode()).hexdigest())
    convert(verify_trace(row, version), content)
    return row


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--method", choices=MODES, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("ids", nargs="+")
    args = parser.parse_args()
    if args.method != "rule" and os.environ.get("CHAT_MODEL") != args.version:
        parser.error("Set CHAT_MODEL to the selected evaluation version")
    bank = inputs()
    if len(set(args.ids)) != len(args.ids) or set(args.ids)-bank.keys():
        parser.error("Choose distinct IDs from the final question bank")
    with args.output.open("x", encoding="utf8") as dest:
        for key in args.ids:
            row = collect(bank[key]["content"], args.method, args.version)
            result = dict(question_id=key, method=args.method, version=args.version, row=row)
            print(json.dumps(result, ensure_ascii=False), file=dest, flush=True)


if __name__ == "__main__":
    main()
