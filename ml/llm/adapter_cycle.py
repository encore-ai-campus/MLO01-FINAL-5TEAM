"""One situation training and comparison cycle. Caller supplies the trainer, clock and transport."""
from copy import deepcopy
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import random

from . import adapter_gate as gate
from .focused_prompt import direct_messages, direct_turn
from .generation import CATALOG_SHA256, _parse
from .question_bank import BANK, verified_selection
from .situation_prompt import EXAMPLES, user_message

_TRAINING = BANK.with_name("training.json")
_TRAIN_SHA = "464a40b7558de2faa9c02aaf5da1021dd01a4edad007365f421fa58681edeee3"
_PARTS = ("base_sha256", "prompt_sha256", "generation_sha256")


def _encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _hash(obj):
    return gate._sha(_encode(obj))


def _training_rows(contract, seed):
    raw = _TRAINING.read_bytes()
    if sha256(raw).hexdigest() != _TRAIN_SHA:
        raise ValueError("Unverified training set")
    excluded = {key for key, *_ in EXAMPLES}
    rows = []
    for group in _parse(raw.decode("utf-8"))["questions"]:
        if group["id"] in excluded:
            continue
        answer = _encode(group["expected"])
        contract.validate(answer)
        for index, text in enumerate([group["question"], *group["paraphrases"]]):
            rows.append(dict(source=group["id"], variant=index, user=direct_turn(user_message(text)), answer=answer))
    if len(rows) != 275 or type(seed) is not int:
        raise ValueError("Unexpected training split or seed")
    random.Random(seed).shuffle(rows)
    return rows


def _check_parameters(contract, params):
    required = {"model", "structured_outputs", "temperature", "n", "stream"}
    if not required <= params.keys() <= required | {"max_tokens", "chat_template_kwargs"}:
        raise ValueError("Unexpected comparison parameters")
    if params["structured_outputs"] != contract.structured_outputs() or params.get("chat_template_kwargs", {}) != {}:
        raise ValueError("Unexpected generation format or chat template")
    if type(params["n"]) is not int or params["n"] != 1 or params["stream"] is not False:
        raise ValueError("Expected one non-streaming reply")
    if type(params["temperature"]) not in (int, float) or params["temperature"] != 0:
        raise ValueError("Expected greedy decoding")
    if "max_tokens" in params and (type(params["max_tokens"]) is not int or params["max_tokens"] <= 0):
        raise ValueError("Invalid generation limit")


def _verify_settings(contract, spec):
    base, settings = spec["base"], spec["settings"]
    gate._fields(base, {"model", "revision", "files"})
    gate._fields(settings, {"engine", "parameters"})
    engine, params = settings["engine"], settings["parameters"]
    if not isinstance(engine, dict) or not isinstance(params, dict) or not isinstance(spec["training"], dict):
        raise ValueError("Missing training or inference settings")
    for key in ("model", "revision"):
        if not isinstance(base[key], str) or not base[key].strip() or engine.get(key) != base[key]:
            raise ValueError("Base identity differs")
    if not isinstance(base["files"], dict) or not base["files"] or params.get("model") != base["model"]:
        raise ValueError("Missing base files or wrong model")
    alias = engine.get("candidate")
    if not isinstance(alias, str) or not alias.strip() or alias.strip() == base["model"]:
        raise ValueError("Missing or ambiguous candidate alias")
    _check_parameters(contract, params)


def _inputs(contract, catalog, spec):
    _verify_settings(contract, spec)
    questions_sha, answers = gate._selection_records(contract)
    bank = _parse(verified_selection(BANK.read_bytes()))
    chats = {row["id"]: direct_messages(catalog, row["question"])
             for row in bank["questions"] if row["kind"] == "situation"}
    prefix = next(iter(chats.values()))[:-1]
    source = Path(__file__).with_name("focused_prompt.py").read_bytes()
    context = dict(purpose="select", scope="situation", questions_sha256=questions_sha,
                   settings_sha256=_hash(spec["settings"]), base_sha256=_hash(spec["base"]),
                   prompt_sha256=_hash(dict(prefix=prefix, source=sha256(source).hexdigest())),
                   catalog_sha256=CATALOG_SHA256, generation_sha256=contract.generation_sha256)
    payload = dict(**spec["base"], prefix=prefix, samples=_training_rows(contract, spec["training"].get("seed")),
                   settings=spec["training"])
    return chats, context, answers, _encode(payload).encode("utf-8")


def _review(spec, stamp):
    gate._fields(spec, {"base", "settings", "training", "selection", "base_review_sha256", "approval",
                        "previous_bundle_sha256", "probe_questions_sha256"})
    if gate._prerequisite(spec, stamp) or gate._approved_margin(spec["approval"], stamp) != Fraction(1, 5):
        raise ValueError("Missing review or wrong approved gain")
    if not all(gate._digest(spec[k]) for k in ("previous_bundle_sha256", "probe_questions_sha256")):
        raise ValueError("Missing prior worker or probes")


def _freeze(spec, inputs, receipt, ops):
    _, context, answers, payload = inputs
    gate._fields(receipt, {"training_sha256", "adapter_sha256"})
    if receipt["training_sha256"] != sha256(payload).hexdigest() or not gate._digest(receipt["adapter_sha256"]):
        raise ValueError("Training receipt does not match input")
    plan = dict(context=context, questions=answers, selection=spec["selection"],
                base_review_sha256=spec["base_review_sha256"], candidate_adapter_sha256=receipt["adapter_sha256"],
                previous_bundle_sha256=spec["previous_bundle_sha256"],
                probe_questions_sha256=spec["probe_questions_sha256"], approval=spec["approval"])
    gate._candidate_digest(plan)
    if ops.freeze(_encode(plan)) != _hash(plan):
        raise ValueError("Saved comparison plan differs")
    return plan


def _collect(chats, settings, adapter, ops):
    replies = {}
    for key, messages in chats.items():
        request = deepcopy(dict(messages=messages, **settings["parameters"]))
        if adapter is not None:
            request["model"] = settings["engine"]["candidate"]
        try:
            replies[key] = ops.complete(key, request, adapter)
        except TimeoutError:
            replies[key] = {"failure": "timeout"}
    return replies


def run_cycle(contract, catalog, spec_raw, expected_sha256, ops):
    """Return the exact comparison evidence. Never activate a candidate here."""
    if gate._sha(spec_raw) != expected_sha256:
        raise ValueError("Cycle specification changed")
    spec = _parse(spec_raw)
    before = gate._utc(ops.now())
    _review(spec, before)
    inputs = _inputs(contract, catalog, spec)
    receipt = ops.train(inputs[3])
    plan = _freeze(spec, inputs, receipt, ops)
    started = ops.now()
    if gate._utc(started) < before:
        raise ValueError("Clock moved backwards")
    run = dict(plan_sha256=_hash(plan), started_at_utc=started)
    for name, adapter in (("base", None), ("candidate", plan["candidate_adapter_sha256"])):
        replies = _collect(inputs[0], spec["settings"], adapter, ops)
        run[name] = dict(context=plan["context"], responses=replies, adapter_sha256=adapter)
    report = gate.evaluate_adapter(contract, _encode(plan), run["plan_sha256"], _encode(run))
    bundle = {key: plan["context"][key] for key in _PARTS}
    bundle["adapter_sha256"] = plan["candidate_adapter_sha256"]
    return dict(spec_sha256=expected_sha256, training_sha256=receipt["training_sha256"],
                plan=plan, run=run, report=report, bundle=bundle)


def verify_readback(bundle, registration, worker):
    """Compare a registry version with a worker read. This does not permit activation."""
    gate._fields(bundle, {*_PARTS, "adapter_sha256"})
    if not all(gate._digest(value) for value in bundle.values()):
        raise ValueError("Invalid bundle parts")
    expected = gate._sha(json.dumps(bundle, sort_keys=True, separators=(",", ":")))
    for row in (registration, worker):
        gate._fields(row, {"version", "bundle_sha256", "scope"})
        if not isinstance(row["version"], str) or not row["version"].strip():
            raise ValueError("Missing version")
        if row["bundle_sha256"] != expected or row["scope"] != "situation":
            raise ValueError("Different bundle or route")
    if registration != worker:
        raise ValueError("Worker read a different registry version")
