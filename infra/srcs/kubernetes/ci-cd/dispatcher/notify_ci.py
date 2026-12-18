"""One bounded, mention-free CI summary. Only the Jenkins post step binds the secret."""
import json
import os
from pathlib import Path
import re
import sys
from http.client import HTTPSConnection

REPO = "https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM"
RESULTS = {"SUCCESS": ("성공", 0x36B37E), "FAILURE": ("실패", 0xD83C3E),
           "ABORTED": ("중단", 0x87909F), "UNSTABLE": ("불안정", 0xF0AB00)}


def payload(env, plan):
    sha = env["CI_REVISION"]
    if not re.fullmatch("[0-9a-f]{40}", sha) or (plan and plan["head"] != sha):
        raise ValueError("Invalid revision")
    status, color = RESULTS.get(env["NOTICE_RESULT"], ("미확정", 0x87909F))
    fields = []

    def field(title, value):
        fields.append({"name": title, "value": (value[:999] + "…" if len(value) > 1000 else value) or "없음"})

    files = plan.get("files", [])
    if plan:
        sample = [re.sub(r"[^\w./-]", "＿", name)[:110] for name in files[:5]]
        if len(files) > 5:
            sample.append(f"외 {len(files)-5}개 · 전체 목록은 plan.json 참고")
        field(f"변경 파일 {len(files)}개", "\n".join(sample))
        field("검사 대상", ", ".join(plan["ci"]["checks"]))
    else:
        field("변경 파일", "계획 생성 전 종료")
    field("통과한 검사", env["NOTICE_PASSED"])
    field("마지막 단계", env["NOTICE_STEP"])
    published = []
    for key in env["NOTICE_PUSHED"].split():
        tag = plan["tags"][key].split(":")[-1]
        if not re.fullmatch(r"[a-z0-9-]+-sha-(?:[0-9a-f]{7}|[0-9a-f]{40})", tag):
            raise ValueError("Invalid tag")
        if not tag.endswith("-sha-" + (sha if key == "ml" else sha[:7])):
            raise ValueError("Published tag and checkout differ")
        published.append(tag)
    field("Docker Hub 게시 확인", "\n".join(published) or "게시 확인된 이미지 없음")
    field("배포 후보", env["NOTICE_CANDIDATE"])
    card = {"title": f"CI {status} · dev · #{env['BUILD_NUMBER']}", "color": color,
            "description": f"[커밋 {sha[:7]}]({REPO}/commit/{sha})", "fields": fields}
    return {"allowed_mentions": {"parse": []}, "embeds": [card]}


def send(url, card):
    match = re.fullmatch(r"https://(discord(?:app)?\.com)(/api/webhooks/[0-9]+/[A-Za-z0-9_.-]+)", url)
    if not match:
        raise ValueError("Invalid Discord endpoint")
    conn = HTTPSConnection(match[1], timeout=8)
    try:
        conn.request("POST", match[2] + "?wait=true", json.dumps(card).encode(),
                     {"Content-Type": "application/json"})
        if conn.getresponse().status not in (200, 204):
            raise RuntimeError("Discord rejected notification")
    finally:
        conn.close()


if __name__ == "__main__":
    try:
        plan = json.loads(Path(".ci-results/plan.json").read_bytes()) if os.environ["NOTICE_PLAN"] == "true" else {}
        send(os.environ["CI_DISCORD_WEBHOOK"], payload(os.environ, plan))
    except Exception:
        sys.exit("CI notification failed. Check credential, summary and Discord availability.")
