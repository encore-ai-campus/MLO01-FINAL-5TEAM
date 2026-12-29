import csv
from contextvars import ContextVar
from datetime import datetime, timezone
from decimal import Decimal
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import threading

import lightgbm
import numpy as np
from reco.core import FEATURES
from chat_conditions import behavior_evidence

HERE = Path(__file__).resolve().parent
OUT = Path(os.environ["CHAT_ASSETS"]).resolve()
DATA = OUT / "week7-data03"
VEC = DATA / "v3-multilingual-e5-small"
from daily323 import Catalog

DAILY_ROOT = os.getenv("CHAT_DAILY_ROOT")
CATALOG = Catalog(DAILY_ROOT) if DAILY_ROOT else None
DAY = os.getenv("CHAT_DAY", "09")
if CATALOG:
    # Vocabulary only. The session path resolves actual rows per request.
    AT = datetime.now(timezone.utc)
    ITEMS, _ = CATALOG.select(AT, allow_stats=False)
else:
    if DAY not in {"08", "09"}:
        raise ValueError("No verified preview day")
    snapshot = json.loads((OUT / f"demo{DAY}.json").read_text(encoding="utf8"))
    AT = datetime.fromisoformat(snapshot["at"])
    ITEMS = snapshot["rows"]
    for p in ITEMS:
        assert datetime.fromisoformat(p["observed"]) <= AT
        if p["source_version"]:
            assert behavior_evidence(p, AT)
        p["tags"] = {s.replace(": ", "=", 1) for s in p["attrs"].split(", ")}
        p["amount"] = Decimal(p["price"])
BY_ID = {p["id"]: p for p in ITEMS}

CATS = sorted({p["category_display"] for p in ITEMS})
NAMES = {c: c for c in CATS}
NAMES.update(운동화="스니커즈", 이어폰="헤드폰", 백팩="가방", 휴대폰="스마트폰", 핸드폰="스마트폰")
BRANDS = {p["brand"].lower() for p in ITEMS if p["brand"]}
BRAND_MAP = {b:b for b in BRANDS}
BRAND_MAP.update(삼성="samsung", 엘지="lg", 애플="apple", 소니="sony", 나이키="nike")
@lru_cache(maxsize=1)
def vectors():
    from data08.name_vectors import Encoder
    matrix=np.load(VEC / "vectors.npy",allow_pickle=False)
    with (VEC/"names.csv").open(encoding="utf8") as f:
        vocab=list(csv.reader(f))
    if matrix.shape != (len(vocab),384):
        raise ValueError("Name vectors do not match catalog")
    return matrix,vocab,Encoder(DATA/"models/multilingual-e5-small")
ACTIVE_RANKER = ContextVar("chat_ranker", default=None)
MODEL = None
if os.getenv("CHAT_ENABLED") != "1":
    MODEL = lightgbm.Booster(model_file=os.environ["CHAT_RANK_PATH"])
    assert MODEL.feature_name() == list(FEATURES)
LOCK = threading.Lock()


@lru_cache(maxsize=512)
def link(kind, text):
    VECTOR,VOCAB,ENC=vectors()
    scores = VECTOR @ ENC.encode([text], query=True)[0]
    return tuple(VOCAB[i][1] for i in scores.argsort()[::-1] if VOCAB[i][0] == kind)


def canonical(kind, text):
    word = text.strip().lower()
    mapped = (BRAND_MAP if kind == 'brand' else NAMES).get(word, word)
    query = "운동화" if mapped=="스니커즈" else mapped
    ranked = link(kind, query)[:12]
    if kind == "brand" and mapped in BRANDS and mapped in ranked:
        return mapped
    if kind == "category":
        for key in ranked:
            for cat in sorted(CODES.get(key, ())):
                if key == word or cat == mapped:
                    return cat
    raise ValueError("상품 분류나 브랜드를 다시 알려 주세요.")


CODES = {}
for p in ITEMS:
    CODES.setdefault(p["code"],set()).add(p["category_display"])
    CODES.setdefault(p["category_display"],set()).add(p["category_display"])


def features(p, viewed):
    known = viewed and viewed["amount"] > 0
    same = int(bool(viewed and viewed["id"] == p["id"]))
    affinity = lambda key: int(bool(viewed and viewed.get(key) and viewed[key] == p[key]))
    distance = abs(math.log1p(p["amount"])-math.log1p(viewed["amount"])) if known else 0
    return [0,2001,0,same,1,same,0,math.log1p(same),0,0,math.log1p(bool(viewed)),
            affinity("code"),affinity("brand"),distance,int(not known),math.log1p(p["buyers"]),
            0 if same else -1,math.log1p(bool(viewed))]


def ordered(items, order, viewed, history=None):
    from history323 import score_candidates
    if not items:
        return []
    with LOCK:
        predictor = ACTIVE_RANKER.get()
        ranked = score_candidates(predictor() if predictor else MODEL,items,viewed,features,history)
    if order.startswith("price_"):
        ranked.sort(key=lambda p:p["amount"],reverse=order=="price_desc")
    if order=="sales_desc":
        ranked.sort(key=lambda p:p["sales"] if p["sales"] is not None else math.inf)
    return ranked
