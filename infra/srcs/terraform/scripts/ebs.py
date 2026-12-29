"""Retain volumes before EC2 termination. Never sweep an account for unowned disks."""

import json
import os
import re
import time

from scripts.doctor import REGION, QueryError, execute
from scripts.local_state import ROOT, managed, read_trial, save_trial
from scripts.trial import require

LEDGER = ROOT / "retained-ebs.json"
COMPUTE = ("cloud", "hybrid", "bastion")
VOLUME = r"vol-(?:[0-9a-f]{8}|[0-9a-f]{17})"
INSTANCE = r"i-(?:[0-9a-f]{8}|[0-9a-f]{17})"
CLAIM = r"pvc-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"


def ec2(action, *args):
    require(action in ("describe-volumes", "delete-volume"), "Invalid disk operation")
    result = execute(
        [
            "aws",
            "--profile",
            os.environ["AWS_PROFILE"],
            "--region",
            REGION,
            "--no-cli-pager",
            "--output",
            "json",
            "ec2",
            action,
            *args,
        ]
    )
    return json.loads(result or "{}")


def records():
    data = read_trial(LEDGER)
    for vid, record in data.items():
        require(re.fullmatch(VOLUME, vid), "Invalid volume ID in retained EBS record")
        require(
            record["account"] == os.environ["TF_VAR_account_id"]
            and record["region"] == REGION,
            "EBS account/region mismatch",
        )
        require(
            record["stack"] in COMPUTE and re.fullmatch(INSTANCE, record["instance"]),
            "Unknown EBS producer",
        )
        require(
            record["created"]
            and (record["kind"] == "root" or re.fullmatch(CLAIM, record["kind"])),
            "Incomplete EBS provenance",
        )
    return data


def _owners(stack, nodes):
    owners = {}
    for node in nodes:
        tags = node["tags_all"]
        require(
            tags["Project"] == "mlo430" and tags["Mode"] == stack,
            "Foreign instance in local state",
        )
        (root,) = node["root_block_device"]
        iid, vid = node["id"], root["volume_id"]
        require(
            re.fullmatch(INSTANCE, iid) and re.fullmatch(VOLUME, vid),
            "Cannot identify instance or root EBS",
        )
        owners[iid] = (vid, tags["Role"])
    return owners


def _claim(volume):
    tags = {t["Key"]: t["Value"] for t in volume.get("Tags", [])}
    name = tags.get("CSIVolumeName", "")
    if tags.get("ebs.csi.aws.com/cluster") == "true" and re.fullmatch(CLAIM, name):
        return name
    return None


def _identify(stack, owners, volume):
    vid = volume["VolumeId"]
    require(re.fullmatch(VOLUME, vid), "Invalid EC2 volume response")
    (attachment,) = volume["Attachments"]
    iid = attachment["InstanceId"]
    require(
        attachment.get("DeleteOnTermination") is False,
        f"STOP: disable Delete on termination for {vid} on {iid}, then retry.",
    )
    root, role = owners[iid]
    if vid == root:
        kind = "root"
    elif stack == "cloud" and role == "workers" and _claim(volume):
        kind = _claim(volume)
    else:
        print("KEEP unrecognized attachment, not eligible for EBS cleanup:", vid)
        return None
    return {
        "account": os.environ["TF_VAR_account_id"],
        "region": REGION,
        "instance": iid,
        "stack": stack,
        "kind": kind,
        "created": volume["CreateTime"],
    }


def discover(stack, nodes):
    if not nodes:
        return {}
    owners = _owners(stack, nodes)
    response = ec2(
        "describe-volumes",
        "--filters",
        "Name=attachment.instance-id,Values=" + ",".join(owners),
    )
    found = {}
    for volume in response["Volumes"]:
        entry = _identify(stack, owners, volume)
        if entry:
            found[volume["VolumeId"]] = entry
    require(
        all(
            vid in found and found[vid]["instance"] == iid
            for iid, (vid, _) in owners.items()
        ),
        "Missing or mismatched root EBS",
    )
    return found


def _check_origin(saved, found):
    for vid, entry in found.items():
        old = saved.get(vid, entry)
        if entry["kind"] != "root":
            # A PVC may have moved between workers since record-ebs.
            old = {**old, "instance": entry["instance"]}
        require(old == entry, "Changed EBS ownership: " + vid)


def remember(stack, nodes):
    try:
        saved = records()
        found = discover(stack, nodes)
        _check_origin(saved, found)
        for vid, entry in found.items():
            print("KEEP EBS", vid, entry["kind"])
        save_trial(LEDGER, {**saved, **found})
    except (OSError, QueryError, ValueError, KeyError, TypeError) as exc:
        raise SystemExit(
            f"Cannot verify EBS before termination: {type(exc).__name__}"
        ) from None


def candidates(stacks, include_previous):
    saved = records()
    items = {}
    producers = set()
    for stack in stacks:
        if stack in COMPUTE:
            nodes = managed(stack, "aws_instance")
            producers.update(node["id"] for node in nodes)
            items.update(discover(stack, nodes))
    _check_origin(saved, items)
    for vid, entry in saved.items():
        if vid not in items and (include_previous or entry["instance"] in producers):
            _status(vid, entry)
            items[vid] = entry
    for vid, entry in sorted(items.items()):
        print("EBS after detach:", vid, entry["stack"], entry["kind"])
    return set(items)


def _status(vid, entry):
    volumes = ec2("describe-volumes", "--filters", f"Name=volume-id,Values={vid}")[
        "Volumes"
    ]
    if not volumes:
        return "absent"
    require(len(volumes) == 1, "Ambiguous EC2 response: " + vid)
    (volume,) = volumes
    require(
        volume["VolumeId"] == vid and volume["CreateTime"] == entry["created"],
        "EBS identity changed: " + vid,
    )
    if entry["kind"] != "root":
        require(_claim(volume) == entry["kind"], "CSI tags changed: " + vid)
    require(not volume["Attachments"], "Still attached. No forced detach: " + vid)
    require(
        volume["State"] in ("available", "deleting", "deleted"), "EBS not ready: " + vid
    )
    return volume["State"]


def _delete(vid, entry):
    status = _status(vid, entry)
    if status == "available":
        ec2("delete-volume", "--volume-id", vid)
    for _ in range(60):
        if _status(vid, entry) in ("absent", "deleted"):
            return
        time.sleep(2)
    raise SystemExit("EBS deletion pending, retry --mode ebs: " + vid)


def purge(ids, preview):
    saved = records()
    require(ids <= saved.keys(), "Unrecorded disk. Check retained EBS before deleting.")
    if not ids:
        print("No recorded EBS in scope.")
        return
    live = {node["id"] for stack in COMPUTE for node in managed(stack, "aws_instance")}
    for vid in sorted(ids):
        item = saved[vid]
        require(item["instance"] not in live, "Original EC2 still managed: " + vid)
        print("DELETE EBS", vid, item["stack"], item["kind"], _status(vid, item))
    if preview:
        return
    phrase = f"delete-ebs-{len(ids)}"
    require(input(f"Permanent disk loss. Type {phrase}: ") == phrase, "Cancelled")
    for vid in sorted(ids):
        _delete(vid, saved[vid])
        del saved[vid]
        save_trial(LEDGER, saved)
