"""Publish only an explicitly approved configuration tree from the trusted dev job."""
import json
import os
from pathlib import Path
import tempfile
import uuid

import config_review
import configmap_recovery
import discord_approval
import gitops_main as main
import policy_checks
import rollout as cd


def authorize(repo, plan, out, token):
    main.require(config_review.applying() and plan["kind"] == "config-release"
                 and policy_checks.approved(plan), "configuration approval required")
    receipt = json.loads((out / "discord-approval.json").read_bytes())
    evidence = json.loads((out / "config-approved.json").read_bytes())
    main.require(evidence == dict(plan, approval=receipt)
                 and receipt["user_id"] in discord_approval.approver_ids(os.environ)
                 and str(receipt["guild_id"]) == os.environ["CD_DISCORD_GUILD_ID"]
                 and str(receipt["channel_id"]) == os.environ["CD_DISCORD_CHANNEL_ID"],
                 "configuration approval changed")
    main.require(main.pending_cd.dev() == plan["commit"], "dev changed")
    refs = main.git(repo, "ls-remote", "--exit-code", "origin", "refs/heads/main",
                    "refs/heads/config-review", token=token)
    main.require(sorted(ref.split() for ref in refs.splitlines()) ==
                 sorted([[plan["gitops_revision"], "refs/heads/main"],
                         [plan["proposal"], "refs/heads/config-review"]]), "review refs changed")


def require_recovery(apps, proposal, base):
    for name in apps:
        config_review.config_mode(name, True)
        if name in config_review.RECOVERY_REQUIRED:
            pairs = json.loads(os.getenv("CD_RECOVERY_PAIRS", "{}"))
            main.require(pairs.get(name) == [proposal, base], "missing rollback compatibility: " + name)


def promote(repo, folder, out, token):
    main.require(token and config_review.applying(), "configuration promotion disabled")
    dev = main.git(Path.cwd(), "rev-parse", "HEAD")
    candidate, plan = config_review.review(repo, dev)
    main.require(plan["kind"] == "config-release" and
                 json.loads((out / "candidate.json").read_bytes()) == candidate, "candidate changed")
    main.git(repo, "remote", "add", "origin", main.URL)
    authorize(repo, plan, out, token)
    base, proposal = plan["gitops_revision"], plan["proposal"]
    apps = plan["applications"]
    require_recovery(apps, proposal, base)
    for app in apps:
        main.check_app(cd, app, base)
    configmap_recovery.preflight(cd, folder, plan, authorize=lambda: authorize(repo, plan, out, token))
    main.require(policy_checks.enforce(cd, plan) == "ALLOW", "configuration policy blocked")
    # Keep the approved tree, but only one parent for exact recovery, even after multiple edits.
    tree = main.git(repo, "rev-parse", proposal + "^{tree}")
    revision = main.git(repo, "-c", "user.name=team5-ci", "-c",
                        "user.email=team5-ci@users.noreply.github.com", "commit-tree", tree,
                        "-p", base, "-m", "[Config] " + proposal + " approved by build " + os.environ["BUILD_NUMBER"])
    main.git(repo, "update-ref", "--no-deref", "HEAD", revision)
    cd.audit("batch", "config-plan", base=base, proposal=proposal, gitops=revision, source=dev)

    def locked():
        main.publish(cd, folder, repo, token, apps, plan, revision,
                     config_guard=lambda: authorize(repo, plan, out, token))

    cd.apply(None, folder, dev, plan, gitops=locked)
    cd.audit("batch", "release-complete", gitops=revision)


if __name__ == "__main__":
    secret = os.environ.pop("GITOPS_TOKEN", "")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / uuid.uuid4().hex
            folder.mkdir()
            promote(Path(".review.git"), folder, discord_approval.OUT, secret)
    except policy_checks.Deferred:
        cd.audit("batch", "config-deferred")
        raise SystemExit(75)
    except main.Recovered:
        raise SystemExit("Configuration release failed; previous version restored")
    except Exception as exc:
        raise SystemExit("Configuration release blocked or failed: " + type(exc).__name__)
