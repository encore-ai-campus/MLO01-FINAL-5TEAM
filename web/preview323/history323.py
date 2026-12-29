"""Read a server-selected live session. Never take identity from the model or question."""
from datetime import datetime
from dataclasses import dataclass
import numpy as np
from reco.core import State, Event, generate, FEATURES


@dataclass
class History:
    vectors: dict
    purchased: set
    count: int
    neighbors: int


def timestamp(value):
    d=datetime.fromisoformat(value.replace("Z","+00:00"))
    if d.tzinfo is None:
        raise ValueError("Missing timezone")
    return d


async def live_history(client, pg, identity, catalog, policy, version, at):
    from online_features import read_session_features
    sid,user,browser=identity
    data=await read_session_features(client,sid,user,"1",at.isoformat(),replay_run_id=None,raw_session_id=browser)
    session=data["session"]
    if not session or timestamp(session["available_at"]) >= at or timestamp(session["as_of"])>at:
        return None
    events=data["current_events"]
    if not events:
        return None
    if any(str(x["session_id"])!=sid or x["raw_session_id"]!=browser or
           timestamp(x["event_time"])>at for x in events):
        raise ValueError("Session identity or time mismatch")
    # Anonymous views in this browser may precede a login. Never use another
    # account's actions after an account change, consent withdrawal or expiry.
    events=[x for x in events if x["user_id"] is None or x["user_id"]==user]
    if not events:
        return None
    purchased=set(data["browser_purchases"])|set((data["purchase_history"] or {}).get("items",{}))
    seeds=list(dict.fromkeys(int(x["product_id"]) for x in reversed(events)))[:policy["history_items"]]
    state=State(dict(policy,candidate_limit=len(catalog)+len(events)))
    for p in catalog:
        key=int(p["id"])
        state.metadata[key]=dict(category=p["code"],brand=p["brand"],price=float(p["price"]) or None)
        state.popularity[key]=int(p["buyers"])
    if hasattr(pg, "connection") and callable(pg.connection):
        async with pg.connection() as conn:
            async with conn.transaction():
                await conn.execute("SET TRANSACTION READ ONLY")
                neighbors = await read_catalog(conn, events, state, at, version, seeds)
    else:
        neighbors = await read_catalog(pg, events, state, at, version, seeds)
    for i,x in enumerate(events):
        k=int(x["product_id"])
        action={"view":0,"cart":1,"purchase":2}[x["event_type"]]
        e=Event(str(i),int(timestamp(x["event_time"]).timestamp()),i,"web",1,k,action,
                **state.metadata[k],raw_session="local",session="local")
        if i and e.ts<state.history[1][-1].ts:
            raise ValueError("Out of order")
        state.history[1].append(e)
        if action==2:
            purchased.add(str(k))
    for k in purchased:
        state.purchases[1].append((e.ts,int(k)))
    result=generate(state,e,neighbors,policy["request_weights"])
    vectors={str(k):v for k,v in zip(result["items"],result["features"],strict=True)}
    return History(vectors,purchased,len(events),sum(map(len,neighbors.values())))


async def bind_live_session(chat,client,pg,identity,catalog,policy,version,at):
    """Only the trusted backend supplies the identity. Drop previous context on a switch."""
    if getattr(chat,"_identity",None)!=identity:
        chat.end()
    chat.history=None
    chat._identity=identity
    chat.history=await live_history(client,pg,identity,catalog,policy,version,at)
    return chat.history is not None


def score_candidates(model,items,viewed,features,history=None):
    if model.feature_name()!=list(FEATURES):
        raise ValueError("Model feature mismatch")
    def row(p):
        if history is not None and p["id"] in history.vectors:
            return history.vectors[p["id"]]
        return features(p,viewed)
    result=model.predict(np.asarray([row(p) for p in items],dtype=np.float32),num_threads=1)
    return [p for _,p in sorted(zip(result,items),key=lambda x:(-x[0],int(x[1]["id"])))]


async def query(pg, sql, params=None):
    import inspect
    cursor = pg.execute(sql) if params is None else pg.execute(sql, params)
    if inspect.isawaitable(cursor):
        cursor = await cursor
        return await cursor.fetchall()
    return list(cursor)


async def read_catalog(pg, events, state, at, version, seeds):
    if (await query(pg, "show transaction_read_only"))[0][0] != "on":
        raise ValueError("Read only connection required")
    columns = {r[0] for r in await query(pg, """select column_name from information_schema.columns
        where table_schema='catalog' and table_name='product_history'""")}
    names = [("observed_at","source","event_seq"),("observed_time_utc","source_file","source_row")]
    t, f, r = next(fields for fields in names if set(fields) <= columns)
    keys = sorted({int(x["product_id"]) for x in events})
    rows = await query(pg, f"""select distinct on(product_id) product_id,
        coalesce(nullif(category_code,''),category_id::text),brand,price
        from catalog.product_history where product_id=any(%s::bigint[]) and {t}<=%s
        order by product_id,{t} desc,{f} desc,{r} desc""", (keys,at))
    if len(rows) != len(keys):
        raise ValueError("Missing product history")
    for k,cat,brand,price in rows:
        state.metadata[k]=dict(category=cat,brand=brand or "",price=float(price or 0) or None)
    neighbors={}
    rows = await query(pg, """select n.source_item_id,n.neighbor_item_id,n.similarity
        from rec.item_neighbor n join rec.recommendation_relation_version v using(retriever_version)
        where v.state='ready' and v.train_cutoff_at<%s and v.retriever_version=%s
        and n.source_item_id=any(%s::bigint[]) order by n.source_item_id,n.neighbor_rank""",(at,version,seeds))
    for k,other,score in rows:
        neighbors.setdefault(k,[]).append((other,float(score)))
    return neighbors
