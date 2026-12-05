"""Real V2 (no-pool points) score outputs wrapped in a synthetic report round.

The financial side is the unchanged ordinary engine; only the report provider
proof is synthetic. ``fixtures/forecast_bonus_frozen_main.json`` holds
the score digests and the ``gate``/``bonus-20`` vectors these cases produced on
``origin/main`` before ``bonus-110-split-v1`` existed. Regenerate it only from
a checkout without this change:

    python -m noah.core.tests.forecast_bonus_cases > frozen.json
"""

import copy
import hashlib
import json

from noah.chain.ss58 import address_of
from noah.core.calculation_record import encoded
from noah.core.report_publication import derive_vector, semantic_digest
from noah.reports.tests.test_adjudication_contract import request as base_request

R = 10**9
STEADY = (100 * R, 50 * R, 0)  # earns 100, covers its 50% obligation exactly
UNCOVERED = (100 * R, 0, 0)

# name -> (histories, report outcome per uid, owner uids)
CASES = {
    "mature-mixed": (
        [
            [STEADY] * 95,                          # full maturity, no debt
            [STEADY] * 93 + [UNCOVERED] * 2,        # first uncovered day (missed 1)
            [STEADY] * 92 + [UNCOVERED] * 3,        # second uncovered day (missed 2)
            [(0, 0, 0)] * 95,                       # registered, never earned
            [(100 * R, 100 * R, 0)] * 95,           # surplus contributor
        ],
        ["verified", "verified", "verified", "unresolved", "confirmed_failure"],
        [],
    ),
    "young": (
        [[STEADY] * 3, [STEADY] + [UNCOVERED] * 2, [(7 * R, 4 * R, 0)] * 3],
        ["verified", "not_required", "verified"],
        [],
    ),
    "ties-and-owner": (
        [[STEADY] * 40, [STEADY] * 40, [STEADY] * 40, [(3 * R, 2 * R, 0)] * 40],
        ["verified", "verified", "verified", "verified"],
        [2],
    ),
}


def hexkey(kind, uid):
    return bytes([kind, uid + 1] * 16).hex()


def scored(name):
    """(request, result, score, submission) for one case, from the real engine."""
    from noah.points import onboarding
    from noah.points.engine import evaluate
    from noah.points.tests.test_no_pool import economics_fixture

    histories, outcomes, owners = CASES[name]
    raw = economics_fixture(histories)
    for miner in raw["miners"]:
        miner["coldkey"] = address_of(bytes.fromhex(hexkey(0xC0, miner["uid"])))
    identities = {str(m["uid"]): m["coldkey"] for m in raw["miners"]}
    raw.update(pointsHotkeys=identities, pointsOwners=dict(identities),
               pointsRules=onboarding.RULES, pointsExcludedUids=sorted(owners))
    score = evaluate(raw)

    request = base_request()
    template = request["scored_seats"][0]
    request["scored_seats"] = [
        {**copy.deepcopy(template), "uid": uid, "hotkey": hexkey(0xA0, uid), "coldkey": hexkey(0xC0, uid)}
        for uid in range(len(histories))]
    round_sha = semantic_digest(request["policy"]["required_rounds"][0])
    decisions = []
    for seat, outcome in zip(request["scored_seats"], outcomes):
        effect = "zero" if outcome == "confirmed_failure" else "preserve"
        decision = {k: seat[k] for k in ("uid", "hotkey", "coldkey", "registration_block")}
        decision.update(effect=effect, outcome=outcome,
                        rounds=[dict(round_sha256=round_sha, effect=effect, outcome=outcome,
                                     status="VERIFIED" if outcome == "verified" else "MISMATCH",
                                     reason="exact_match" if outcome == "verified" else "outputs_differ")])
        decisions.append(decision)
    result = dict(schema="noah.report-adjudication-result/1", manifest_sha256="cc" * 32,
                  request_sha256=semantic_digest(request), policy_sha256=request["policy_sha256"],
                  status="COMPLETE", scored_decisions=decisions,
                  rounds=[dict(round_sha256=round_sha, required_roster_sha256="dd" * 32,
                               evaluation=request["evaluation"],
                               readers={"reader_a": "ee" * 32, "reader_b": "ff" * 32},
                               engine_sha256="01" * 32, calculation_sha256="02" * 32,
                               verdicts_sha256="03" * 32, resolved=True)])
    hotkeys = {str(row["uid"]): address_of(bytes.fromhex(row["hotkey"])) for row in request["scored_seats"]}
    submission = dict(live_uids=sorted(set(range(len(histories))) | set(owners)), owner_uids=sorted(owners),
                      fixture_hotkeys=hotkeys, chain_hotkeys=dict(hotkeys))
    return request, result, score, submission


def vector(name, **kwargs):
    request, result, score, submission = scored(name)
    return derive_vector(score, request, result, result["manifest_sha256"], submission, **kwargs)


def snapshot():
    """Canonical record of what the current source computes for every case."""
    record = {}
    for name in CASES:
        _, _, score, _ = scored(name)
        record[name] = dict(
            score_sha256=hashlib.sha256(encoded(score)).hexdigest(),
            default={str(k): v for k, v in vector(name).items()},
            gate={str(k): v for k, v in vector(name, reward="gate").items()},
            bonus20={str(k): v for k, v in vector(name, reward="bonus-20").items()},
        )
    return record


if __name__ == "__main__":
    print(json.dumps(snapshot(), indent=1, sort_keys=True))
