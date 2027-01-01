import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from test_release import ARGO
import discord_approval as approval
import gitops_main

try:
    import discord
except ImportError:
    discord = None


class ApprovalReceipt(unittest.TestCase):
    def test_only_matching_approved_plan_and_build(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, BUILD_NUMBER="24",
                CD_DISCORD_PRIMARY_APPROVER_ID="312345678901234567", CD_DISCORD_APPROVER_IDS="",
                CD_DISCORD_GUILD_ID="42", CD_DISCORD_CHANNEL_ID="43"):
            folder = Path(tmp)
            sha = "a" * 40
            (folder / "candidate.json").write_text(json.dumps({"commit": sha}))
            plan = folder / "plan.json"
            plan.write_text(json.dumps({"commit": sha, "applications": {}}))
            _, binding = approval.load_request(folder)
            receipt = folder / "discord-approval.json"
            for decision, build in (("reject", "24"), ("expired", "24"), ("approve", "23")):
                receipt.write_text(json.dumps(dict(binding, decision=decision, build=build)))
                with self.assertRaises(ValueError):
                    approval.verify(folder)
            now = datetime.now(timezone.utc)
            approved = dict(binding, decision="approve", build="24", user_id=312345678901234567,
                            guild_id=42, channel_id=43, time=now.isoformat())
            for change in (dict(user_id=412345678901234567), dict(channel_id=44), dict(guild_id=45),
                           dict(time=(now - timedelta(hours=6)).isoformat()),
                           dict(time=(now + timedelta(minutes=1)).isoformat()),
                           dict(time=now.replace(tzinfo=None).isoformat())):
                receipt.write_text(json.dumps(approved | change))
                with self.assertRaises(ValueError):
                    approval.verify(folder)
            receipt.write_text(json.dumps(approved))
            approval.verify(folder)
            plan.write_text(json.dumps({"commit": sha, "applications": {"frontend": {}}}))
            with self.assertRaises(ValueError):
                approval.verify(folder)

    def test_jenkins_gate_before_deployment_credentials(self):
        script = (ARGO / "Jenkinsfile").read_text(encoding="utf8")
        self.assertLess(script.index("if (applying && env.CD_DISCORD_APPROVAL_ENABLED != 'true')"),
                        script.index("candidateReady = true"))
        self.assertLess(script.index("UpstreamCause"), script.index("discord_approval.py request"))
        self.assertLess(script.index("discord_approval.py request"), script.index("discord_approval.py\" verify"))
        self.assertLess(script.index("discord_approval.py\" verify"), script.index("argocd-deploy"))
        self.assertIn("cmp .ci-results/plan.json .ci-results/plan.rechecked.json", script)

    def test_id_config_rejects_empty_or_malformed(self):
        for value in ("", "all", "112345678901234567,", "foo, 112345678901234567"):
            with self.assertRaises(ValueError):
                approval.ids(value)
        self.assertEqual(approval.ids("112345678901234567, 212345678901234567"),
                         {112345678901234567, 212345678901234567})

    def test_approval_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            candidate = dict(commit="a"*40, checks=["backend", "airflow"])
            (folder/"candidate.json").write_text(json.dumps(candidate))
            apps = {"airflow": dict(action="sync", images={}, dags={"file": "d"*64}),
                    "backend": dict(action="sync", images={"backend": "api-sha-0000000"})}
            (folder/"plan.json").write_text(json.dumps(dict(commit=candidate["commit"], applications=apps)))
            original, binding = approval.load_request(folder)
            plan, displayed = approval.load_request(folder, display=True)
            self.assertEqual(original, json.loads((folder/"plan.json").read_bytes()))
            self.assertEqual(binding, displayed)
            _, targets, passed = approval.approval_fields(plan)
            self.assertEqual(targets, "Airflow DAG, backend")
            self.assertIn("쿠폰", passed)
            self.assertNotIn("화면 상태", passed)
            summary = approval.approval_fields(dict(plan, ci_checks=["ml"]))[2]
            self.assertIn("워커 등록 경계", summary)
            self.assertNotIn("순위 선택", summary)
            self.assertIn("재생·재학습", passed)
            self.assertEqual(approval.approval_fields(dict(plan, ci_checks=[]))[2], "CI 검사 기록 없음")
            config = dict(plan, kind="config-release", gitops_revision="b"*40, proposal="c"*40, paths=["x"])
            self.assertIn("[설정 변경 1개 보기](", approval.approval_fields(config)[2])

    def test_primary_approver_required_and_deduplicated(self):
        primary = "112345678901234567"
        other = "212345678901234567"
        for invalid in ({}, {"CD_DISCORD_PRIMARY_APPROVER_ID": ""},
                        {"CD_DISCORD_PRIMARY_APPROVER_ID": f"{primary},{other}"}):
            with self.assertRaises(ValueError):
                approval.approver_ids(invalid)
        env = {"CD_DISCORD_PRIMARY_APPROVER_ID": primary}
        self.assertEqual(approval.approver_ids(env), {int(primary)})
        env["CD_DISCORD_APPROVER_IDS"] = f"{other},{primary}"
        self.assertEqual(approval.approver_ids(env), {int(primary), int(other)})


@unittest.skipIf(discord is None, "Install requirements-discord.txt for button callback tests")
class ApprovalButtons(unittest.IsolatedAsyncioTestCase):
    def setup_view(self):
        view = approval.make_view(discord, 10, 20, {40})
        view.message = SimpleNamespace(id=30)
        return view

    def interaction(self, *, guild=10, channel=20, message=30, user=40, bot=False):
        return SimpleNamespace(guild_id=guild, channel_id=channel, message=SimpleNamespace(id=message),
                               user=SimpleNamespace(id=user, bot=bot), id=50,
                               response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()))

    async def test_allowlist_and_context_then_first_decision(self):
        view = self.setup_view()
        approve, reject = view.children
        for invalid in (dict(guild=1), dict(channel=1), dict(message=1), dict(user=1), dict(bot=True)):
            click = self.interaction(**invalid)
            await approve.callback(click)
            click.response.send_message.assert_awaited_once()
            self.assertFalse(view.decision.done())
        click = self.interaction()
        await reject.callback(click)
        await approve.callback(self.interaction())
        self.assertEqual(view.decision.result(), ("reject", 40, 50))
        self.assertNotEqual(approve.custom_id, self.setup_view().children[0].custom_id)

    async def test_one_hour_boundary(self):
        loop = asyncio.get_running_loop()
        for elapsed, accepted in ((3599, True), (3600, False)):
            with patch.object(loop, "time", return_value=100.0) as clock:
                view = self.setup_view()
                self.assertEqual(view.timeout, 3600)
                clock.return_value += elapsed
                click = self.interaction()
                await view.children[0].callback(click)
                self.assertEqual(view.decision.done(), accepted)
                if not accepted:
                    click.response.defer.assert_not_awaited()
                    await view.on_timeout()
                    self.assertEqual(view.decision.result(), ("expired", None, None))
                view.stop()

    async def test_expired_and_failed_acknowledgement(self):
        view = self.setup_view()
        click = self.interaction()
        click.response.defer.side_effect = RuntimeError("Mock timeout")
        with self.assertRaises(RuntimeError):
            await view.children[0].callback(click)
        self.assertFalse(view.decision.done())
        await view.on_timeout()
        await view.children[0].callback(self.interaction())
        self.assertEqual(view.decision.result(), ("expired", None, None))

    async def test_concurrent_clicks_accept_once(self):
        view = self.setup_view()
        click, other = self.interaction(), self.interaction()
        await asyncio.gather(view.children[0].callback(click), view.children[1].callback(other))
        self.assertEqual(view.decision.result(), ("approve", 40, 50))
        click.response.defer.assert_awaited_once()
        other.response.defer.assert_not_awaited()

    async def test_gateway_request_produces_matching_approval(self):
        guild = 112345678901234567
        channel_id = 212345678901234567
        user = 312345678901234567
        other = 412345678901234567
        channel = SimpleNamespace(guild=SimpleNamespace(id=guild))
        message = SimpleNamespace(id=30, edit=AsyncMock())
        click_tasks = []

        async def send(content, *, embed, view, allowed_mentions):
            self.assertEqual(content.splitlines()[1], "1시간 안에 응답해 주세요.")
            self.assertEqual(content.splitlines()[0], f"<@{user}> <@{other}>")
            self.assertEqual(allowed_mentions.to_dict(), {"users": [user, other], "parse": []})
            self.assertEqual([field.name for field in embed.fields], ["배포 대상", "통과한 검사"])
            self.assertEqual(embed.fields[0].value, "frontend")
            self.assertIn("상품 조회", embed.fields[1].value)
            self.assertNotIn("쿠폰", embed.fields[1].value)
            for hidden in (*binding.values(), plan["gitops_revision"], "dev", "web-sha"):
                self.assertNotIn(hidden, str(embed.to_dict()))
            self.assertEqual([button.label for button in view.children], ["배포 승인", "배포 거절"])
            click = self.interaction(guild=guild, channel=channel_id, user=actor)
            callback = view.on_timeout() if button is None else view.children[button].callback(click)
            click_tasks.append(asyncio.create_task(callback))
            return message

        channel.send = AsyncMock(side_effect=send)
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.fetch_channel.return_value = channel

        async def connect(*args, **kwargs):
            await asyncio.Future()

        client.start.side_effect = connect
        env = dict(CD_DISCORD_CHANNEL_ID=str(channel_id), CD_DISCORD_GUILD_ID=str(guild),
                   CD_DISCORD_PRIMARY_APPROVER_ID=str(user), CD_DISCORD_APPROVER_IDS=str(other),
                   CD_DISCORD_BOT_TOKEN="test-token", BUILD_NUMBER="24")
        env.update(CD_DISCORD_APPROVAL_ENABLED="true", CD_GITOPS_ENABLED="true",
                   CD_APPLY_ENABLED="true", CD_RECHECK_ENABLED="true", CD_MANAGE_PENDING="true")
        original = {"commit": "a"*40, "gitops_revision": "d"*40, "applications": {
            "frontend": {"action": "sync", "images": {"frontend": "web-sha-1234567"}},
            "spark": {"action": "hold-stream", "images": {}}}}
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (folder / "candidate.json").write_text(json.dumps(dict(commit=original["commit"],
            gitops_revision=original["gitops_revision"], checks=["frontend"])))
        (folder / "plan.json").write_text(json.dumps(original))
        plan, binding = approval.load_request(folder, display=True)
        self.enterContext(patch.object(discord, "Client", return_value=client))
        self.enterContext(patch.object(discord, "TextChannel", SimpleNamespace))
        self.enterContext(patch.object(approval, "OUT", folder))
        self.enterContext(patch.dict(os.environ, env))
        pending = self.enterContext(patch.object(gitops_main.pending_cd, "verify"))
        for actor, button, decision, label in ((user, 0, "approve", "배포 승인"), (other, 0, "approve", "배포 승인"),
                                               (other, 1, "reject", "배포 거절"), (user, None, "expired", "승인 요청 만료")):
            pending.reset_mock()
            message.edit.reset_mock()
            record = await asyncio.wait_for(approval.ask(discord, env, plan, binding), timeout=2)
            await asyncio.gather(*click_tasks)
            self.assertEqual(record["decision"], decision)
            self.assertEqual(record["message_id"], message.id)
            self.assertEqual(record["plan_sha256"], binding["plan_sha256"])
            message.edit.assert_awaited_once_with(content=label, view=None)
            (folder / "discord-approval.json").write_text(json.dumps(record))
            if decision == "approve":
                gitops_main.authorize(original)
                pending.assert_called_once()
                self.assertTrue(gitops_main.policy_checks.approved(original))
                with patch.dict(os.environ, CD_DISCORD_PRIMARY_APPROVER_ID="512345678901234567",
                                CD_DISCORD_APPROVER_IDS=""):
                    with self.assertRaises(ValueError):
                        gitops_main.authorize(original)
            else:
                with self.assertRaises(ValueError):
                    gitops_main.authorize(original)
                pending.assert_not_called()
