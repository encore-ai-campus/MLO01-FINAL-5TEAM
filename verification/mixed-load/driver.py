"""Isolated open-loop HTTP driver. No remote targets by default."""

import asyncio
import collections
import html
import json
import os
import re
import time
import uuid
from pathlib import Path

import aiohttp
import redis.asyncio as redis
from capacity import LIMITS, POOL, RATES, reserve

PRODUCTS = "1005115 1004870 4804056 1004741 1004836 1002544 1004873 1004739 1005160 1004856".split()


def connector():
    budget = reserve()
    if budget:
        log("nofile", *budget)
    return aiohttp.TCPConnector(**POOL)


PHASES = [
    ("base", 0.25, 300),
    ("half", 0.5, 150),
    ("target1", 1, 150),
    ("hold", 1, 600),
    ("reduce", 0.25, 300),
    ("idle", 0, 300),
]


def uid():
    return str(uuid.uuid4())


def log(*args):
    print("#", json.dumps([time.time(), *args]), flush=True)


def headers(ctx, x=None, popular=False):
    pos = dict(run_id=RUN, partition=x["partition"], offset=x["offset"]) if x else None
    h = {
        "X-Recommendation-Context": ctx,
        "X-Action-Checkpoint": json.dumps(
            dict(pending=False, last_action_position=pos)
        ),
    }
    if popular:
        h.update(
            {
                "X-Recommendation-Mode": "popular",
                "X-Recommendation-Purpose": "home_popular",
            }
        )
    return h


class Driver:
    def __init__(self, http, db, origin):
        self.http, self.db, self.origin = http, db, origin
        self.stats = collections.Counter()
        self.active = collections.Counter()
        self.peak = collections.Counter()
        self.seq = collections.Counter()
        self.tasks = set()
        self.slots = collections.deque(maxlen=1500)
        self.lists = []
        self.stop = None
        self.guard_lock = asyncio.Lock()
        self.valid_until = 0
        self.retry_at = 0
        self.first_error = None
        self.last_stamp = None

    async def guard(self, full=False):
        async with self.guard_lock:
            now = time.monotonic()
            if not full and now < self.valid_until:
                return self.last_stamp
            if now < self.retry_at:
                return None
            try:
                status, run, stamp = await self.db.hmget(
                    "rec:clock:current", "status", "replay_run_id", "replay_time_utc"
                )
                if status != "replaying" or run != RUN or not stamp:
                    raise RuntimeError("clock mismatch or paused")
                if (
                    full
                    and (await self.db.info("memory"))["used_memory"] >= 700 * 1024**2
                ):
                    raise RuntimeError("memory limit")
            except (redis.TimeoutError, redis.ConnectionError, TimeoutError) as e:
                self.valid_until = 0
                self.first_error = self.first_error or now
                self.retry_at = time.monotonic() + 0.5
                self.stats["guard_errors"] += 1
                log("clock_wait", type(e).__name__)
                if now - self.first_error > 90:
                    raise
                return None
            self.first_error = None
            self.valid_until = now + 0.1
            self.last_stamp = stamp
            return stamp

    async def refresh(self):
        try:
            await self.guard(True)
        except Exception as e:
            self.stop = self.stop or e

    async def call(self, c, path, kind, data=None, extra=None):
        h = {
            "Host": "frontend",
            "User-Agent": "mix67",
            "Referer": "http://frontend/store/",
            "Cookie": "; ".join(k + "=" + v for k, v in c.items()),
            "X-Request-ID": uid(),
            **(extra or {}),
        }
        if data is not None:
            h["X-CSRFToken"] = c.get("local_cart_csrf", "")
        if not await self.guard():
            self.stats["guard_unsent_" + kind] += 1
            return {}
        if self.stop:
            raise RuntimeError("stopped")
        t = time.time()
        code, j = 0, {}
        try:
            async with self.http.request(
                "GET" if data is None else "POST",
                self.origin + path,
                headers=h,
                json=data,
                allow_redirects=False,
            ) as res:
                code = res.status
                c.update({k: v.value for k, v in res.cookies.items()})
                raw = await res.read()
                if path.startswith("/store/"):
                    contexts = re.findall('data-context="([^"]+)"', raw.decode())
                    if contexts:
                        j["ctx"] = html.unescape(contexts[-1])
                else:
                    j = json.loads(raw)
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            j = dict(error=type(exc).__name__)
        self.stats["attempt_" + kind] += 1
        if code != 200 or j.get("error"):
            self.stats["error_" + kind] += 1
        if "items" not in j and j.get("recommendations"):
            j["items"] = [{"item_id": p} for p in j["recommendations"]]
        if kind == "view" and (code != 200 or j.get("event_id") != data["event_id"]):
            print("FAILID", t, code, data["event_id"])
        print(
            json.dumps(
                [
                    t,
                    kind,
                    code,
                    round((time.time() - t) * 1000, 2),
                    j.get("request_id"),
                    j.get("is_fallback"),
                    j.get("fallback_reason"),
                    len(j.get("items") or []),
                    j.get("status"),
                    j.get("event_id"),
                    j.get("offset"),
                    j.get("partition"),
                    j.get("error"),
                ]
            )
        )
        if (
            kind == "personal"
            and len(j.get("items") or []) == 10
            and j["items"][9].get("is_exploration")
        ):
            print("DRAW", t, j.get("request_id"))
        return j

    async def prepare(self, i):
        c, p = {}, PRODUCTS[i % len(PRODUCTS)]
        j = await self.call(c, "/store/products/" + p + "/", "page")
        if j.get("ctx") and "web_session_id" in c and "local_cart_csrf" in c:
            self.slots.append(dict(c=c, p=p, ctx=j["ctx"], seq=0, x=None, busy=False))
            self.stats["created"] += 1
        else:
            self.stats["invalid_page"] += 1

    async def home(self, c, x):
        ctx = (await self.call(c, "/store/home/", "homePage")).get("ctx")
        if not ctx:
            self.stats["invalid_home"] += 1
            return
        await self.call(
            c, "/api/recommendations/", "popular", extra=headers(ctx, x, True)
        )
        h = headers(ctx, x)
        until = time.perf_counter() + 10
        while time.perf_counter() < until:
            r = await self.call(c, "/api/screen/reflection/", "reflection", extra=h)
            if r.get("status") == "applied":
                if r.get("coupon_token"):
                    await self.call(
                        c,
                        "/api/screen/coupon/",
                        "coupon",
                        {},
                        dict(h, **{"X-Coupon-Context": r["coupon_token"]}),
                    )
                j = await self.call(c, "/api/recommendations/", "personal", extra=h)
                if len(j.get("items") or []) >= 10 and j["items"][9].get(
                    "is_exploration"
                ):
                    a = j["items"][9]
                    base = dict(
                        impression_id=a["impression_id"],
                        raw_session_id="web-" + c["web_session_id"],
                        product_id=str(a["item_id"]),
                        position=10,
                        request_id=j["request_id"],
                        is_exploration=True,
                        exploration_token=a["exploration_token"],
                    )
                    await self.call(
                        c,
                        "/api/feedback/impression/",
                        "impression",
                        dict(
                            base,
                            log_id=a["impression_id"],
                            is_fallback=False,
                            rec_model_version=j["rec_model_version"],
                        ),
                    )
                    await self.call(
                        c, "/api/feedback/click/", "click", dict(base, log_id=uid())
                    )
                return
            await asyncio.sleep(0.4)
        self.stats["expired"] += 1

    def pick(self, kind):
        if kind == "detail":
            return self.slots[(self.seq[kind] * 17) % len(self.slots)]
        for cap in [4, 12] if kind == "view" else [12]:
            for _ in range(len(self.slots)):
                self.seq[kind + "_cursor"] += 1
                s = self.slots[self.seq[kind + "_cursor"] % len(self.slots)]
                if kind == "view" and not s["busy"] and s["seq"] < cap:
                    s["busy"] = True
                    return s
                if kind == "home" and s["x"]:
                    return s
        return None

    async def perform(self, kind, i, slot):
        try:
            if kind == "new":
                return await self.prepare(i)
            if kind == "list":
                c, ctx = self.lists[i % len(self.lists)]
                return await self.call(
                    c.copy(), "/api/recommendations/", kind, extra=headers(ctx)
                )
            c, x = slot["c"].copy(), slot["x"]
            if kind == "detail":
                return await self.call(
                    c, "/api/recommendations/", kind, extra=headers(slot["ctx"], x)
                )
            if kind == "home":
                return await self.home(c, x)
            slot["seq"] += 1
            data = dict(
                event_id="web:" + uid(),
                sequence=slot["seq"],
                product_id=slot["p"],
                raw_session_id="web-" + c["web_session_id"],
            )
            j = await self.call(c, "/api/behavior/view/", "view", data)
            if (
                j.get("event_id") == data["event_id"]
                and j.get("topic") == "rec_behavior"
                and j.get("replay_run_id") == RUN
            ):
                slot["x"] = j
            else:
                self.stats["badview"] += 1
        except Exception as exc:
            self.stop = self.stop or exc
        finally:
            if kind == "view":
                slot["busy"] = False
            self.active[kind] -= 1

    def launch(self, kind):
        self.seq[kind] += 1
        if self.active[kind] >= LIMITS[kind]:
            self.stats["unsent_" + kind] += 1
            return
        slot = None if kind in ("list", "new") else self.pick(kind)
        if slot is None and kind not in ("list", "new"):
            self.stats["no_slot_" + kind] += 1
            return
        self.active[kind] += 1
        self.peak[kind] = max(self.peak[kind], self.active[kind])
        task = asyncio.create_task(self.perform(kind, self.seq[kind], slot))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def run(self, phases):
        for _ in range(3):
            c = {}
            item = await self.call(c, "/store/", "listPage")
            self.lists.append((c, item["ctx"]))
        for i in range(0, LIMITS["view"], 10):
            await asyncio.gather(*(self.prepare(j) for j in range(i, i + 10)))
        if len(self.slots) < LIMITS["view"]:
            raise RuntimeError("not enough sessions")
        for _ in range(12):
            self.launch("view")
        await asyncio.gather(*self.tasks)
        if not any(s["x"] for s in self.slots):
            raise RuntimeError("missing warmup receipt")
        self.stats.clear()
        log("prepared", len(self.slots))
        for phase, mul, duration in phases:
            stamp = await self.guard(True)
            start = time.perf_counter()
            log("begin", phase, mul, duration, stamp)
            for tick in range(duration * 100):
                due = start + tick / 100
                await asyncio.sleep(max(0, due - time.perf_counter()))
                if self.stop:
                    raise self.stop
                if tick % 1000 == 0 and tick > 0:
                    self.tasks.add(task := asyncio.create_task(self.refresh()))
                    task.add_done_callback(self.tasks.discard)
                if (
                    tick % 100 == 0
                    and Path(os.environ.get("PAUSE_FILE", "/tmp/pause67")).exists()
                ):
                    raise RuntimeError("paused")
                if tick % 1000 == 0:
                    log(
                        "tick",
                        tick // 100,
                        dict(self.stats),
                        self.last_stamp,
                        dict(self.active),
                        len(self.slots),
                    )
                for k, rate in RATES.items():
                    n = int((tick + 1) * rate * mul / 100) - int(
                        tick * rate * mul / 100
                    )
                    if time.perf_counter() - due > 0.25:
                        self.stats["behind_" + k] += n
                    else:
                        for _ in range(n):
                            self.launch(k)
            await asyncio.sleep(max(0, start + duration - time.perf_counter()))
            log("end", phase, dict(self.stats))
        if self.tasks:
            await asyncio.gather(*self.tasks)
        if self.stop:
            raise self.stop
        log("done", dict(self.stats), dict(self.peak))


async def main():
    global RUN
    RUN = os.environ["RUN"]
    host = os.environ.get("WEB_HOST", "127.0.0.1")
    core = os.environ.get("CORE", "127.0.0.1")
    if not RUN or (host, core, RUN) != ("127.0.0.1", "127.0.0.1", "local-only"):
        if (
            not RUN.startswith("mix258-")
            or os.environ.get("CONFIRM_ISOLATED_RUN") != RUN
        ):
            raise SystemExit("Dedicated run ID and matching confirmation required")
    async with redis.Redis(
        host=core,
        port=int(os.environ["REDIS_PORT"]),
        decode_responses=True,
        socket_timeout=3,
    ) as db:
        async with aiohttp.ClientSession(
            connector=connector(),
            cookie_jar=aiohttp.DummyCookieJar(),
            timeout=aiohttp.ClientTimeout(total=6),
        ) as http:
            await Driver(
                http, db, "http://" + host + ":" + str(int(os.environ["WEB_PORT"]))
            ).run(PHASES)


if __name__ == "__main__":
    asyncio.run(main())
