import json
import os
import re
import ssl
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener


SERVICE_ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")
WEBHOOK_FILE = Path("/run/secrets/discord/url")
NAMESPACE = os.getenv("NOTIFIER_NAMESPACE", "kube-system")
TUNNEL_NAMESPACE = os.getenv("TUNNEL_NAMESPACE", "default")
STATE_PATH = f"/api/v1/namespaces/{NAMESPACE}/configmaps/team5-discord-notifier-state"
FEEDS = {
    "pods": "/api/v1/pods",
    "hpas": "/apis/autoscaling/v2/horizontalpodautoscalers",
}
WAITING_FAILURES = {
    "CrashLoopBackOff",
    "CreateContainerConfigError",
    "CreateContainerError",
    "ErrImagePull",
    "ImagePullBackOff",
    "RunContainerError",
}
QUICK_TUNNEL = re.compile(r"https://[a-z0-9][a-z0-9-]*\.trycloudflare\.com(?![a-z0-9.-])")
WEBHOOK_PATH = re.compile(r"/api/(?:v\d+/)?webhooks/\d+/[A-Za-z0-9_-]+")
WATCH_SECONDS = 5


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class WatchExpired(Exception):
    pass


class Kubernetes:
    def __init__(self):
        host = os.environ["KUBERNETES_SERVICE_HOST"]
        port = os.environ["KUBERNETES_SERVICE_PORT"]
        self.origin = f"https://{host}:{port}"
        tls = ssl.create_default_context(cafile=str(SERVICE_ACCOUNT / "ca.crt"))
        self.http = build_opener(HTTPSHandler(context=tls), NoRedirect())

    def request(self, path, params=None, patch=None):
        url = self.origin + path
        if params:
            url += "?" + urlencode(params)
        headers = {"Authorization": "Bearer " + (SERVICE_ACCOUNT / "token").read_text().strip()}
        data = None
        if patch is not None:
            headers["Content-Type"] = "application/merge-patch+json"
            data = json.dumps(patch).encode()
        request = Request(url, data=data, headers=headers, method="GET" if data is None else "PATCH")
        return self.http.open(request, timeout=12)

    def get(self, path, params=None):
        with self.request(path, params) as response:
            return json.load(response)

    def watch(self, path, version):
        params = {
            "watch": "true",
            "resourceVersion": version,
            "allowWatchBookmarks": "true",
            "timeoutSeconds": WATCH_SECONDS,
        }
        try:
            with self.request(path, params) as response:
                for line in response:
                    if not line.strip():
                        continue
                    event = json.loads(line)
                    if event["type"] == "ERROR":
                        if event["object"].get("code") == 410:
                            raise WatchExpired
                        raise RuntimeError("Kubernetes watch returned an error event")
                    yield event
        except HTTPError as error:
            if error.code == 410:
                raise WatchExpired from error
            raise


class State:
    def __init__(self, api):
        self.api = api
        config = api.get(STATE_PATH)
        self.version = config["metadata"]["resourceVersion"]
        self.value = json.loads(config.get("data", {}).get("state.json", "{}"))
        self.value.setdefault("outbox", [])

    def save(self):
        patch = {
            "metadata": {"resourceVersion": self.version},
            "data": {"state.json": json.dumps(self.value, ensure_ascii=False, separators=(",", ":"))},
        }
        with self.api.request(STATE_PATH, patch=patch) as response:
            self.version = json.load(response)["metadata"]["resourceVersion"]

    def add(self, message):
        self.value["outbox"].append(message)


def webhook_url(value):
    parts = urlsplit(value)
    if (
        parts.scheme != "https"
        or parts.netloc not in {"discord.com", "discordapp.com"}
        or not WEBHOOK_PATH.fullmatch(parts.path)
        or parts.query
        or parts.fragment
    ):
        raise ValueError("Discord webhook must be an HTTPS Discord webhook URL")
    return urlunsplit(("https", "discord.com", parts.path, "wait=true", ""))


def send_outbox(state, endpoint, http):
    pending = state.value["outbox"]
    # Old versions may have queued normal pod events before a rollout.
    lifecycle_prefixes = ("```diff\n+ 파드 생성 · ", "```diff\n- 파드 삭제 · ",
                          "➕ **파드 생성** · ", "➖ **파드 삭제** · ")
    remaining = [message for message in pending if not message.startswith(lifecycle_prefixes)]
    if remaining != pending:
        pending[:] = remaining
        state.save()
    while pending:
        batch = []
        for message in pending:
            if len("\n\n".join(batch + [message])) > 1850:
                break
            batch.append(message)
        payload = {"username": "K8s 운영", "content": "\n\n".join(batch), "allowed_mentions": {"parse": []}}
        request = Request(
            endpoint, data=json.dumps(payload).encode(), method="POST",
            headers={"Content-Type": "application/json", "User-Agent": "team5-kubernetes-notifier"},
        )
        with http.open(request, timeout=10) as response:
            delivery = json.load(response)
            if not delivery.get("id"):
                raise RuntimeError("Discord did not confirm delivery")
        del pending[:len(batch)]
        state.save()
        print(f"Discord confirmed delivery of {len(batch)} event(s)", flush=True)


def pod_failures(obj):
    status = obj.get("status", {})
    deleting = obj["metadata"].get("deletionTimestamp")
    if status.get("phase") == "Failed" and status.get("reason") not in {None, "Error"} and not deleting:
        reason = status["reason"]
        yield f"pod:{reason}", reason
    for container in status.get("initContainerStatuses", []) + status.get("containerStatuses", []):
        name = container["name"]
        current = container.get("state", {})
        previous = container.get("lastState", {})
        terminated = current.get("terminated") or previous.get("terminated")
        if terminated and (terminated.get("exitCode", 0) != 0 or terminated.get("reason") == "OOMKilled"):
            reason = terminated.get("reason") or "종료"
            code = terminated.get("exitCode", "?")
            if deleting and code in {137, 143} and reason != "OOMKilled":
                continue
            occurrence = terminated.get("containerID") or terminated.get("finishedAt") or container.get("restartCount", 0)
            yield f"{name}:exit:{occurrence}:{reason}", f"{name} · {reason} · 종료 코드 {code}"
        elif current.get("waiting", {}).get("reason") in WAITING_FAILURES:
            reason = current["waiting"]["reason"]
            phase = "ImagePull" if reason in {"ErrImagePull", "ImagePullBackOff"} else reason
            occurrence = container.get("restartCount", 0)
            yield f"{name}:waiting:{phase}:{occurrence}", f"{name} · {reason}"


def pod_update(obj, previous, kind, add, announce):
    meta = obj["metadata"]
    labels = meta.get("labels", {})
    if labels.get("app") == "team5-discord-notifier":
        return None
    name = meta["name"]
    namespace = meta["namespace"]
    owner = next(iter(meta.get("ownerReferences", [])), {})
    workload = labels.get("app.kubernetes.io/name") or labels.get("app") or owner.get("name") or name

    seen = list((previous or {}).get("seen", []))
    for key, detail in pod_failures(obj):
        if key not in seen:
            if announce:
                add(f"🔴 **[{workload}] 파드 오류**\n"
                    f"상세 · {detail}\n"
                    f"대상 · `{namespace}/{name}`\n"
                    f"확인 · `kubectl -n {namespace} describe pod {name}`")
            seen.append(key)
    if kind == "DELETED":
        return None
    return {"name": name, "namespace": namespace, "seen": seen[-32:]}


def hpa_update(obj, previous, kind, add, announce):
    if kind == "DELETED":
        return None
    meta = obj["metadata"]
    status = obj.get("status", {})
    target = obj["spec"]["scaleTargetRef"]["name"]
    desired = status.get("desiredReplicas", status.get("currentReplicas"))
    scaled_at = status.get("lastScaleTime")
    if announce and previous and scaled_at and scaled_at != previous.get("scaled_at"):
        old = previous.get("desired")
        if desired is not None and desired != old:
            if old is None:
                summary, counts = "🔄 **HPA 조정**", f"목표 {desired}개"
            else:
                summary = "📈 **HPA 확장**" if desired > old else "📉 **HPA 축소**"
                counts = f"{old} → {desired}개"
            add(f"{summary} · `{meta['namespace']}/{target}` · {counts}")
    return {"desired": desired, "scaled_at": scaled_at}


def sync_feed(api, state, feed):
    path = FEEDS[feed]
    handler = pod_update if feed == "pods" else hpa_update
    checkpoint = state.value.get(feed)
    if checkpoint is not None:
        try:
            for event in api.watch(path, checkpoint["version"]):
                obj = event["object"]
                checkpoint["version"] = obj["metadata"]["resourceVersion"]
                kind = event["type"]
                if kind == "BOOKMARK":
                    continue
                uid = obj["metadata"]["uid"]
                objects = checkpoint["objects"]
                result = handler(obj, objects.get(uid), kind, state.add, announce=True)
                if result is None:
                    objects.pop(uid, None)
                else:
                    objects[uid] = result
            state.save()
            return
        except WatchExpired:
            pass

    snapshot = api.get(path)
    existing = (checkpoint or {}).get("objects", {})
    objects = {}
    for obj in snapshot["items"]:
        uid = obj["metadata"]["uid"]
        result = handler(obj, existing.get(uid), "SYNC", state.add, announce=checkpoint is not None)
        if result is not None:
            objects[uid] = result
    state.value[feed] = {"version": snapshot["metadata"]["resourceVersion"], "objects": objects}
    state.save()


def sync_tunnel(api, state, http):
    path = f"/api/v1/namespaces/{TUNNEL_NAMESPACE}/pods"
    pods = api.get(path, {"labelSelector": "app=cloudflared", "fieldSelector": "status.phase=Running"})["items"]
    pods = [pod for pod in pods if not pod["metadata"].get("deletionTimestamp")]
    if not pods:
        return
    current = max(pods, key=lambda pod: pod["metadata"]["creationTimestamp"])
    name = quote(current["metadata"]["name"], safe="")
    with api.request(f"{path}/{name}/log", {"container": "cloudflared", "tailLines": 300, "limitBytes": 65536}) as log:
        urls = QUICK_TUNNEL.findall(log.read(65536).decode(errors="replace"))
    previous = state.value.get("tunnel")
    if not urls or urls[-1] == previous:
        return
    address = urls[-1] + "/store/"
    try:
        with http.open(address, timeout=6) as response:
            if response.status != 200:
                return
    except (HTTPError, URLError, TimeoutError):
        return
    title = "쇼핑몰 주소 변경" if previous else "현재 쇼핑몰 주소"
    state.add(f"🔗 **{title}**\n{address}")
    state.value["tunnel"] = urls[-1]
    state.save()


def run():
    api = Kubernetes()
    http = build_opener(NoRedirect())
    waiting = False
    while True:
        try:
            value = WEBHOOK_FILE.read_text().strip() if WEBHOOK_FILE.is_file() else ""
            if not value:
                if not waiting:
                    print("Waiting for the Discord webhook Secret", flush=True)
                waiting = True
                time.sleep(5)
                continue
            waiting = False
            endpoint = webhook_url(value)
            state = State(api)
            send_outbox(state, endpoint, http)
            for feed in FEEDS:
                sync_feed(api, state, feed)
            sync_tunnel(api, state, http)
            send_outbox(state, endpoint, http)
            time.sleep(2)
        except HTTPError as error:
            delay = 5
            if error.code == 429:
                try:
                    delay = max(delay, min(120, int(float(error.headers.get("Retry-After", "5")))))
                except ValueError:
                    pass
            print(f"Notification loop retrying after HTTP {error.code}", flush=True)
            time.sleep(delay)
        except (OSError, ValueError, KeyError, RuntimeError) as error:
            print(f"Notification loop retrying after {type(error).__name__}", flush=True)
            time.sleep(5)


if __name__ == "__main__":
    run()
