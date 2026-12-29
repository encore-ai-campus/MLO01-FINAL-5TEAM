"""Conservative intent fallback, reference resolution and validated filtering."""
from dataclasses import replace
from decimal import Decimal
import re
from chat_conditions import resolve_attribute
from chat_turn import Search, _update
from resources323 import ITEMS, BY_ID, NAMES, BRAND_MAP, CATS, link, canonical, ordered

SITUATIONS = {"여행":["가방","스니커즈","헤드폰","시계"],"출근":["가방","시계","헤드폰"],
              "운동":["스니커즈","헤드폰","시계"],"재택":["마우스","키보드","노트북"]}


def change(field,value,op="eq",name=None,action="set"):
    return dict(field=field,name=name,action=action,operator=op,value=value,upper=None,unit=None)


def local(q, previous):
    text=re.sub(r"\s+","",q.lower()).replace(",","")
    cats={v for k,v in NAMES.items() if k in text}
    brands={v for k,v in BRAND_MAP.items() if len(k)>1 and re.search(
        r'(?<![a-z0-9])'+re.escape(k)+r'(?![a-z0-9])',q.lower().split("말고")[-1])}
    if len(cats)>1 or len(brands)>1 or re.search("제외|아닌|빼고|하지마",text):
        raise ValueError("원하는 상품 분류와 브랜드를 하나씩 알려 주세요.")
    changes=[change("category",c) for c in cats]+[change("brand",b) for b in brands]
    if ("말고" in text and not brands) or ("브랜드" in text and not brands):
        raise ValueError("브랜드를 다시 알려 주세요.")
    if re.search("방수|물에강한|블루투스|한겨울|한여름|천연가죽|진짜가죽|겨울용|여름용|사계절",text):
        changes.append(change("attribute",text,name="원문"))
    for value,unit,op in re.findall(r"(\d+(?:\.\d+)?)(kg|g|ml|l|인치|시간)(이하|미만|이상|초과)",text):
        name={"kg":"무게","g":"무게","l":"용량","ml":"용량","인치":"화면 크기","시간":"배터리 사용 시간"}[unit]
        changes.append(dict(change("attribute",value,{"이하":"lte","이상":"gte","미만":"lt","초과":"gt"}[op],name),unit=unit))
    if re.search("가격(은|이)?(상관없|무관|제한없)|가격제한해제",text):
        changes.append(change("price",None,None,action="clear"))
    limits=re.findall(r"(\d+(?:\.\d+)?)(?:달러|\$)?(이하|미만|이상|초과)",text)
    for i,(n,op) in enumerate(limits):
        changes.append(change("price",n,{"이하":"lte","이상":"gte","미만":"lt","초과":"gt"}[op],
                              action="add" if i else "set"))
    order=next((s for pat,s in [("싼순|낮은순|저렴한순","price_asc"),("비싼순|높은순","price_desc"),
                               ("판매순|많이팔린","sales_desc")] if re.search(pat,text)),None)
    positions=re.findall(r"(\d+)번",text.replace("첫번째","1번").replace("첫째","1번").replace("두번째","2번"))
    refs=[dict(by="position",position=int(i),name=None) for i in positions]
    if re.search("아까본|방금본|최근본",text):
        refs.append(dict(by="recent_viewed",position=None,name=None))
    scope="previous_results" if "그중" in text else (
        "previous_query" if "말고" in text or "상관없" in text or previous and not cats else "catalog")
    intent="filter" if scope=="catalog" else "follow_up"
    groups=[]
    if "보다" in text:
        if len(refs)!=1 or not re.search("싼|저렴|비싼",text):
            raise ValueError("비교 기준 상품 하나와 가격 조건을 알려 주세요.")
        changes.append(change("price",None,"higher_than_reference" if "비싼" in text else "lower_than_reference"))
    elif "비교" in text:
        if not refs:
            raise ValueError("비교할 상품 번호를 알려 주세요.")
        intent="compare"
    elif not changes and not order:
        groups=next((v for k,v in SITUATIONS.items() if k in text),[])
        if not groups and "추천" not in text:
            raise ValueError("상품 종류나 원하는 조건을 알려 주세요.")
        intent,scope="situation","catalog"
    return dict(schema_version="interpretation.v1",intent=intent,scope=scope,categories=groups,
                changes=changes,references=refs,sort=order or ("relevance" if scope=="catalog" else "keep"))


def reference(chat,ref):
    shown=getattr(chat,"shown",[])
    if ref["by"]=="recent_viewed":
        hits=[chat.viewed] if getattr(chat,"viewed",None) else []
    elif ref["by"]=="position":
        i=ref["position"]-1
        hits=shown[i:i+1]
    else:
        hits=[p for p in shown if p["label"]==ref["name"]]
    if len(hits)!=1:
        raise ValueError("기준 상품을 표시된 번호로 하나 지정해 주세요.")
    if not hits[0]["amount"]:
        raise ValueError("기준 상품의 가격 정보가 없어요. 다른 상품을 선택해 주세요.")
    return hits[0]


def numeric(cond):
    _,_,op,value,upper,unit=cond
    lo=Decimal(value)
    hi=Decimal(upper) if upper else lo
    if hi<lo:
        raise ValueError("가격이나 수치 범위를 다시 알려 주세요.")
    return lo,hi


def valid_range(conds):
    lower,upper=[],[]
    for c in conds:
        lo,hi=numeric(c)
        if c[2] in ("gt","gte","eq","between"):
            lower.append((lo,c[2]=="gt"))
        if c[2] in ("lt","lte","eq","between"):
            upper.append((hi,c[2]=="lt"))
    if lower and upper:
        a,b=max(lower),min(upper,key=lambda x:(x[0],not x[1]))
        if a[0]>b[0] or a[0]==b[0] and (a[1] or b[1]):
            raise ValueError("서로 맞지 않는 조건이에요. 범위를 다시 알려 주세요.")


def matches(c,x):
    lo,hi=numeric(c)
    return {"lt":x<lo,"lte":x<=lo,"gt":x>lo,"gte":x>=lo,"eq":x==lo,"neq":x!=lo,"between":lo<=x<=hi}[c[2]]


def attribute(c,p):
    _,name,op,value,_,unit=c
    if op in ("eq","neq") and not unit:
        return (f"{name}={value}" in p["tags"]) == (op=="eq")
    for tag in p["tags"]:
        if tag.startswith(name+"="):
            m=re.fullmatch(r"(\d+(?:\.\d+)?)(.*)",tag.split("=",1)[1])
            if m and m[2].lower()==unit.lower():
                return matches(c,Decimal(m[1]))
    return False


def plan(chat,q,turn):
    old=chat._base(turn["scope"])
    conditions=old.conditions
    compare=turn["intent"]=="compare"
    if turn["intent"]=="filter" and not turn["changes"] and turn["sort"] in ("keep","relevance"):
        raise ValueError("찾으시는 상품 종류나 조건을 알려 주세요.")
    raw_prices=[(c["field"],None,c["operator"],c["value"],c["upper"],c["unit"])
                for c in turn["changes"] if c["field"]=="price" and c["action"] in ("add","set")
                and c["operator"] in ("gt","gte","eq","between","lt","lte")]
    valid_range(raw_prices)
    refs=[reference(chat,r) for r in turn["references"]]
    if refs and not compare and (len(refs)!=1 or not any(
            c["operator"] in ("lower_than_reference","higher_than_reference") for c in turn["changes"])):
        raise ValueError("가격 기준으로 쓸 상품 하나를 지정해 주세요.")
    for c in turn["changes"]:
        field=c["field"]
        if c["action"]!="clear":
            if field in ("category","brand"):
                if c["operator"] not in ("eq","neq"):
                    raise ValueError("상품 종류나 브랜드를 확인해 주세요.")
                c=dict(c,value=canonical(field,c["value"]))
            elif field=="attribute" and c["operator"] in ("eq","neq") and not c["unit"]:
                label=resolve_attribute(q,link("value",q)[:12],TAGS)
                if not label:
                    raise ValueError("원하시는 속성을 조금 더 구체적으로 알려 주세요.")
                c=dict(c,name=label.split("=")[0],value=label.split("=")[1])
            elif field=="attribute":
                if not c["unit"] or not c["value"] or c["value"] not in q:
                    raise ValueError("속성의 수치와 단위를 알려 주세요.")
                if c["unit"].lower() not in q.lower():
                    raise ValueError("속성의 단위를 다시 확인해 주세요.")
            elif c["operator"] in ("lower_than_reference","higher_than_reference"):
                if len(refs)!=1:
                    raise ValueError("기준 상품을 하나 지정해 주세요.")
                c=dict(c,operator="lt" if c["operator"].startswith("lower") else "gt",value=refs[0]["price"])
            if field=="price" and c["unit"] not in (None,"USD","달러","$"):
                raise ValueError("달러 기준으로 가격을 알려 주세요.")
        conditions=_update(conditions,c)
    if compare and len({p["id"] for p in refs})<2:
        raise ValueError("비교할 서로 다른 상품을 둘 이상 골라 주세요.")
    scope=tuple(p["id"] for p in refs) if compare else old.restrict_to
    return Search(conditions,old.sort if turn["sort"]=="keep" else turn["sort"],scope,groups=old.groups)


def selection(state,chat,turn,items=ITEMS):
    prices=[c for c in state.conditions if c[0]=="price"]
    valid_range(prices)
    history=getattr(chat,"history",None)
    rows=[p for p in items if p["amount"]>0 and (state.restrict_to is None or p["id"] in state.restrict_to)]
    if history is not None:
        rows=[p for p in rows if p["id"] not in history.purchased]
    if state.groups and turn["intent"]!="situation":
        rows=[p for p in rows if p["category_display"] in state.groups]
    for field,key in [("category","category_display"),("brand","brand")]:
        eq={c[3] for c in state.conditions if c[0]==field and c[2]=="eq"}
        neq={c[3] for c in state.conditions if c[0]==field and c[2]=="neq"}
        if eq & neq:
            raise ValueError("포함 조건과 제외 조건이 겹쳐요.")
        rows=[p for p in rows if (not eq or p[key] in eq) and p[key] not in neq]
    for c in state.conditions:
        if c[0]=="attribute":
            if not any(any(t.startswith(c[1]+"=") for t in p["tags"]) for p in rows):
                raise ValueError("이 분류에서 확인할 수 없는 속성이에요. 조건을 바꿔 주세요.")
            if c[5] and not any(t.startswith(c[1]+"=") and t.lower().endswith(c[5].lower())
                                for p in rows for t in p["tags"]):
                raise ValueError("해당 속성의 단위를 확인해 주세요.")
            rows=[p for p in rows if attribute(c,p)]
    groups=[]
    if turn["intent"]=="situation":
        for name in turn["categories"][:4]:
            try:
                cat=canonical("category",name)
            except ValueError:
                continue
            if cat not in groups:
                groups.append(cat)
        if not groups:
            raise ValueError("지원하는 분류는 "+", ".join(CATS)+"입니다.")
        rows=[p for p in rows if p["category_display"] in groups]
    exact=[p for p in rows if all(matches(c,p["amount"]) for c in prices)]
    ranked=ordered(exact or rows,state.sort,getattr(chat,"viewed",None),history)
    if groups:
        result=[p for cat in groups for p in [v for v in ranked if v["category_display"]==cat][:3]]
    else:
        result=ranked[:10]
    return result,not exact and bool(result),groups


TAGS=set().union(*(p["tags"] for p in ITEMS))
