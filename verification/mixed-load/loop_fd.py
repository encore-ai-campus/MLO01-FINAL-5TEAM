import asyncio
import collections
import contextlib
import json
import multiprocessing as mp
import os
import resource
import sys
import time
import uuid

import driver as m
from aiohttp import web


class Clock:
    async def hmget(self, *a):
        return "replaying", "local-only", "2019-11-17T13:00:00Z"

    async def info(self, *a):
        return {"used_memory": 1000}


def serve(pipe, delay):
    rows = []
    ids = set()
    events = set()
    ports = set()
    stats = collections.Counter()

    async def receive(r):
        h = r.headers
        rid = h["X-Request-ID"]
        ports.add(r.remote + str(r.transport.get_extra_info("peername")[1]))
        if rid in ids:
            stats["duplicate"] += 1
        ids.add(rid)
        p = r.path
        sid = r.cookies.get("web_session_id")
        wait = 0.005
        if p.startswith("/store/"):
            k = (
                "listPage"
                if p == "/store/"
                else "homePage"
                if p == "/store/home/"
                else "new"
            )
            res = web.Response(text=f'<main data-context="{k}"></main>')
            if not sid:
                res.set_cookie("web_session_id", uuid.uuid4().hex)
                res.set_cookie("local_cart_csrf", "csrf")
        else:
            if not sid or (r.method == "POST" and h.get("X-CSRFToken") != "csrf"):
                stats["invalid"] += 1
            k = p.split("/")[-2]
            j = {}
            if k == "view":
                x = await r.json()
                e = x["event_id"]
                if e in events:
                    stats["duplicate"] += 1
                events.add(e)
                if x["raw_session_id"] != "web-" + sid:
                    stats["invalid"] += 1
                j = dict(
                    event_id=e,
                    partition=0,
                    offset=len(events),
                    topic="rec_behavior",
                    replay_run_id="local-only",
                )
                wait = delay if len(events) > 12 else 0.01
            if k == "recommendations":
                k = {
                    "new": "detail",
                    "listPage": "list",
                    "homePage": "popular"
                    if "X-Recommendation-Mode" in h
                    else "personal",
                }[h["X-Recommendation-Context"]]
                j = dict(
                    request_id=rid,
                    rec_model_version="fake",
                    items=[
                        dict(
                            item_id=i + 1,
                            is_exploration=k == "personal" and i == 9,
                            impression_id=rid,
                            exploration_token="mock",
                        )
                        for i in range(10)
                    ],
                )
                wait = delay
            if k == "reflection":
                j = dict(status="applied", coupon_token="mock")
            res = web.json_response(j)
        rows.append((time.time(), k))
        await asyncio.sleep(wait)
        return res

    async def main():
        app = web.Application()
        app.router.add_route("*", "/{rest:.*}", receive)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        pipe.send(runner.addresses[0][1])
        while not pipe.poll():
            await asyncio.sleep(0.05)
        pipe.send((rows, stats, len(ports)))
        await runner.cleanup()

    asyncio.run(main())


async def run(delay, seconds):
    m.RUN = "local-only"
    a, b = mp.Pipe()
    proc = mp.get_context("fork").Process(target=serve, args=(b, delay), daemon=True)
    proc.start()
    port = a.recv()
    resource.setrlimit(resource.RLIMIT_NOFILE, (1024, 4096))
    meta = []
    m.log = lambda *v: meta.append((time.time(), *v))
    peak = 0

    async def monitor():
        nonlocal peak
        while True:
            peak = max(peak, len(os.listdir("/proc/self/fd")))
            await asyncio.sleep(0.05)

    async with m.aiohttp.ClientSession(
        connector=m.connector(),
        cookie_jar=m.aiohttp.DummyCookieJar(),
        timeout=m.aiohttp.ClientTimeout(total=6),
    ) as http:
        d = m.Driver(http, Clock(), f"http://127.0.0.1:{port}")
        task = asyncio.create_task(monitor())
        with open(os.devnull, "w") as null, contextlib.redirect_stdout(null):
            await d.run([("pilot", 1, seconds)])
        task.cancel()
    a.send(True)
    rows, st, ports = a.recv()
    proc.join(5)
    t = next(v[0] for v in meta if v[1] == "begin")

    def counts(lo, hi):
        return collections.Counter(k for at, k in rows if t + lo <= at < t + hi)

    print(
        json.dumps(
            dict(
                plan={
                    ("homePage" if k == "home" else k): int(v * seconds)
                    for k, v in m.RATES.items()
                },
                received=counts(0, seconds + 60),
                in_window=counts(0, seconds),
                by_10s=[counts(i, i + 10) for i in range(0, seconds, 10)],
                stats=d.stats,
                active=sum(d.active.values()),
                invalid=st["invalid"],
                duplicate=st["duplicate"],
                peak_fd=peak,
                ports=ports,
                nofile=meta[0][2:],
                peak=d.peak,
            )
        )
    )


if __name__ == "__main__":
    if sys.argv[1] == "low":
        resource.setrlimit(resource.RLIMIT_NOFILE, (1024, 1024))
        try:
            m.connector()
        except RuntimeError as e:
            assert "no load sent" in str(e)
            print(e)
        else:
            raise AssertionError
    else:
        asyncio.run(run(float(sys.argv[1]), int(sys.argv[2])))
