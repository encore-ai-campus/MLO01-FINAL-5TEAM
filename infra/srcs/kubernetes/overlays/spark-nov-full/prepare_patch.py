"""Prepare a guarded, one-time JSON patch for the existing nov-full driver.

Read 'kubectl kustomize' output on stdin. Only server dry-run is executed.
"""
import json
import subprocess
import sys

import yaml

K = ["kubectl", "-n", "default"]
DEPLOYMENT = "deployment/spark-decision"
CODE = {"long-start-offset-code", "decision-fast-code"}
SOURCE = "nov-full-key-order-3643d7a24b51"


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def env(container):
    return {item["name"]: item for item in container["env"]}


def prepare(current, desired):
    spec = current["spec"]["template"]["spec"]
    target = desired["spec"]["template"]["spec"]
    driver, = spec["containers"]
    new, = target["containers"]
    require(driver["name"] == new["name"] == "driver", "Unexpected driver")
    require(current["spec"]["replicas"] == 1 and
            current["spec"]["strategy"]["type"] == "Recreate", "Check driver strategy")
    require(driver["args"] == new["args"], "Review spark-submit arguments")
    require(driver["resources"] == new["resources"], "Review driver resources")
    require(driver["image"].endswith("@sha256:d1ac1ad1593233ff98f5f6bcf374966c84374a7a6201fa3aaff854e369098000"),
            "Driver base changed. Compare the new release before migration.")
    before, after = env(driver), env(new)
    index = driver["env"].index(before.pop("SPARK_IMAGE"))
    require(after.pop("SPARK_IMAGE")["value"] == new["image"], "Executor image mismatch")
    for key in ("POD_NAME", "POD_NAMESPACE"):
        after[key]["valueFrom"]["fieldRef"].setdefault("apiVersion", "v1")
    require(before == after, "Review run, offset and checkpoint settings")

    sources = {v["name"]: v["configMap"]["name"] for v in spec["volumes"] if v["name"] in CODE}
    require(sources == {name: SOURCE for name in CODE}, "Check live code source")
    mounts = [v for v in driver["volumeMounts"] if v["name"] not in CODE]
    volumes = [v for v in spec["volumes"] if v["name"] not in CODE]
    require(mounts == new["volumeMounts"], "Review remaining mounts")
    require([v["name"] for v in volumes] == [v["name"] for v in target["volumes"]],
            "Review remaining volumes")

    patch = [{"op": "test", "path": "/metadata/resourceVersion",
              "value": current["metadata"]["resourceVersion"]}]
    for key, value in [
        ("containers/0/image", new["image"]),
        (f"containers/0/env/{index}/value", new["image"]),
        ("containers/0/volumeMounts", mounts),
        ("volumes", volumes),
    ]:
        patch.append({"op": "replace", "path": "/spec/template/spec/" + key, "value": value})
    return patch


def main():
    desired, = [d for d in yaml.safe_load_all(sys.stdin) if d and d["kind"] == "Deployment"
                and d["metadata"]["name"] == "spark-decision"]
    current = json.loads(subprocess.check_output(K + ["get", DEPLOYMENT, "-o", "json"]))
    patch = prepare(current, desired)
    result = json.loads(subprocess.check_output(K + [
        "patch", DEPLOYMENT, "--type=json", "-p", json.dumps(patch),
        "--dry-run=server", "-o", "json",
    ]))
    spec = result["spec"]["template"]["spec"]
    driver, = spec["containers"]
    require(not CODE.intersection(v["name"] for v in spec["volumes"]), "Code volumes remain")
    require(not CODE.intersection(v["name"] for v in driver["volumeMounts"]), "Code mounts remain")
    require(driver["image"] == env(driver)["SPARK_IMAGE"]["value"] ==
            desired["spec"]["template"]["spec"]["containers"][0]["image"], "Unexpected image")
    json.dump(patch, sys.stdout, indent=2)


if __name__ == "__main__":
    main()
