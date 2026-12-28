"""Compile the pinned interpretation.v1 conditions into branches for constrained decoding."""

NULL = {"type": "null"}


def _ref(name):
    return {"$ref": f"#/$defs/{name}"}


def _object(base, **restrictions):
    fields = base["properties"] | restrictions
    return {
        "type": base["type"],
        "properties": {name: fields[name] for name in base["required"]},
        "required": base["required"],
        "additionalProperties": base["additionalProperties"],
    }


def _without_annotations(value):
    if isinstance(value, list):
        return [_without_annotations(x) for x in value]
    if isinstance(value, dict):
        return {k: _without_annotations(v) for k, v in value.items() if k != "description"}
    return value


def _change_branches(change):
    """An attribute with a unit must be numeric, even for equality."""
    p = change["properties"]
    for field in p["field"]["enum"]:
        base = _object(change, field={"const": field},
                       name=_ref("text") if field == "attribute" else NULL)
        yield _object(base, action={"const": "clear"}, operator=NULL,
                      value=NULL, upper=NULL, unit=NULL)
        for operator in ("eq", "neq"):
            actions = ["set", "add", "remove"] if operator == "eq" else ["set", "add"]
            equality = _object(base, action={"enum": actions}, operator={"const": operator},
                               upper=NULL)
            if field != "price":
                yield _object(equality, value=_ref("text"), unit=NULL)
            if field == "attribute":
                yield _object(equality, value=_ref("quantity_text"), unit=_ref("text"))
            if field == "price":
                yield _object(equality, value=_ref("price_text"))
        if field in {"price", "attribute"}:
            value = _ref("price_text" if field == "price" else "quantity_text")
            bound = _object(base, action={"enum": ["set", "add"]}, value=value)
            yield _object(bound, operator={"enum": ["lt", "lte", "gt", "gte"]}, upper=NULL)
            yield _object(bound, operator={"const": "between"}, upper=value)


def _definitions(spec):
    defs = spec["$defs"]
    change = defs["change"]
    result = {
        # The unanchored \S in the shared schema is a search, not a whole-string pattern.
        "text": {"type": defs["text"]["type"]},
        "reference": {"anyOf": defs["reference"]["oneOf"]},
        "ordinary": {"anyOf": list(_change_branches(change))},
    }
    for name in ("quantity_text", "price_text"):
        # xgrammar matches an entire string. Keep the lookahead in the final validator.
        pattern = defs[name]["pattern"].removesuffix(r"(?![\s\S])") + "$"
        result[name] = {"type": defs[name]["type"], "pattern": pattern}
    relative = _object(change, field={"const": "price"}, name=NULL,
                       action={"enum": ["set", "add"]},
                       operator={"enum": ["lower_than_reference", "higher_than_reference"]},
                       value=NULL, upper=NULL, unit=NULL)
    result["change"] = {"anyOf": [_ref("ordinary"), relative]}
    return result


def _root_branches(spec, keys):
    p = spec["properties"]
    # These three implications are sufficient for a single pinned version. Any
    # change to the source bytes must be reviewed before generating another schema.
    rules = {rule["if"]["properties"]["intent"]["const"]: rule["then"]["properties"]
             for rule in spec["allOf"] if "intent" in rule["if"]["properties"]}
    catalog_sort = next(rule["then"]["properties"]["sort"] for rule in spec["allOf"]
                        if "scope" in rule["if"]["properties"])
    for intent in p["intent"]["enum"]:
        restrictions = rules[intent]
        for scope in p["scope"]["enum"]:
            allowed = restrictions.get("scope", p["scope"])
            if scope not in allowed.get("enum", [allowed.get("const")]):
                continue
            categories = {"const": []}
            if intent == "situation":
                categories = {"type": "array", "items": {"enum": list(keys)},
                              "maxItems": p["categories"]["maxItems"]}
            base = _object(spec, intent={"const": intent}, scope={"const": scope},
                           categories=categories,
                           sort=catalog_sort if scope == "catalog" else p["sort"])
            yield from _reference_branches(base, restrictions.get("references", {}))


def _reference_branches(base, bounds):
    # Implication A => B is equivalent to (no A) OR (B with A optional).
    # For zero or multiple references, all price changes must be non-relative.
    references = {"type": "array", "items": _ref("reference")}
    yield _object(base, changes={"type": "array", "items": _ref("ordinary")},
                  references=references | bounds)
    if bounds.get("maxItems") != 0:
        yield _object(base, changes={"type": "array", "items": _ref("change")},
                      references=references | {"minItems": 1, "maxItems": 1})


def project(spec, categories):
    """Only for the reviewed source and category table checked by Interpretation."""
    return _without_annotations({
        "$defs": _definitions(spec),
        "anyOf": list(_root_branches(spec, categories)),
    })
