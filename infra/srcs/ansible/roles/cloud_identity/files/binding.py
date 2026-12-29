"""Validate public #430 outputs on the operator host. No Terraform state or AWS keys."""

import json
import sys
from pathlib import Path

import yaml

import workloads

SPARK = {"delta-loader", "spark-decision", "live-decision"}
CSI = "ebs-csi-controller"
SUPPORTED = SPARK | workloads.AIRFLOW | set(workloads.DEPLOYMENTS) | {CSI, "redis-rebuild", "day-close"}
RBAC = "rbac.authorization.k8s.io"
OWNER = {"app.kubernetes.io/managed-by": "team5-cloud-identity"}


def output(data, name):
    entry = data[name]
    if entry.get("sensitive", False) is not False:
        raise ValueError("Provide only the public identity stack outputs")
    return entry["value"]


def check_service(key, actual, ctx):
    name = "ebs-csi-controller-sa" if key == CSI else "team5-" + key
    # Compare against the trust contract, then use the supplied role ARN everywhere.
    expected = dict(
        issuer=ctx["issuer"], region=ctx["region"], namespace="kube-system" if key == CSI else "default",
        service_account=name, executor_service_account=name + "-executor" if key in SPARK else None,
        role_arn=f"arn:aws:iam::{ctx['account_id']}:role/mlo430-cloud-{key}",
        audience="sts.amazonaws.com", token_file="/var/run/secrets/aws/token",
    )
    if expected != actual:
        raise ValueError("Review the IAM binding for " + key)


def accounts(data, ctx):
    binding = output(data, "binding")
    if any(binding[k] != ctx[k] for k in ("account_id", "issuer", "region", "bucket")):
        raise ValueError("Identity and OIDC outputs refer to different environments")
    provider = f"arn:aws:iam::{ctx['account_id']}:oidc-provider/{ctx['domain']}/oidc"
    if output(data, "provider_arn") != provider:
        raise ValueError("Wrong IAM OIDC provider")
    services = output(data, "service_accounts")
    if not isinstance(services, dict) or not services or not services.keys() <= SUPPORTED:
        raise ValueError("Unexpected or empty selection of IAM services")
    for key, account in services.items():
        check_service(key, account, ctx)
    return services


def identities(services):
    for key, service in sorted(services.items()):
        if key != CSI:
            yield service
            if key in SPARK:
                yield service | {"service_account": service["executor_service_account"]}


def service_account(item):
    driver = item["executor_service_account"] and item["service_account"] != item["executor_service_account"]
    return dict(apiVersion="v1", kind="ServiceAccount", automountServiceAccountToken=bool(driver),
                metadata={"name": item["service_account"], "namespace": "default"})


def guard():
    # Only the three #430 driver identities creating/updating default namespace pods match.
    name = "team5-cloud-spark-executors"
    users = ["system:serviceaccount:default:team5-" + key for key in sorted(SPARK)]
    scope = dict(apiGroups=[""], apiVersions=["v1"], operations=["CREATE", "UPDATE"],
                 resources=["pods"], scope="Namespaced")
    match = "request.namespace == 'default' && request.userInfo.username in " + json.dumps(users)
    rule = "'system:serviceaccount:default:' + object.spec.serviceAccountName == request.userInfo.username + '-executor'"
    base = dict(apiVersion="admissionregistration.k8s.io/v1", metadata={"name": name})
    policy = dict(
        failurePolicy="Fail", matchConstraints=dict(
            resourceRules=[scope], matchPolicy="Equivalent", namespaceSelector={}, objectSelector={}),
        matchConditions=[dict(name="cloud-driver", expression=match)],
        validations=[dict(expression=rule, message="Use the matching Spark executor ServiceAccount")],
    )
    return [
        dict(**base, kind="ValidatingAdmissionPolicy", spec=policy),
        dict(**base, kind="ValidatingAdmissionPolicyBinding", spec=dict(policyName=name, validationActions=["Deny"])),
    ]


def driver_permissions(drivers):
    name = "team5-cloud-spark-driver"
    verbs = ["get", "list", "watch", "create", "patch", "delete", "deletecollection"]
    yield dict(apiVersion=RBAC + "/v1", kind="Role", metadata=dict(name=name, namespace="default"),
               rules=[dict(apiGroups=[""], resources=["pods"], verbs=verbs)])
    for driver in drivers:
        yield dict(
            apiVersion=RBAC + "/v1", kind="RoleBinding", metadata=dict(name=driver, namespace="default"),
            roleRef=dict(apiGroup=RBAC, kind="Role", name=name),
            subjects=[dict(kind="ServiceAccount", name=driver, namespace="default")],
        )


def resources(services):
    objects = [service_account(item) for item in identities(services)]
    drivers = [services[k]["service_account"] for k in sorted(SPARK & services.keys())]
    if drivers:
        objects.extend(guard())
        objects.extend(driver_permissions(drivers))
    for obj in objects:
        obj["metadata"]["labels"] = OWNER
    return objects


def check_rendered_accounts(services, folder):
    expected = [service_account(item) for item in identities(services)]
    path = folder / "service-accounts.yaml"
    if not expected and not path.exists():
        return
    actual = workloads.read(path)
    if not expected or len(actual) != len(expected) or any(obj not in actual for obj in expected):
        raise ValueError("Expected the exact #430 selection in service-accounts.yaml")


def plan(data, ctx, folder):
    services = accounts(data, ctx)
    check_rendered_accounts(services, folder)
    workloads.validate(folder, services)
    return dict(objects=resources(services), checks=list(identities(services)), csi=services.get(CSI))


if __name__ == "__main__":
    try:
        with open(sys.argv[1], encoding="utf-8") as source:
            data = json.load(source)
        print(json.dumps(plan(data, json.load(sys.stdin), Path(sys.argv[2]))))
    except (KeyError, TypeError, ValueError, AttributeError, OSError, SyntaxError, yaml.YAMLError) as exc:
        reason = str(exc) if type(exc) is ValueError else type(exc).__name__
        sys.exit("Check the #430 identity output and matching render directory. " + reason)
