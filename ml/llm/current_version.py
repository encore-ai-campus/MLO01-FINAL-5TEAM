"""Read-only verification of MLflow's selected comparison version. Never changes serving."""
import re
from copy import deepcopy
from fractions import Fraction

from . import adapter_gate as gate
from .adapter_cycle import _encode, verify_readback


def _snapshot(client, name, row):
    number, tags = str(row.version), row.tags
    if row.name != name or str(row.status) != "READY" or not re.fullmatch("[1-9][0-9]*", number):
        raise ValueError("Unexpected registered model version")
    if not row.run_id or not gate._digest(tags["bundle_sha256"]) or tags["scope"] != "situation":
        raise ValueError("Missing comparison bundle or run")
    run = client.get_run(row.run_id).info
    if run.run_id != row.run_id or str(run.status) != "FINISHED":
        raise ValueError("Unverified source run")
    if row.source != run.artifact_uri.rstrip("/") + "/bundle":
        raise ValueError("Unexpected artifact source")
    return dict(version=number, bundle_sha256=tags["bundle_sha256"], run_id=row.run_id)


def _validate_result(receipt, plan, report):
    pin = gate._candidate_digest(plan)
    if report["candidate_bundle_sha256"] != pin or receipt["registration"]["bundle_sha256"] != pin:
        raise ValueError("Inconsistent candidate")
    if report["previous_bundle_sha256"] != plan["previous_bundle_sha256"]:
        raise ValueError("Different previous bundle")
    if not gate._digest(report["run_sha256"]) or not gate._digest(plan["probe_questions_sha256"]):
        raise ValueError("Missing comparison evidence")
    if any(receipt[key] != report[key] for key in ("run_sha256", "decision")):
        raise ValueError("Unrelated registration receipt")
    decision = report["decision"]
    if decision not in ("hold", "keep", "eligible_for_review"):
        raise ValueError("Unknown decision")
    if decision != "hold" and gate._metric_decision(report["models"], Fraction(1, 5))[0] != decision:
        raise ValueError("Decision differs from required improvement and precision")


def _check_tags(row, tags):
    if any(row.tags[key] != value for key, value in tags.items()):
        raise ValueError("Registry tags do not match the comparison")


def _candidate(client, receipt, tags):
    name, registration = receipt["model_name"], receipt["registration"]
    version = client.get_model_version(name, registration["version"])
    info = _snapshot(client, name, version)
    observed = dict(version=info["version"], scope=version.tags["scope"], bundle_sha256=info["bundle_sha256"])
    verify_readback(receipt["bundle"], registration, observed)
    _check_tags(version, tags)
    return info


class CurrentAudit:
    """One ordered inspection. Supply the verified comparison and independent probe results."""

    def __init__(self, client, alias, receipt, comparison):
        if not isinstance(alias, str) or not alias.strip() or alias.strip() != alias:
            raise ValueError("Explicit MLflow current alias required")
        self._plan = deepcopy(comparison["plan"])
        self._report = deepcopy(comparison["report"])
        _validate_result(receipt, self._plan, self._report)
        self._client = client
        self._alias = alias
        self._name = receipt["model_name"]
        self._tags = dict(training_sha256=comparison["training_sha256"], decision=receipt["decision"],
                          run_sha256=receipt["run_sha256"])
        if not gate._digest(self._tags["training_sha256"]):
            raise ValueError("Missing training digest")
        self._candidate = _candidate(client, receipt, self._tags)
        self._observations = []
        self._checks = dict(run_sha256=self._report["run_sha256"],
                            previous_worker_sha256=self._plan["previous_bundle_sha256"])
        self._status = "initial"

    def _read(self):
        row = self._client.get_model_version_by_alias(self._name, self._alias)
        if str(row.version) == self._candidate["version"]:
            _check_tags(row, self._tags)
        return _snapshot(self._client, self._name, row)

    def _inspect(self, stage, probe):
        checks = dict(self._checks, phase=stage, **{stage: deepcopy(probe)})
        if probe is not None and not gate._recorded_probe(checks, stage, self._plan["probe_questions_sha256"]):
            raise ValueError("Unrelated or malformed probe")
        expected = self._previous if stage == "restored" else self._candidate
        if probe is not None and probe["bundle_sha256"] != expected["bundle_sha256"]:
            raise ValueError("Probe belongs to another version")
        status = gate._switch_check(self._report, self._plan, _encode(checks))
        self._checks = checks
        return status

    def _record(self, stage, current, status):
        self._status = status
        self._observations.append(dict(current, stage=stage))
        return deepcopy(dict(model_name=self._name, alias=self._alias, candidate=self._candidate, tags=self._tags,
                             decision=self._report["decision"], status=status, observations=self._observations,
                             checks=self._checks))

    def before(self, probe):
        if self._status != "initial":
            raise ValueError("Repeated initial observation")
        current = self._read()
        if current["bundle_sha256"] != self._plan["previous_bundle_sha256"]:
            raise ValueError("Current model differs from the pinned prior bundle")
        if current["version"] == self._candidate["version"]:
            raise ValueError("Candidate is already current")
        self._previous = current
        if self._report["decision"] == "eligible_for_review":
            status = self._inspect("before", probe)
        elif probe is not None:
            raise ValueError("Unexpected switch probe for unchanged version")
        else:
            status = "verify_unchanged"
        return self._record("before", current, status)

    def after(self, probe):
        if self._status not in ("precheck_passed", "verify_unchanged"):
            raise ValueError("No valid prior observation")
        current = self._read()
        if self._status == "verify_unchanged":
            if current != self._previous or probe is not None:
                raise ValueError("Expected the same current version without a switch")
            status = self._report["decision"] + "_verified"
        else:
            if current != self._candidate:
                raise ValueError("Candidate did not become current")
            status = self._inspect("after", probe)
        return self._record("after", current, status)

    def restored(self, probe):
        if self._status != "rollback_required":
            raise ValueError("No failed candidate probe")
        current = self._read()
        if current != self._previous:
            raise ValueError("Previous MLflow version was not restored")
        return self._record("restored", current, self._inspect("restored", probe))
