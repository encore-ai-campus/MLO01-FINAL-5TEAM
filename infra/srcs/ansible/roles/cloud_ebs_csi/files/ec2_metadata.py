"""Read only instance identity and primary VPC on the worker via IMDSv2."""

import json
import re
import sys
from http.client import HTTPConnection


def request(method, path, headers):
    connection = HTTPConnection("169.254.169.254", timeout=4)
    try:
        connection.request(method, "/latest/" + path, headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("EC2 metadata unavailable")
        return response.read(16384).decode().strip()
    finally:
        connection.close()


def identity(args, doc, vpc):
    if (doc["accountId"] != args["account"] or doc["region"] != args["region"]
            or doc["privateIp"] != args["address"]
            or not re.fullmatch(re.escape(args["region"]) + "[a-z]", doc["availabilityZone"])
            or not re.fullmatch("i-[0-9a-f]{17}", doc["instanceId"])
            or not re.fullmatch("vpc-[0-9a-f]{17}", vpc)):
        raise ValueError("EC2 identity differs from cloud inventory and IAM")
    return dict(name=args["name"], instance=doc["instanceId"], zone=doc["availabilityZone"], vpc=vpc)


def read(args):
    headers = {
        "X-aws-ec2-metadata-token": request("PUT", "api/token", {"X-aws-ec2-metadata-token-ttl-seconds": "60"})
    }
    doc = json.loads(request("GET", "dynamic/instance-identity/document", headers))
    mac = request("GET", "meta-data/mac", headers)
    if not re.fullmatch(r"(?i)[0-9a-f]{2}(:[0-9a-f]{2}){5}", mac):
        raise ValueError("Unexpected EC2 interface")
    vpc = request("GET", f"meta-data/network/interfaces/macs/{mac}/vpc-id", headers)
    return identity(args, doc, vpc)


if __name__ == "__main__":
    try:
        print(json.dumps(read(json.load(sys.stdin))))
    except Exception:
        sys.exit("Check worker IMDSv2, instance identity and private VPC")
