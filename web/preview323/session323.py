"""Session binding for an internal trusted Django -> chat transport only."""
from redis.exceptions import WatchError, RedisError
from chat_state import fingerprint, pack, restore
import asyncio
import json
from datetime import datetime,timezone
from history323 import History,bind_live_session
from online_features import read_current_session,is_action_applied,read_session_features
from shopping import ITEMS,reply,AT
from resources323 import CATALOG
from daily323 import read_clock


class SessionStore:
    """Share chat turns across workers. A racing turn must never overwrite a reset."""
    ttl=1800

    async def snapshot(self, clock):
        if CATALOG is None:
            return None, AT, ITEMS, None
        try:
            active = await read_clock(clock)
        except (ValueError, RedisError, TimeoutError):
            active = None
        at = active[1] if active else datetime.now(timezone.utc)
        items, info = await asyncio.to_thread(CATALOG.select, at, allow_stats=bool(active))
        return active and active[0], at, items, info

    async def respond(self,d,client,pg,policy,version,clock=None,*,until=None):
        if client.connection_pool.connection_kwargs.get("db")!=1:
            raise ValueError("Live feature DB required")
        key="rec:chat:v1:"+fingerprint(d["browser"])
        current_key="rec:feat:current_session:"+d["browser"]
        if d.get("reset"):
            # A tombstone also invalidates a first turn whose key didn't exist yet.
            await client.set(key,"",ex=self.ttl)
            return 200,{"reset":True}
        run, at, items, info = await self.snapshot(clock)
        if CATALOG is not None:
            d = dict(d, scope=fingerprint(d["scope"], run))
        try:
            async with client.pipeline(transaction=True) as pipe:
                await pipe.watch(key,current_key)
                value=await pipe.get(key)
                if value and CATALOG is not None:
                    last = json.loads(value).get("replay_at")
                    if not last or datetime.fromisoformat(last) > at:
                        value = None
                bound=await self.bind(d,client,pg,policy,version,value,items)
                if bound is None:
                    return 409,{"code":"action_pending"}
                chat,owner=bound
                result=await asyncio.to_thread(reply,chat,d["question"],items,at,info,until=until)
                by_id = {p["id"]:p for p in items}
                result["products"] = [{k:by_id[key][k] for k in ("id","brand","label","price")}
                                      for key in result.get("ids", [])]
                pipe.multi()
                saved = pack(chat,owner)
                if CATALOG is not None:
                    saved = json.dumps(dict(json.loads(saved), replay_at=at.isoformat()))
                pipe.set(key,saved,ex=self.ttl)
                await pipe.execute()
                return 200,result
        except WatchError:
            return 409,{"code":"chat_changed"}

    async def bind(self,d,client,pg,policy,version,value,items):
        now=datetime.now(timezone.utc)
        browser,user,scope=d["browser"],d["user"],d["scope"]
        current=await read_current_session(client,browser,replay_run_id=None)
        if d["position"]:
            pos=current and current["processed_position"]
            ack=d["position"]
            if not pos or ack["run_id"] is not None or not is_action_applied(pos,dict(ack,run_id=pos["run_id"])):
                return None
        sid=current["session_id"] if current else None
        identity=(sid,user,browser)
        owner=fingerprint(scope,sid,user)
        chat=restore(value,owner,identity)
        if sid:
            if not await bind_live_session(chat,client,pg,identity,items,policy,version,now):
                return None
        else:
            if chat._identity!=identity:
                chat.end()
            chat._identity=identity
            # An empty ID cannot name an accepted event. Only read purchases.
            entry=await read_session_features(client,"",user,"1",now.isoformat(),
                                              replay_run_id=None,raw_session_id=browser)
            excluded=set(entry["browser_purchases"])
            excluded.update((entry["purchase_history"] or {}).get("items",{}))
            chat.history=History({},excluded,0,0)
        if current!=await read_current_session(client,browser,replay_run_id=None):
            chat.end()
            return None
        return chat,owner
