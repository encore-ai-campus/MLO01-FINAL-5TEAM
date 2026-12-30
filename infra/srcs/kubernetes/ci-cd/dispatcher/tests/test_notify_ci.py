import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import notify_ci


class NoticeTests(unittest.TestCase):
    def setUp(self):
        self.env = dict(CI_REVISION="a"*40, BUILD_NUMBER="38", NOTICE_RESULT="SUCCESS",
                        NOTICE_STEP="CD 요청", NOTICE_PASSED="공통 검사, 소스 테스트 frontend",
                        NOTICE_PUSHED="frontend", NOTICE_CANDIDATE="생성 완료 · CD 요청 전달")
        self.plan = {"head": self.env["CI_REVISION"], "files": ["web/a.py"],
                     "ci": {"checks": ["frontend", "backend"]},
                     "tags": {"frontend": "repo:web-sha-aaaaaaa", "backend": "repo:api-sha-aaaaaaa"}}

    def test_partial_publication(self):
        self.env.update(NOTICE_RESULT="FAILURE", NOTICE_STEP="Docker Hub 게시 backend",
                        NOTICE_CANDIDATE="생성 안 됨", CI_DISCORD_WEBHOOK="secret-marker")
        text = json.dumps(notify_ci.payload(self.env, self.plan), ensure_ascii=False)
        for item in ("실패", "web/a.py", "공통 검사", "web-sha-aaaaaaa", "Docker Hub 게시 backend"):
            self.assertIn(item, text)
        self.assertNotIn("api-sha", text)
        self.assertNotIn("secret-marker", text)

    def test_aborted_before_plan(self):
        self.env.update(NOTICE_RESULT="ABORTED", NOTICE_PUSHED="", NOTICE_PASSED="",
                        NOTICE_CANDIDATE="생성 안 됨", NOTICE_STEP="변경 감지")
        card = notify_ci.payload(self.env, {})["embeds"][0]
        self.assertIn("중단", card["title"])
        self.assertIn("계획 생성 전", card["fields"][0]["value"])

    def test_limit_mentions_and_full_sha(self):
        self.plan["files"] = ["@everyone\n<@123>" + "x"*300]*100
        self.plan["tags"]["ml"] = "repo:ml-train-sha-" + "a"*40
        self.env["NOTICE_PUSHED"] = "ml"
        event = notify_ci.payload(self.env, self.plan)
        self.assertEqual(event["allowed_mentions"]["parse"], [])
        text = json.dumps(event, ensure_ascii=False)
        self.assertNotIn("@everyone", text)
        self.assertIn("외 95개", text)
        self.assertIn("ml-train-sha-" + "a"*40, text)
        self.assertIn("CI 성공", text)

    def test_wrong_plan(self):
        self.plan["head"] = "b"*40
        with self.assertRaises(ValueError):
            notify_ci.payload(self.env, self.plan)

    @patch.object(notify_ci, "HTTPSConnection")
    def test_endpoint_and_error(self, connection):
        url = "https://discord.com/api/webhooks/123/example"
        for bad in [url.replace("https", "http"), url + "?x", url.replace(".com", ".com.invalid")]:
            with self.assertRaises(ValueError):
                notify_ci.send(bad, {})
        connection.assert_not_called()
        client = connection.return_value
        client.getresponse.return_value.status = 200
        notify_ci.send(url, {"embeds": []})
        self.assertEqual(client.request.call_args.args[:2], ("POST", "/api/webhooks/123/example?wait=true"))
        client.getresponse.return_value.status = 429
        with self.assertRaises(RuntimeError):
            notify_ci.send(url, {})
        self.assertEqual(client.close.call_count, 2)

    def test_real_plan_and_checked_tags(self):
        import ci
        import detect_changes
        sha = self.env["CI_REVISION"]
        plan = detect_changes.plan(["web/store/views.py"], detect_changes.load_rules(), full=True)
        plan.update(head=sha, base="b"*40)
        with patch.object(ci.subprocess, "check_output", return_value=sha), patch.object(detect_changes, "detect", return_value=plan):
            prepared = ci.prepare(ci.ROOT, plan["base"], sha, full=True)
        self.env["NOTICE_PUSHED"] = " ".join(prepared["tags"])
        card = notify_ci.payload(self.env, prepared)["embeds"][0]
        fields = {item["name"]: item["value"] for item in card["fields"]}
        self.assertIn("web/store/views.py", fields["변경 파일 1개"])
        self.assertEqual(set(fields["Docker Hub 게시 확인"].splitlines()),
                         {tag.split(":")[-1] for tag in prepared["tags"].values()})
        prepared["tags"]["frontend"] = "repo:web-sha-bbbbbbb"
        with self.assertRaises(ValueError):
            notify_ci.payload(self.env, prepared)

    def test_checks_only_and_post_boundaries(self):
        self.env.update(NOTICE_PUSHED="", NOTICE_CANDIDATE="검사 전용 · 게시 생략")
        card = notify_ci.payload(self.env, self.plan)["embeds"][0]
        self.assertIn("게시 생략", card["fields"][-1]["value"])
        script = Path(notify_ci.__file__).with_name("Jenkinsfile").read_text(encoding="utf8")
        stages, post = script.split("    post {")
        self.assertNotIn("CI_DISCORD_WEBHOOK", stages)
        self.assertIn("trusted && env.CI_DISCORD_ENABLED == 'true'", post)
        self.assertEqual(post.count("notify_ci.py"), 1)
        self.assertNotIn("dockerhub-push", post)
        self.assertIn("operator-inputs.json", stages)
        self.assertLess(stages.index("success.py ci"), stages.index("build job: 'team5-cd'"))

    def test_missing_empty_jenkins_variables(self):
        import runpy
        env = dict(self.env, NOTICE_RESULT="FAILURE", NOTICE_PLAN="false",
                   NOTICE_STEP="변경 감지", NOTICE_CANDIDATE="생성 안 됨",
                   CI_DISCORD_WEBHOOK="https://discord.com/api/webhooks/123/example")
        del env["NOTICE_PUSHED"], env["NOTICE_PASSED"]
        with patch.dict("os.environ", env, clear=True), patch("http.client.HTTPSConnection") as conn:
            client = conn.return_value
            client.getresponse.return_value.status = 204
            runpy.run_path(notify_ci.__file__, run_name="__main__")
            client.request.assert_called_once()
            card = json.loads(client.request.call_args.args[2])
        fields = {f["name"]: f["value"] for f in card["embeds"][0]["fields"]}
        self.assertEqual(fields["통과한 검사"], "없음")
        self.assertEqual(fields["Docker Hub 게시 확인"], "게시 확인된 이미지 없음")
        self.assertEqual(card["allowed_mentions"], {"parse": []})

    @patch.object(notify_ci, "merged_pr", return_value=None)
    def test_failed_test_before_publication(self, lookup):
        contact = "112345678901234567"
        env = dict(self.env, NOTICE_RESULT="FAILURE", NOTICE_STEP="소스 테스트 backend",
                   NOTICE_PASSED="공통 검사", CI_DISCORD_TEST_FAILURE_CONTACT_ID=contact)
        del env["NOTICE_PUSHED"]
        result = notify_ci.payload(env, self.plan)
        lookup.assert_called_once_with(env["CI_REVISION"])
        self.assertEqual(result["allowed_mentions"], {"parse": [], "users": [contact]})
        self.assertIn("게시 확인된 이미지 없음", json.dumps(result, ensure_ascii=False))

    def test_entrypoint_redacts_failure(self):
        import runpy
        with patch("http.client.HTTPSConnection") as connection, patch.dict("os.environ", self.env):
            connection.return_value.getresponse.return_value.status = 403
            with patch.dict("os.environ", NOTICE_PLAN="false", NOTICE_PUSHED="",
                            CI_DISCORD_WEBHOOK="https://discord.com/api/webhooks/123/secret-marker"):
                with self.assertRaises(SystemExit) as error:
                    runpy.run_path(notify_ci.__file__, run_name="__main__")
            self.assertIn("stage=webhook reason=Discord HTTP 403", str(error.exception))
            self.assertNotIn("secret-marker", str(error.exception))
            connection.return_value.request.assert_called_once()
            connection.return_value.close.assert_called_once()

    @patch.object(notify_ci, "merged_pr", return_value=(348, "Dev-A"))
    def test_failed_test_mentions_only_contact_and_mapped_author(self, lookup):
        contact, author = "112345678901234567", "212345678901234567"
        self.env.update(NOTICE_RESULT="FAILURE", NOTICE_STEP="소스 테스트 backend",
                        CI_DISCORD_TEST_FAILURE_CONTACT_ID=contact,
                        CI_DISCORD_GITHUB_USER_MAP=json.dumps({"dev-a": author}))
        result = notify_ci.payload(self.env, self.plan)
        self.assertEqual(result["allowed_mentions"], {"parse": [], "users": [contact, author]})
        self.assertIn(f"<@{contact}> <@{author}>", result["content"])
        lookup.assert_called_once_with(self.env["CI_REVISION"])
        self.assertIn("#348", json.dumps(result, ensure_ascii=False))
        self.env["CI_DISCORD_GITHUB_USER_MAP"] = json.dumps({"dev-a": contact})
        self.assertEqual(notify_ci.payload(self.env, self.plan)["allowed_mentions"]["users"], [contact])
        lookup.side_effect = TimeoutError
        self.assertEqual(notify_ci.payload(self.env, self.plan)["allowed_mentions"]["users"], [contact])

    @patch.object(notify_ci, "merged_pr")
    def test_no_mentions_for_success_or_non_test_failure(self, lookup):
        self.env["CI_DISCORD_TEST_FAILURE_CONTACT_ID"] = "112345678901234567"
        for result, step in (("SUCCESS", "소스 테스트 backend"), ("FAILURE", "CD 요청"),
                             ("FAILURE", "소스 테스트 frontend"), ("FAILURE", "Docker Hub 게시 frontend")):
            self.env.update(NOTICE_RESULT=result, NOTICE_STEP=step)
            self.assertEqual(notify_ci.payload(self.env, self.plan)["allowed_mentions"], {"parse": []})
        lookup.assert_not_called()

    @patch.object(notify_ci, "HTTPSConnection")
    def test_merge_lookup_checks_dev_exact_sha_and_unique_pr(self, connection):
        from io import BytesIO

        sha = self.env["CI_REVISION"]
        pr = {"base": {"ref": "dev"}, "merged_at": "2026-01-01", "merge_commit_sha": sha,
              "number": 348, "user": {"login": "Dev-A"}}
        response = BytesIO(json.dumps([pr, dict(pr, merge_commit_sha="b"*40),
                                       dict(pr, merged_at=None), dict(pr, base={"ref": "main"})]).encode())
        response.status = 200
        client = connection.return_value
        client.getresponse.return_value = response
        self.assertEqual(notify_ci.merged_pr(sha), (348, "Dev-A"))
        self.assertEqual(client.request.call_args.args[:2],
                         ("GET", f"/repos/{notify_ci.REPO_PATH}/commits/{sha}/pulls"))
        response = BytesIO(json.dumps([pr, dict(pr, number=349)]).encode())
        response.status = 200
        client.getresponse.return_value = response
        self.assertIsNone(notify_ci.merged_pr(sha))
