"""Versioned ordinary onboarding. Frozen predecessor policies remain replayable."""

from dataclasses import replace

from .ledger import Q, State

MODE = "points-204040-v5"
PROFILE = "mainnet-production-points-204040-v5"
POLICY = "noah-points-204040-90d-no-pool/5"
V6_MODE = "points-204040-v6"
V6_PROFILE = "mainnet-production-points-204040-v6"
V6_POLICY = "noah-points-204040-90d-no-pool/6"
V6_SCHEMA = "noah-points-policy/6"
V6_RULE = "noah-deposit-zero-credit/1"
V2_2_MODE = "points-204040-v2-2"
V2_2_PROFILE = "mainnet-production-points-204040-v2-2"
# V2.2: the policy and schema keep their numeric revision (/7); only the mode and profile names say V2.2.
V2_2_POLICY = "noah-points-204040-90d-no-pool/7"  # V2.2
V2_2_SCHEMA = "noah-points-policy/7"  # V2.2
V2_2_RULE = "deposit-obligation-10/1"
V2_2_OBLIGATION_BPS = 1000
SWITCH_FIELD = "pointsNoahCreditSwitchDay"
OBLIGATION_FIELD = "pointsObligationSwitchDay"
PREDECESSOR_FIELD = "pointsPredecessorMode"
ORDINARY_MODES = (MODE, V6_MODE, V2_2_MODE)
V2_2_FIELDS = {
    "schema",
    "policy",
    "predecessor_json",
    "predecessor_sha256",
    "switch_day",
    "rule",
    "obligation_bps",
}
V6_FIELDS = {
    "schema",
    "policy",
    "predecessor_json",
    "predecessor_sha256",
    "switch_day",
    "rule",
}
RULES = dict(
    base=20,
    contribution=40,
    target=50,
    bonusAt=75,
    maturityStart=1,
    maturityDays=90,
    maturityCurve=2,
    consistency=40,
    consistencyDays=30,
    consistencyCurve=2,
    debtKeep=50,
    debtZero=2,
)


def validate(value):
    if (
        not isinstance(value, dict)
        or value != RULES
        or any(type(v) is not int for v in value.values())
    ):
        raise ValueError("unsupported ordinary onboarding rules")
    return RULES


def enabled(adapter):
    return getattr(adapter, "scoring_mode", None) == MODE


def v6_enabled(adapter):
    return getattr(adapter, "scoring_mode", None) == V6_MODE


def v2_2_enabled(adapter):
    return getattr(adapter, "scoring_mode", None) == V2_2_MODE


def no_pool_mode(adapter):
    mode = adapter if isinstance(adapter, str) else getattr(adapter, "scoring_mode", None)
    return mode in ORDINARY_MODES


def validate_switch_day(value):
    if type(value) is not int or not 0 <= value <= 2**53 - 1:
        raise ValueError("invalid NOAH credit switch day")
    return value


def validate_obligation_switch(credit, obligation, predecessor_mode=None):
    validate_switch_day(credit)
    validate_switch_day(obligation)
    if predecessor_mode is not None:
        if predecessor_mode != MODE or credit != obligation:
            raise ValueError("direct V2.2 requires the V5 predecessor and one shared switch day")
    elif obligation <= credit:
        raise ValueError("obligation switch day must follow the NOAH credit switch")


def initial_state():
    # Registration is day zero. First covered earning day starts the 90-day ramp.
    return replace(
        State(), baseline=20 * Q, maturity=Q // 100, points=Q // 5, last_compliant=Q // 5
    )


def manifest(pricing_manifest, *, mode=None, switch_day=None, obligation_switch_day=None, predecessor_mode=None, zero_predecessor_reference=None):
    selected = MODE if mode is None else mode
    if selected not in ORDINARY_MODES:
        raise ValueError("unsupported ordinary scoring mode")
    policy = V2_2_POLICY if selected == V2_2_MODE else V6_POLICY if selected == V6_MODE else POLICY
    if selected in (V6_MODE, V2_2_MODE):
        validate_switch_day(switch_day)
    if selected == V2_2_MODE:
        validate_switch_day(obligation_switch_day)
        validate_obligation_switch(switch_day, obligation_switch_day, predecessor_mode)
    elif predecessor_mode is not None:
        raise ValueError("direct predecessor requires V2.2")
    from ..core.calculation_record import digest, encoded

    result = {**pricing_manifest, "policy": policy, "scoring_mode": selected, "rules": RULES}
    result["pricing_policy_sha256"] = pricing_manifest["sha256"]
    body = {"pricing": pricing_manifest, "rules": RULES, "policy": policy}
    if selected in (V6_MODE, V2_2_MODE):
        result["noah_credit_switch_day"] = switch_day
        body["noah_credit_switch_day"] = switch_day
    if selected == V6_MODE:
        result["rule"] = V6_RULE
        body["rule"] = V6_RULE
    if selected == V2_2_MODE:
        result["rule"] = V2_2_RULE
        result["obligation_bps"] = V2_2_OBLIGATION_BPS
        result["obligation_switch_day"] = obligation_switch_day
        body["rule"] = V2_2_RULE
        body["obligation_bps"] = V2_2_OBLIGATION_BPS
        body["obligation_switch_day"] = obligation_switch_day
    if predecessor_mode is not None:
        result["predecessor_mode"] = predecessor_mode
        body["predecessor_mode"] = predecessor_mode
    if zero_predecessor_reference is not None:
        from .zero_predecessor import validate_reference
        if selected != V2_2_MODE or predecessor_mode != MODE:
            raise ValueError("zero predecessor requires explicit direct V5 transition")
        validate_reference(zero_predecessor_reference, obligation_switch_day)
        result["zero_predecessor_reference"] = zero_predecessor_reference
        body["zero_predecessor_reference"] = zero_predecessor_reference
    result["sha256"] = digest(encoded(body))
    return result


def validate_v6_document(document):
    """Hash-locked successor of the installed V5 policy. Preparation is not activation."""
    import hashlib
    import json

    from . import ema_policy
    from .amendment import _unique

    if type(document) is not dict or set(document) != V6_FIELDS:
        raise ValueError("unexpected V2.1 policy fields")
    if (document["schema"], document["policy"], document["rule"]) != (V6_SCHEMA, V6_POLICY, V6_RULE):
        raise ValueError("unsupported V2.1 policy identity")
    validate_switch_day(document["switch_day"])
    text = document["predecessor_json"]
    if (
        type(text) is not str
        or hashlib.sha256(text.encode("utf-8")).hexdigest() != document["predecessor_sha256"]
    ):
        raise ValueError("V2.1 predecessor bytes differ")
    predecessor = json.loads(text, object_pairs_hook=_unique)
    if predecessor.get("schema") != ema_policy.SCHEMA:
        raise ValueError("V2.1 requires the installed V2 EMA policy as predecessor")
    ema_policy.validate_document(predecessor)
    cutoff = ema_policy.baseline(predecessor)["migration"]["cutoff_day"]
    if document["switch_day"] <= cutoff:
        raise ValueError("V2.1 switch day must follow the pinned legacy cutoff")
    return predecessor


def v6_predecessor(document):
    return validate_v6_document(document)


def build_v6_policy(predecessor_bytes, switch_day):
    """Build a held successor document. Writing it into a live runtime is a separate step."""
    import hashlib
    import json

    from .amendment import _unique

    if type(predecessor_bytes) is not bytes:
        raise ValueError("exact V2 policy bytes required")
    text = predecessor_bytes.decode("utf-8")
    json.loads(text, object_pairs_hook=_unique)
    document = dict(
        schema=V6_SCHEMA,
        policy=V6_POLICY,
        predecessor_json=text,
        predecessor_sha256=hashlib.sha256(predecessor_bytes).hexdigest(),
        switch_day=switch_day,
        rule=V6_RULE,
    )
    validate_v6_document(document)
    return document


def validate_v2_2_document(document):
    """Exact V6 successor, or explicitly direct successor of the installed V5 EMA policy."""
    import hashlib
    import json

    from .amendment import _unique

    if type(document) is not dict or set(document) not in (V2_2_FIELDS, V2_2_FIELDS | {"predecessor_mode"}, V2_2_FIELDS | {"predecessor_mode", "zero_predecessor_reference"}):
        raise ValueError("unexpected V2.2 policy fields")
    if (document["schema"], document["policy"], document["rule"], document["obligation_bps"]) != (
        V2_2_SCHEMA,
        V2_2_POLICY,
        V2_2_RULE,
        V2_2_OBLIGATION_BPS,
    ):
        raise ValueError("unsupported V2.2 policy identity")
    validate_switch_day(document["switch_day"])
    text = document["predecessor_json"]
    if (
        type(text) is not str
        or hashlib.sha256(text.encode("utf-8")).hexdigest() != document["predecessor_sha256"]
    ):
        raise ValueError("V2.2 predecessor bytes differ")
    predecessor = json.loads(text, object_pairs_hook=_unique)
    if "predecessor_mode" in document:
        from . import ema_policy
        if document["predecessor_mode"] != MODE or predecessor.get("schema") != ema_policy.SCHEMA:
            raise ValueError("direct V2.2 requires the installed V5 EMA policy")
        ema_policy.validate_document(predecessor)
        if document["switch_day"] <= ema_policy.baseline(predecessor)["migration"]["cutoff_day"]:
            raise ValueError("V2.2 switch day must follow the pinned legacy cutoff")
    else:
        validate_v6_document(predecessor)
        if document["switch_day"] <= predecessor["switch_day"]:
            raise ValueError("V2.2 switch day must follow the NOAH credit switch")
    if "zero_predecessor_reference" in document:
        from .zero_predecessor import validate_reference
        validate_reference(document["zero_predecessor_reference"], document["switch_day"])
    return predecessor


def v2_2_components(document):
    predecessor = validate_v2_2_document(document)
    direct = document.get("predecessor_mode") == MODE
    return dict(predecessor=predecessor,
                pricing=predecessor if direct else validate_v6_document(predecessor),
                previous_mode=MODE if direct else V6_MODE,
                noah_credit_switch_day=document["switch_day"] if direct else predecessor["switch_day"])


def build_v2_2_policy(predecessor_bytes, switch_day):
    """Build held V2.2 from exact installed V5 EMA or V2.1 policy bytes."""
    import hashlib
    import json

    from .amendment import _unique

    if type(predecessor_bytes) is not bytes:
        raise ValueError("exact installed V5 or V2.1 policy bytes required")
    text = predecessor_bytes.decode("utf-8")
    json.loads(text, object_pairs_hook=_unique)
    document = dict(
        schema=V2_2_SCHEMA,
        policy=V2_2_POLICY,
        predecessor_json=text,
        predecessor_sha256=hashlib.sha256(predecessor_bytes).hexdigest(),
        switch_day=switch_day,
        rule=V2_2_RULE,
        obligation_bps=V2_2_OBLIGATION_BPS,
    )
    from . import ema_policy
    if json.loads(text, object_pairs_hook=_unique).get("schema") == ema_policy.SCHEMA:
        document["predecessor_mode"] = MODE
    validate_v2_2_document(document)
    return document


def check_v6_transition(adapter, document):
    """Validate the first selection while the exact V2 policy is still installed."""
    import json
    import os
    from fnmatch import fnmatchcase

    from .state_files import directory, read

    validate_v6_document(document)
    root = adapter._submitted_record_dir
    pending = getattr(adapter, "_publish_intent", None)
    if pending is not None and pending.load() is not None:
        raise ValueError("pending publication forbids V2.1 switch")
    with directory(root) as scores:
        if read(scores, "points-policy.json") != document["predecessor_json"].encode("utf-8"):
            raise ValueError("first V2.1 selection requires the exact installed V2 policy")
        entries = set(os.listdir(scores))
        if entries.intersection(("starter-pending.json", "starter-intent.json")):
            raise ValueError("pending starter publication forbids V2.1 switch")
        for name in sorted(entries):
            if not fnmatchcase(name, "day-*.calculation.json"):
                continue
            try:
                record = json.loads(read(scores, name))
            except (OSError, TypeError, ValueError) as exc:
                raise ValueError("unsafe retained calculation") from exc
            day = record.get("day") if isinstance(record, dict) else None
            if type(day) is not int or day < 0 or name != f"day-{day}.calculation.json":
                raise ValueError("invalid retained calculation day")
            if day >= document["switch_day"]:
                # Successor calculations are valid only after the successor policy is durable.
                raise ValueError("a retained calculation already exists on or after the switch day")
    require_v2_cutover_day(adapter, document, root)
    return document


def require_v2_cutover_day(adapter, document, root):
    """The last V2 daily must already be finalized before selecting V2.1."""
    import json

    from ..core.burn_publication import confirmed_transition
    from ..core.calculation_record import CalculationEvidenceRefused
    from ..core.publish_intent import PublicationStatusUnknown
    from . import ema_policy
    from .mode import check_confirmed_daily, source_mode
    from .state_files import read_file

    switch = document["switch_day"]
    day = switch - 1
    chain = adapter.runner_chain
    latest = (chain.block_timestamp(chain.head_block()) - adapter.day_anchor_ts) // 86400 - 1
    if latest not in (day, switch):
        raise ValueError("V2.1 requires the planned last V2 closed day")
    try:
        daily = read_file(root, f"day-{day}.submitted.json")
        record = confirmed_transition(root, day) or json.loads(daily)
        reference = record["calculation_evidence"]
        mode, context, proof = source_mode(root, reference)
        predecessor = manifest(ema_policy.manifest(validate_v6_document(document), adapter.netuid))
        if mode != MODE or proof["day"] != day or context.get("points_policy") != predecessor:
            raise ValueError("last V2 calculation differs from predecessor")
        check_confirmed_daily(adapter, reference, proof, predecessor)
    except (OSError, KeyError, TypeError, ValueError, PublicationStatusUnknown, CalculationEvidenceRefused) as exc:
        raise ValueError("V2.1 requires the last pre-switch V2 daily confirmation") from exc


def check_v2_2_transition(adapter, document):
    """Validate the first selection while the exact V2.1 policy is still installed."""
    import json
    import os
    from fnmatch import fnmatchcase

    from .state_files import directory, read

    validate_v2_2_document(document)
    root = adapter._submitted_record_dir
    pending = getattr(adapter, "_publish_intent", None)
    if pending is not None and pending.load() is not None:
        raise ValueError("pending publication forbids V2.2 switch")
    with directory(root) as scores:
        if read(scores, "points-policy.json") != document["predecessor_json"].encode("utf-8"):
            raise ValueError("first V2.2 selection requires the exact installed predecessor policy")
        entries = set(os.listdir(scores))
        if entries.intersection(("starter-pending.json", "starter-intent.json")):
            raise ValueError("pending starter publication forbids V2.2 switch")
        for name in sorted(entries):
            if not fnmatchcase(name, "day-*.calculation.json"):
                continue
            try:
                record = json.loads(read(scores, name))
            except (OSError, TypeError, ValueError) as exc:
                raise ValueError("unsafe retained calculation") from exc
            day = record.get("day") if isinstance(record, dict) else None
            if type(day) is not int or day < 0 or name != f"day-{day}.calculation.json":
                raise ValueError("invalid retained calculation day")
            if day >= document["switch_day"]:
                raise ValueError("a retained calculation already exists on or after the switch day")
    require_v6_cutover_day(adapter, document, root)
    return document


def require_v6_cutover_day(adapter, document, root):
    """The actual last V5/V2.1 daily must be finalized on both readers before V2.2."""
    import json

    from ..core.burn_publication import confirmed_transition
    from ..core.calculation_record import CalculationEvidenceRefused
    from ..core.publish_intent import PublicationStatusUnknown
    from . import ema_policy
    from .mode import check_confirmed_daily, source_mode
    from .state_files import read_file

    label = "V5" if document.get("predecessor_mode") == MODE else "V2.1"
    switch = document["switch_day"]
    day = switch - 1
    chain = adapter.runner_chain
    latest = (chain.block_timestamp(chain.head_block()) - adapter.day_anchor_ts) // 86400 - 1
    if latest not in (day, switch):
        raise ValueError(f"V2.2 requires the planned last {label} closed day")
    if "zero_predecessor_reference" in document:
        from .zero_predecessor import verify
        verify(adapter, document, root)
        return
    try:
        daily = read_file(root, f"day-{day}.submitted.json")
        record = confirmed_transition(root, day) or json.loads(daily)
        reference = record["calculation_evidence"]
        mode, context, proof = source_mode(root, reference)
        parts = v2_2_components(document)
        predecessor = manifest(
            ema_policy.manifest(parts["pricing"], adapter.netuid),
            mode=parts["previous_mode"],
            switch_day=parts["noah_credit_switch_day"] if parts["previous_mode"] == V6_MODE else None,
        )
        if mode != parts["previous_mode"] or proof["day"] != day or context.get("points_policy") != predecessor:
            raise ValueError("last predecessor calculation differs from policy")
        check_confirmed_daily(adapter, reference, proof, predecessor, require_paired=True)
    except (OSError, KeyError, TypeError, ValueError, PublicationStatusUnknown, CalculationEvidenceRefused) as exc:
        raise ValueError(f"V2.2 requires the last pre-switch {label} daily confirmation") from exc


def excluded(raw):
    value = raw.get("pointsExcludedUids")
    if (
        not isinstance(value, list)
        or any(type(u) is not int or u < 0 for u in value)
        or value != sorted(set(value))
    ):
        raise ValueError("ordinary onboarding requires explicit owner-seat exclusions")
    return set(value)


def main(argv=None):
    import argparse
    import hashlib
    import json
    from pathlib import Path

    from ..core.calculation_record import encoded
    from .amendment import _unique

    parser = argparse.ArgumentParser(
        description=(
            "Prepare a held V2.1 NOAH credit policy, or with --obligation a held V2.2 "
            "(10% obligation) policy from the exact installed V5 or V2.1 policy. This only writes "
            "a new local file; it activates nothing, selects no scoring mode and changes no host."
        )
    )
    parser.add_argument("--predecessor", type=Path, required=True)
    parser.add_argument("--predecessor-sha256", required=True)
    parser.add_argument("--switch-day", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--obligation",
        action="store_true",
        help=(
            "Build the V2.2 (points-204040-v2-2, deposit-obligation-10/1) successor. The predecessor "
            "must be the installed V5 EMA or V2.1 policy. Preparation only: it activates nothing."
        ),
    )
    args = parser.parse_args(argv)
    original = args.predecessor.read_bytes()
    if hashlib.sha256(original).hexdigest() != args.predecessor_sha256:
        raise ValueError("predecessor digest differs")
    if args.obligation:
        document = build_v2_2_policy(original, args.switch_day)
    else:
        document = build_v6_policy(original, args.switch_day)
    result = encoded(document)
    if args.predecessor.read_bytes() != original:
        raise ValueError("predecessor changed")
    with args.output.open("xb") as stream:
        stream.write(result)
    print(json.dumps({"status": "prepared-only", "policy": document["policy"],
                      "switch_day": args.switch_day,
                      "sha256": hashlib.sha256(result).hexdigest()}))


if __name__ == "__main__":
    main()
