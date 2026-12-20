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
WAIT_SECONDS = 600


def load_request(out):
    candidate_bytes = (out / "candidate.json").read_bytes()
    plan_bytes = (out / "plan.json").read_bytes()
    candidate = json.loads(candidate_bytes)
    plan = json.loads(plan_bytes)
    revision = plan["commit"]
    if not re.fullmatch("[0-9a-f]{40}", revision) or candidate["commit"] != revision:
        raise ValueError("Candidate and plan revision differ")
    if candidate.get("gitops_revision") != plan.get("gitops_revision"):
        raise ValueError("Candidate and plan GitOps baselines differ")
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
    _, expected = load_request(out)
    record = json.loads((out / "discord-approval.json").read_bytes())
    if (record["decision"] != "approve" or record["build"] != os.environ["BUILD_NUMBER"] or
            any(record[key] != value for key, value in expected.items())):
        raise ValueError("The current plan lacks matching approval")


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


async def ask(discord, env, plan, binding):
    channel_id, = ids(env["CD_DISCORD_CHANNEL_ID"])
    guild_id, = ids(env["CD_DISCORD_GUILD_ID"])
    approvers = approver_ids(env)
    ordered = sorted(approvers)
    mentions = " ".join(f"<@{user_id}>" for user_id in ordered)
    content = f"{mentions}\n10분 안에 응답해 주세요."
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
                purpose = "설정 배포 승인 요청 (승인 시 GitOps main 반영)"
            embed = discord.Embed(title=f"{purpose} · #{env['BUILD_NUMBER']}", color=0xF0AB00)
            embed.add_field(name="dev 커밋", value=binding["commit"], inline=False)
            if "gitops_revision" in plan:
                embed.add_field(name="GitOps 기준 커밋", value=plan["gitops_revision"], inline=False)
            embed.add_field(name="배포 계획 SHA-256", value=binding["plan_sha256"], inline=False)
            if config:
                url = "https://github.com/seonghyeonjo2/MLO01-FINAL-5TEAM-GitOps/compare/"
                embed.add_field(name="검토 대상", value=", ".join(sorted(plan["applications"])), inline=False)
                embed.add_field(name="설정 변경 " + str(len(plan["paths"])) + "개",
                                value=url + plan["gitops_revision"] + "..." + plan["proposal"], inline=False)
            for name, item in plan["applications"].items():
                if item["action"] in ("sync", "guarded"):
                    versions = "\n".join(f"{target}  {ref}" for target, ref in item["images"].items())
                    if item.get("dags"):
                        versions = "\n".join(filter(None, [versions] + [
                            f"{file}  {sha[:12]}" for file, sha in sorted(item["dags"].items())]))
                    embed.add_field(name=name, value=versions or "Git 설정 동기화", inline=False)
            if plan.get("suspended_operator"):
                embed.add_field(name="Spark Operator", value="중지 상태에서 변경을 준비합니다. 이미지 정보는 Jenkins 계획 파일을 확인하세요.", inline=False)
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

    plan, binding = load_request(OUT)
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
