# 웹 장애 대응 배포 회귀 검사

| 항목 | 내용 |
|---|---|
| 경로 | [test_web_failover_release.py](../../../../../../srcs/kubernetes/ci-cd/dispatcher/tests/test_web_failover_release.py) |
| 시그니처 | `class WebFailoverRelease(unittest.TestCase)` · `def WebFailoverRelease.test_yaml_only_release_preserves_app_overrides(self)` · `def WebFailoverRelease.test_cloudflared_checks_each_rendered_image_and_readiness(self)` · `def WebFailoverRelease.test_cloudflared_checks_each_rendered_image_and_readiness.inspect()` · `def WebFailoverRelease.test_public_tunnel_images_do_not_enter_ci_image_ledger(self)` |
| 파라미터 | `self` |
| 호출 | `Path` · `application` · `ci.candidate` · `detect_changes.load_rules` · `detect_changes.plan` · `list` · `patch.object` · `path.parent.mkdir` · `path.touch` · `release.build_plan` · `release.preview` · `release.validate_live` · `self.assertEqual` · `self.assertFalse` · `self.assertIsNone` · `source.update` · `tempfile.TemporaryDirectory` · `yaml.safe_load` · `dict` · `images.items` · `inspect` · `remote.assert_called_once_with` · `rollout.rendered_images` · `self.assertRaisesRegex` · `yaml.safe_dump` · `rollout.inspect_deploy` · `events.append` · `success.deployed` |
| 기능 | 웹 파드에 `Running`과 `Ready=True` 조건을 명시해 실제 준비 상태 검사를 거친다. Cloudflare Deployment UID와 ReplicaSet 소유 관계를 모의하고 설정만 바뀐 배포 후보와 cloudflared Envoy의 digest·Ready 및 이미지 기록 범위를 검증한다. |
