"""Send one bounded CI summary with optional test-failure mentions."""
import json
import os
from pathlib import Path
import re
import sys
from http.client import HTTPException, HTTPSConnection

REPO_PATH = "encore-ai-campus/MLO01-FINAL-5TEAM"
REPO = f"https://github.com/{REPO_PATH}"
DISCORD_ID = re.compile(r"[1-9][0-9]{16,19}")
GITHUB_LOGIN = re.compile(r"[a-zA-Z0-9-]{1,39}(?:\[bot\])?")
RESULTS = {"SUCCESS": ("성공", 0x36B37E), "FAILURE": ("실패", 0xD83C3E),
           "ABORTED": ("중단", 0x87909F), "UNSTABLE": ("불안정", 0xF0AB00)}


def merged_pr(sha):
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("Invalid revision")
    conn = HTTPSConnection("api.github.com", timeout=5)
    try:
        conn.request("GET", f"/repos/{REPO_PATH}/commits/{sha}/pulls",
                     headers={"Accept": "application/vnd.github+json", "User-Agent": "team5-jenkins-ci"})
        response = conn.getresponse()
        if response.status != 200:
            return None
        matches = []
        for pr in json.load(response):
            if (pr.get("base", {}).get("ref") == "dev" and pr.get("merged_at") and
                    pr.get("merge_commit_sha") == sha):
                matches.append(pr)
        if len(matches) == 1:
            pr, = matches
            login = (pr.get("user") or {}).get("login", "")
            if GITHUB_LOGIN.fullmatch(login) and type(pr["number"]) is int and pr["number"] > 0:
                return pr["number"], login
        return None
    finally:
        conn.close()


def failure_mentions(env, sha):
    recipients = []
    owner = env.get("CI_DISCORD_TEST_FAILURE_CONTACT_ID", "").strip()
    if not DISCORD_ID.fullmatch(owner):
        return recipients, None
    step = env["NOTICE_STEP"]
    if (env["NOTICE_RESULT"] != "FAILURE" or
            not (step == "공통 검사" or step.startswith(("소스 테스트 ", "이미지 검사 "))) or
            step in env.get("NOTICE_PASSED", "").split(", ")):
        return recipients, None
    recipients.append(owner)
    try:
        pr = merged_pr(sha)
    except (OSError, HTTPException, ValueError, KeyError, AttributeError, TypeError):
        pr = None
    if pr:
        _, login = pr
        try:
            mapping = json.loads(env.get("CI_DISCORD_GITHUB_USER_MAP") or "{}")
            author = mapping.get(login.lower(), "") if isinstance(mapping, dict) else ""
            if isinstance(author, str) and DISCORD_ID.fullmatch(author) and author != owner:
                recipients.append(author)
        except ValueError:
            pass
    return recipients, pr


def failure_details(field, env):
    if env.get("NOTICE_FAILED") not in (None, "", "[:]"):
        field("실패·보류 서비스", env["NOTICE_FAILED"])
    field("마지막 단계", env["NOTICE_STEP"])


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
    # Jenkins withEnv removes variables when an empty list is joined.
    field("통과한 검사", env.get("NOTICE_PASSED", ""))
    failure_details(field, env)
    published = []
    for key in env.get("NOTICE_PUSHED", "").split():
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
    recipients, pr = failure_mentions(env, sha)
    if pr:
        number, login = pr
        field("관련 PR", f"[#{number}]({REPO}/pull/{number}) · {login}")
    result = {"allowed_mentions": {"parse": []}, "embeds": [card]}
    if recipients:
        result["content"] = " ".join(f"<@{user_id}>" for user_id in recipients) + " CI 검사에 실패했어요."
        result["allowed_mentions"]["users"] = recipients
    return result


def send(url, card):
    match = re.fullmatch(r"https://(discord(?:app)?\.com)(/api/webhooks/[0-9]+/[A-Za-z0-9_.-]+)", url)
    if not match:
        raise ValueError("Invalid Discord endpoint")
    conn = HTTPSConnection(match[1], timeout=8)
    try:
        conn.request("POST", match[2] + "?wait=true", json.dumps(card).encode(),
                     {"Content-Type": "application/json"})
        status = conn.getresponse().status
        if status not in (200, 204):
            raise RuntimeError(f"Discord HTTP {status:d}")
    finally:
        conn.close()


if __name__ == "__main__":
    stage = "plan"
    try:
        plan = json.loads(Path(".ci-results/plan.json").read_bytes()) if os.environ["NOTICE_PLAN"] == "true" else {}
        stage = "summary"
        card = payload(os.environ, plan)
        stage = "webhook"
        send(os.environ["CI_DISCORD_WEBHOOK"], card)
    except Exception as exc:
        # Never log request paths, payloads, credentials or raw exception text.
        reason = type(exc).__name__
        if isinstance(exc, RuntimeError) and re.fullmatch(r"Discord HTTP [1-5][0-9]{2}", str(exc)):
            reason = str(exc)
        sys.exit(f"CI notification failed. stage={stage} reason={reason}")
