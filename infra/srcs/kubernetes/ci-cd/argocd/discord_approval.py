"""Wait for a single Discord decision on the current Jenkins CD candidate."""
import asyncio
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import sys
from datetime import datetime, timezone

OUT = Path(".ci-results")
WAIT_SECONDS = 60 * 60
APPROVAL_TTL = 6 * 60 * 60


def load_request(out, *, display=False):
    candidate_bytes = (out / "candidate.json").read_bytes()
    plan_bytes = (out / "plan.json").read_bytes()
    candidate = json.loads(candidate_bytes)
    plan = json.loads(plan_bytes)
    revision = plan["commit"]
    if not re.fullmatch("[0-9a-f]{40}", revision) or candidate["commit"] != revision:
        raise ValueError("Candidate and plan revision differ")
    if candidate.get("gitops_revision") != plan.get("gitops_revision"):
        raise ValueError("Candidate and plan GitOps baselines differ")
    # Display metadata comes from the same candidate bytes bound to this decision.
    if display:
        plan = dict(plan, ci_checks=candidate.get("checks", []))
        report = out / "recovery-review.json"
        if report.is_file():
            review = json.loads(report.read_bytes())
            digest = sha256(json.dumps(json.loads(plan_bytes), sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            if review["plan_hash"] != digest:
                raise ValueError("Recovery review does not match approval")
            plan["recovery_review_required"] = review["recovery_review_required"]
    return plan, {
        "commit": revision,
        "candidate_sha256": sha256(candidate_bytes).hexdigest(),
        "plan_sha256": sha256(plan_bytes).hexdigest(),
    }


def ids(value):
    parts = value.split(",")
    if not all(re.fullmatch("[1-9][0-9]{16,19}", item.strip()) for item in parts):
        raise ValueError("Invalid Discord ID configuration")
    return {int(item) for item in parts}


def approver_ids(env):
    primary, = ids(env.get("CD_DISCORD_PRIMARY_APPROVER_ID", ""))
    extra = env.get("CD_DISCORD_APPROVER_IDS", "").strip()
    return {primary} | (ids(extra) if extra else set())


def verify(out):
    plan, expected = load_request(out)
    record = json.loads((out / "discord-approval.json").read_bytes())
    if (record.get("decision") != "approve" or record.get("build") != os.environ["BUILD_NUMBER"] or
            any(record.get(key) != value for key, value in expected.items())):
        raise ValueError("The current plan lacks matching approval")
    if (record.get("user_id") not in approver_ids(os.environ)
            or str(record.get("guild_id")) != os.getenv("CD_DISCORD_GUILD_ID")
            or str(record.get("channel_id")) != os.getenv("CD_DISCORD_CHANNEL_ID")):
        raise ValueError("Discord approval is outside the configured scope")
    timestamp = datetime.fromisoformat(record.get("time", ""))
    if timestamp.tzinfo is None or not 0 <= (datetime.now(timezone.utc) - timestamp).total_seconds() < APPROVAL_TTL:
        raise ValueError("Discord approval is outside the allowed time window")
    return plan


def make_view(discord, guild_id, channel_id, approvers):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + WAIT_SECONDS
    lock = asyncio.Lock()
    nonce = secrets.token_hex(16)

    class ApprovalView(discord.ui.View):
        def __init__(self):
            super().__init__(timeout=WAIT_SECONDS)
            self.message = None
            self.decision = loop.create_future()
            for action, label, style in (
                ("approve", "배포 승인", discord.ButtonStyle.success),
                ("reject", "배포 거절", discord.ButtonStyle.danger),
            ):
                button = discord.ui.Button(label=label, style=style, custom_id=f"cd:{nonce}:{action}")
                button.callback = self.callback_for(action)
                self.add_item(button)

        def callback_for(self, action):
            async def callback(interaction):
                if (self.message is None or interaction.message is None or
                        interaction.message.id != self.message.id or interaction.channel_id != channel_id or
                        interaction.guild_id != guild_id or interaction.user.id not in approvers or
                        interaction.user.bot):
                    await interaction.response.send_message("이 요청에 응답할 권한이 없습니다.", ephemeral=True)
                    return
                async with lock:
                    if self.decision.done() or loop.time() >= deadline:
                        await interaction.response.send_message("이미 종료된 요청입니다.", ephemeral=True)
                        return
                    await interaction.response.defer()
                    if not self.decision.done() and loop.time() < deadline:
                        self.decision.set_result((action, interaction.user.id, interaction.id))
            return callback

        async def on_timeout(self):
            if not self.decision.done():
                self.decision.set_result(("expired", None, None))

    return ApprovalView()


def approval_fields(plan):
    if plan.get("kind") in ("config-review", "config-release"):
        label = "검토 대상" if plan["kind"] == "config-review" else "배포 대상"
        url = "https://github.com/seonghyeonjo2/MLO01-FINAL-5TEAM-GitOps/compare/"
        link = url + plan["gitops_revision"] + "..." + plan["proposal"]
        return label, ", ".join(sorted(plan["applications"])), (
            "✅ 설정 렌더링 및 변경 비교\\n"
            f"[설정 변경 {len(plan['paths'])}개 보기]({link})")

    targets = []
    for app, item in sorted(plan["applications"].items()):
        if item["action"] not in ("sync", "guarded"):
            continue
        names = sorted(item["images"])
        if item.get("dags"):
            names.append("Airflow DAG")
        targets.extend(names or [app])
    if plan.get("suspended_operator"):
        targets.append("Spark Operator (중지 상태 유지)")

    checks = set(plan.get("ci_checks", []))
    passed = []
    if checks:
        passed.append("공통 검사")
    for key, label in (
        ("frontend", "프론트 · 상품 조회, 화면, 장바구니, PostgreSQL"),
        ("backend", "백엔드 · 추천, 구매 전환, 화면 상태, 쿠폰"),
        ("conversion-worker", "구매 전환 요청 워커"),
        ("ml", "ML · 추천 순위, 순위 선택, 구매 전환 학습"),
        ("airflow-task", "Airflow 일 배치"),
        ("spark", "피드백 적재"),
    ):
        if key in checks:
            passed.append(label)
    if checks & {"airflow", "airflow-task", "ml"}:
        passed.append("재생·재학습 검사")
    if checks & {"spark", "spark-decision", "redis-consumer", "day-close", "data-pipeline"}:
        passed.append("체크포인트·Delta 경로, Spark 메모리, 품질 요약")
    if checks & {"monitoring", "redis-consumer"}:
        passed.append("Redis 소비 지연 검사")
    return ("배포 대상", ", ".join(targets) or "없음",
            "\\n".join("✅ " + label for label in passed) or "CI 검사 기록 없음")


def add_fields(embed, plan):
    label, targets, passed = approval_fields(plan)
    embed.add_field(name=label, value=targets, inline=False)
    embed.add_field(name="통과한 검사", value=passed, inline=False)
    held = plan.get("recovery_review_required", [])
    if held:
        embed.add_field(name="복구 조합 확인 전 배포 보류", value=", ".join(held)[:1024], inline=False)


async def ask(discord, env, plan, binding):
    channel_id, = ids(env["CD_DISCORD_CHANNEL_ID"])
    guild_id, = ids(env["CD_DISCORD_GUILD_ID"])
    approvers = approver_ids(env)
    ordered = sorted(approvers)
    mentions = " ".join(f"<@{user_id}>" for user_id in ordered)
    content = f"{mentions}\n1시간 안에 응답해 주세요."
    if len(ordered) > 100 or len(content) > 2000:
        raise ValueError("Too many Discord approvers for one request")
    client = discord.Client(intents=discord.Intents.none(), allowed_mentions=discord.AllowedMentions.none())

    async def request():
        async with asyncio.timeout(30):
            await client.wait_until_ready()
            channel = await client.fetch_channel(channel_id)
            if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild_id:
                raise ValueError("Unexpected Discord channel")
            config = plan.get("kind") in ("config-review", "config-release")
            purpose = "설정 검토 승인 (배포 없음)" if config else "배포 승인 요청"
            if plan.get("kind") == "config-release":
                purpose = "설정 배포 승인 요청"
            embed = discord.Embed(title=purpose, color=0xF0AB00)
            add_fields(embed, plan)
            view = make_view(discord, guild_id, channel_id, approvers)
            if plan.get("kind") == "config-review":
                for button in view.children:
                    button.label = button.label.replace("배포", "설정")
            allowed = discord.AllowedMentions(
                everyone=False, roles=False, users=[discord.Object(id=user_id) for user_id in ordered],
                replied_user=False,
            )
            view.message = await channel.send(content, embed=embed, view=view, allowed_mentions=allowed)
        try:
            result = await asyncio.wait_for(asyncio.shield(view.decision), WAIT_SECONDS)
        except TimeoutError:
            if not view.decision.done():
                view.decision.cancel()
            result = ("expired", None, None)
        view.stop()
        decision, user, interaction_id = result
        label = {"approve": "배포 승인", "reject": "배포 거절", "expired": "승인 요청 만료"}[decision]
        if plan.get("kind") == "config-review":
            label = label.replace("배포", "설정 검토")
        try:
            async with asyncio.timeout(8):
                await view.message.edit(content=label, view=None)
        except (discord.HTTPException, TimeoutError):
            print("Discord 버튼 상태를 갱신하지 못했습니다.")
        return dict(binding, decision=decision, user_id=user, interaction_id=interaction_id,
                    guild_id=guild_id, channel_id=channel_id, message_id=view.message.id,
                    build=env["BUILD_NUMBER"], time=datetime.now(timezone.utc).isoformat())

    async with client:
        gateway = asyncio.create_task(client.start(env["CD_DISCORD_BOT_TOKEN"], reconnect=False))
        pending = asyncio.create_task(request())
        try:
            done, _ = await asyncio.wait((gateway, pending), return_when=asyncio.FIRST_COMPLETED)
            if gateway in done:
                raise RuntimeError("Discord gateway disconnected")
            return pending.result()
        finally:
            for task in (gateway, pending):
                task.cancel()
            await asyncio.gather(gateway, pending, return_exceptions=True)


def main():
    if sys.argv[1:] == ["verify"]:
        verify(OUT)
        return
    if sys.argv[1:] != ["request"]:
        raise ValueError("Unknown approval command")
    import discord

    plan, binding = load_request(OUT, display=True)
    record = asyncio.run(ask(discord, os.environ, plan, binding))
    with (OUT / "discord-approval.json").open("x", encoding="utf8") as file:
        json.dump(record, file, indent=2)
    if record["decision"] != "approve":
        sys.exit("Discord deployment approval: " + record["decision"])


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit("Discord deployment approval failed. Check settings, connection and release plan.")
