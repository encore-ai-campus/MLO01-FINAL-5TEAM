"""One target per function. Never trust event fields for the target or deadline."""

import os
from datetime import UTC, datetime, timedelta


def running_since(ec2, target):
    response = ec2.describe_instances(InstanceIds=[target])
    hosts = [i for r in response["Reservations"] for i in r["Instances"]]
    if len(hosts) != 1 or hosts[0]["InstanceId"] != target:
        raise ValueError("Unexpected EC2 response")
    host = hosts[0]
    if host["State"]["Name"] == "running":
        return host["LaunchTime"]
    return None


def enforce(ec2, target, minutes, now):
    if minutes <= 0:
        raise ValueError("Invalid runtime limit")
    launch = running_since(ec2, target)
    if launch is None or now < launch + timedelta(minutes=minutes):
        return "skip"
    # A delayed delivery or retry must not stop a newer session.
    if running_since(ec2, target) != launch:
        return "session_changed"
    ec2.stop_instances(InstanceIds=[target])
    print("stop_requested", target, launch.isoformat(), now.isoformat())
    return "stop_requested"


def handler(event, context):
    import boto3

    return enforce(
        boto3.client("ec2"),
        os.environ["TARGET_ID"],
        int(os.environ["MAX_MINUTES"]),
        datetime.now(UTC),
    )
