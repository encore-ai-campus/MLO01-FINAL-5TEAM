import json
from decimal import Decimal
from dataclasses import asdict
from hashlib import sha256
from chat_turn import Conversation, Search


def fingerprint(*parts):
    return sha256(json.dumps(parts,separators=(",",":")).encode()).hexdigest()


def pack(chat,owner):
    # Re-read behavior and purchases each request. Never persist login tokens or events.
    return json.dumps(dict(v=1,owner=owner,search=asdict(chat.search) if chat.search else None,
                           shown=chat.shown,viewed=chat.viewed),default=str,ensure_ascii=False)


def restore(value,owner,identity):
    chat=Conversation()
    if not value:
        return chat
    state=json.loads(value)
    if state["v"]!=1 or state["owner"]!=owner:
        return chat
    search=state["search"]
    if search:
        restrict=search["restrict_to"]
        chat.search=Search(tuple(map(tuple,search["conditions"])),search["sort"],
                           None if restrict is None else tuple(restrict),
                           tuple(search["displayed"]),tuple(search["groups"]))
    def unpack(p):
        return dict(p,amount=Decimal(p["amount"])) if p else None
    chat.shown=[unpack(p) for p in state["shown"]]
    chat.viewed=unpack(state["viewed"])
    chat._identity=identity
    return chat
