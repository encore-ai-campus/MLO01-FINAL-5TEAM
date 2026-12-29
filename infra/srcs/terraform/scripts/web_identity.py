"""Project short-lived STS tokens into the selected Cloud workload only."""

VOLUME = "aws-web-identity"
MOUNT = "/var/run/secrets/aws"
EXECUTOR_SA = "spark.kubernetes.authenticate.executor.serviceAccountName"


def token_volume(account):
    token = {
        "audience": account["audience"],
        "expirationSeconds": 3600,
        "path": "token",
    }
    return {"name": VOLUME, "projected": {"sources": [{"serviceAccountToken": token}]}}


def bind_container(container, account):
    settings = {
        "AWS_ROLE_ARN": account["role_arn"],
        "AWS_WEB_IDENTITY_TOKEN_FILE": account["token_file"],
        "AWS_REGION": account["region"],
        "AWS_DEFAULT_REGION": account["region"],
        "AWS_STS_REGIONAL_ENDPOINTS": "regional",
        "AWS_EC2_METADATA_DISABLED": "true",
    }
    env = [v for v in container.get("env", []) if v["name"] not in settings]
    container["env"] = env + [{"name": k, "value": v} for k, v in settings.items()]
    mounts = container.setdefault("volumeMounts", [])
    if any(m["name"] == VOLUME or m["mountPath"] == MOUNT for m in mounts):
        raise ValueError("Conflicting AWS web identity mount")
    mounts.append({"name": VOLUME, "mountPath": MOUNT, "readOnly": True})


def bind_pod(spec, account, *, api=False, executor=False):
    key = "executor_service_account" if executor else "service_account"
    spec["serviceAccountName"] = account[key]
    spec["automountServiceAccountToken"] = api
    spec.setdefault("volumes", []).append(token_volume(account))
    for container in spec.get("initContainers", []) + spec["containers"]:
        bind_container(container, account)


def bind_spark(spec, account):
    spec["driver"]["serviceAccount"] = account["service_account"]
    spec.setdefault("sparkConf", {})[EXECUTOR_SA] = account["executor_service_account"]
    spec.setdefault("volumes", []).append(token_volume(account))
    for component in ("driver", "executor"):
        bind_container(spec[component], account)


def bind_live(spec, account):
    bind_pod(spec, account, api=True)
    driver = next(c for c in spec["containers"] if c["name"] == "driver")
    args = driver["args"]
    start = args.index("--conf")
    args[start:start] = [
        "--conf",
        EXECUTOR_SA + "=" + account["executor_service_account"],
    ]


def service_accounts(accounts):
    for account in accounts.values():
        if account["namespace"] != "default":
            continue  # The CSI chart owns its controller ServiceAccount.
        executor = account.get("executor_service_account")
        for name in filter(None, [account["service_account"], executor]):
            yield {
                "apiVersion": "v1",
                "kind": "ServiceAccount",
                "metadata": {"name": name, "namespace": account["namespace"]},
                "automountServiceAccountToken": bool(executor and name != executor),
            }


def csi_patch(account):
    # Strategic merge patch for #432, never a standalone controller installation.
    spec = {"containers": [{"name": "ebs-plugin"}]}
    bind_pod(spec, account, api=True)
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"namespace": account["namespace"], "name": "ebs-csi-controller"},
        "spec": {"template": {"spec": spec}},
    }
