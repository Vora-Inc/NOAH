"""Versioned points evaluator shared by previews and explicit runtime opt-in."""

from dataclasses import asdict, replace

from ..scoring.fixture_io import parse_fixture
from ..scoring.pay import weights_u16
from . import ema_policy, onboarding, swap_lineage
from .amendment import INPUT_SCHEMA as AMENDED_INPUT_SCHEMA
from .amendment import POLICY as AMENDED_POLICY
from . import ledger
from .ledger import State, settle

POLICY = "noah-points-402040-30d/2"
INPUT_SCHEMA = "noah-points-fixture/1"


def legacy_shape(raw):
    # For points, verified earnings are authoritative. Preserve the original
    # evidence; only the internal legacy parser view neutralizes its old flag.
    data = (
        {**raw, "schema": "noah-fixture/6"}
        if raw.get("schema") in (INPUT_SCHEMA, AMENDED_INPUT_SCHEMA, ema_policy.INPUT_SCHEMA)
        else dict(raw)
    )
    if isinstance(raw.get("miners"), list) and all(
        isinstance(m, dict) and isinstance(m.get("days"), dict) for m in raw["miners"]
    ):
        data["miners"] = [
            {
                **m,
                "days": {
                    day: {**v, "noFault": False}
                    if isinstance(v, dict) and v.get("noFault") is True
                    else v
                    for day, v in m["days"].items()
                },
            }
            for m in raw["miners"]
        ]
    data.pop("pointsExcludedUids", None)
    data.pop("pointsRules", None)
    data.pop(onboarding.SWITCH_FIELD, None)
    data.pop(onboarding.OBLIGATION_FIELD, None)
    data.pop(onboarding.PREDECESSOR_FIELD, None)
    data.pop(onboarding.MAINTENANCE_FIELD, None)
    from .any_deposit import FIELD as ANY_DEPOSIT_FIELD

    data.pop(ANY_DEPOSIT_FIELD, None)
    data.pop(onboarding.REGISTRATION_FIELD, None)
    data.pop(onboarding.FORECAST_FIELD, None)
    data.pop("pointsMigration", None)
    data.pop("pointsReceipts", None)
    data.pop("pointsHotkeys", None)
    data.pop("pointsOwners", None)
    data.pop("pointsPricing", None)
    data.pop("pointsPricingBoundary", None)
    data.pop(swap_lineage.FIELD, None)
    return data


def evaluate(raw):
    if swap_lineage.FIELD in raw:
        swap_lineage.validate(raw)
    if "pointsRules" in raw and raw.get("schema") != ema_policy.INPUT_SCHEMA:
        raise ValueError("ordinary onboarding requires points fixture schema /3")
    rules = onboarding.validate(raw["pointsRules"]) if "pointsRules" in raw else None
    switch_day = (
        onboarding.validate_switch_day(raw[onboarding.SWITCH_FIELD])
        if onboarding.SWITCH_FIELD in raw
        else None
    )
    if switch_day is not None and rules is None:
        raise ValueError("NOAH credit switch requires ordinary onboarding rules")
    obligation_day = (
        onboarding.validate_switch_day(raw[onboarding.OBLIGATION_FIELD])
        if onboarding.OBLIGATION_FIELD in raw
        else None
    )
    if obligation_day is not None and rules is None:
        raise ValueError("obligation switch requires ordinary onboarding rules")
    predecessor_mode = raw.get(onboarding.PREDECESSOR_FIELD)
    if onboarding.PREDECESSOR_FIELD in raw and predecessor_mode != onboarding.MODE:
        raise ValueError("invalid direct predecessor")
    if obligation_day is not None:
        onboarding.validate_obligation_switch(switch_day, obligation_day, predecessor_mode)
    elif onboarding.PREDECESSOR_FIELD in raw:
        raise ValueError("direct predecessor requires an obligation switch")
    maintenance_day = (
        onboarding.validate_switch_day(raw[onboarding.MAINTENANCE_FIELD])
        if onboarding.MAINTENANCE_FIELD in raw
        else None
    )
    from . import any_deposit

    any_deposit_from_day = (
        any_deposit.validate(raw[any_deposit.FIELD]) if any_deposit.FIELD in raw else None
    )
    if any_deposit_from_day is not None and maintenance_day is None:
        raise ValueError("any-deposit streak requires the maintenance deposit")
    if maintenance_day is not None:
        if obligation_day is None:
            raise ValueError("maintenance deposit requires the obligation switch")
        onboarding.validate_maintenance_switch(obligation_day, maintenance_day)
    # Policy /8 always names every live seat's current registration day.
    if (onboarding.REGISTRATION_FIELD in raw) != (maintenance_day is not None):
        raise ValueError("maintenance deposit requires current registration days")
    if (onboarding.FORECAST_FIELD in raw) != (maintenance_day is not None):
        raise ValueError("maintenance deposit requires forecast commits")
    excluded = onboarding.excluded(raw) if rules else set()
    if not rules and "pointsExcludedUids" in raw:
        raise ValueError("owner exclusions require ordinary onboarding")
    from .receipts import validate as validate_receipts

    ema = raw.get("schema") == ema_policy.INPUT_SCHEMA
    amended = ema or raw.get("schema") == AMENDED_INPUT_SCHEMA
    if not ema and any(k in raw for k in ("pointsPricing", "pointsPricingBoundary")):
        raise ValueError("old policy cannot carry EMA pricing")
    if not amended and any(
        key in raw for key in ("pointsReceipts", "pointsHotkeys", "pointsOwners")
    ):
        raise ValueError("old policy cannot carry amended dispositions")
    dispositions = validate_receipts(raw.get("pointsReceipts"), ema=ema) if amended else None
    fixture = parse_fixture(legacy_shape(raw))
    if amended:
        from .receipts import reconcile_fixture

        reconcile_fixture(raw, dispositions)
    if ema:
        from .ema_reference import validate_fixture

        validate_fixture(raw)
    if fixture.dials.target_fp != 500000000 or fixture.dials.ongoing_hold_rao != 0:
        raise ValueError("points candidate requires 50% and no holding gate")
    if fixture.eval_day > 2**53 - 1:
        raise ValueError("unsafe day")
    cutoff, balances = migration_balances(raw, fixture)
    registered = (
        onboarding.validate_registration_days(
            raw[onboarding.REGISTRATION_FIELD],
            [m.uid for m in fixture.miners if m.uid is not None],
            fixture.eval_day,
        )
        if maintenance_day is not None
        else {}
    )
    forecast = (
        onboarding.validate_forecast_commits(
            raw[onboarding.FORECAST_FIELD],
            [m.uid for m in fixture.miners if m.uid is not None],
            maintenance_day,
            fixture.eval_day,
        )
        if maintenance_day is not None
        else {}
    )
    miners = []
    scores = {}
    for miner in fixture.miners:
        if miner.uid is None:
            continue
        state = replay_state(
            miner,
            fixture.eval_day,
            cutoff=cutoff,
            balance=balances.get(miner.uid),
            rules=rules,
            noah_credit_switch_day=switch_day,
            obligation_switch_day=obligation_day,
            predecessor_mode=predecessor_mode,
            maintenance_day=maintenance_day,
            any_deposit_from_day=any_deposit_from_day,
            registration_start=onboarding.registration_start(
                maintenance_day, registered.get(miner.uid)
            ),
            forecast_commits=forecast.get(miner.uid),
        )
        # Owner seats and coldkey-swap zero-pay seats keep their computed
        # history but earn nothing today; a zero-pay seat's door is shut.
        zero_pay = miner.uid in fixture.zero_pay_uids
        if miner.uid in excluded or zero_pay:
            state = replace(state, points=0, last_compliant=0)
        scores[miner.uid] = state.points
        miners.append(
            dict(
                uid=miner.uid,
                coldkey=miner.coldkey,
                state={k: str(v) for k, v in asdict(state).items()},
                scoreFp=str(state.points * 1000),
                baseFp=str(state.points * 1000),
                payWeightFp=str(state.points * 1000),
                pciFp=str(state.contributed * 10**9 // state.earned if state.earned else 0),
                doorOpen=not zero_pay,
            )
        )
    return dict(
        schema=ema_policy.OUTPUT_SCHEMA
        if ema
        else "noah-points-output/2"
        if amended
        else "noah-points-output/1",
        **({"receiptDispositions": dispositions} if amended else {}),
        **(
            {
                "pricingReferences": raw["pointsPricing"],
                "pricingBoundary": raw["pointsPricingBoundary"],
            }
            if ema
            else {}
        ),
        policy=onboarding.V2_3_POLICY
        if maintenance_day is not None and fixture.eval_day >= maintenance_day
        else onboarding.V2_2_POLICY
        if obligation_day is not None and fixture.eval_day >= obligation_day
        else onboarding.V6_POLICY
        if switch_day is not None and fixture.eval_day >= switch_day
        else onboarding.POLICY
        if rules
        else ema_policy.POLICY
        if ema
        else AMENDED_POLICY
        if amended
        else POLICY,
        fixture=fixture.name,
        evalDay=fixture.eval_day,
        miners=sorted(miners, key=lambda r: r["uid"]),
        weightsU16={str(k): v for k, v in weights_u16(scores).items()},
    )


def replay_state(
    miner,
    eval_day,
    *,
    cutoff=-2,
    balance=None,
    rules=None,
    noah_credit_switch_day=None,
    obligation_switch_day=None,
    predecessor_mode=None,
    maintenance_day=None,
    registration_start=None,
    forecast_commits=None,
    any_deposit_from_day=None,
):
    """Pure per-lineage replay, including identities without an active UID.

    Days before ``noah_credit_switch_day`` keep the V5 deposit. From that day
    on, SN82 NOAH adds nothing and is not a penalty. Prepaid balance stays.
    Past NOAH is removed once from the lifetime deposit total used for the
    contribution bonus. Replaying from the start applies that removal once.
    From ``maintenance_day`` on, that pre-switch NOAH is passed to the ledger
    only for the maintenance deposit streak test; it is never re-added.

    ``registration_start`` (policy /8) is a current registration day on or
    after ``maintenance_day``. History then starts there from the initial
    state: no earlier pay, earnings, deposits, migrated balance or pre-switch
    NOAH count, and the previous day's earnings create no obligation on it.

    ``forecast_commits`` (policy /8) lists each day from ``maintenance_day``:
    1, 0 or None (no round). With it, every day from the maintenance day on,
    except the current registration day itself, is a daily requirement day.

    ``any_deposit_from_day`` (Dec 19, 2026) is the first day on which a seat at
    or above the 10% lifetime line keeps its streak with any deposit that day
    greater than zero. None, the default, keeps every day on V2.3.
    """
    if noah_credit_switch_day is not None:
        onboarding.validate_switch_day(noah_credit_switch_day)
        if rules is None:
            raise ValueError("NOAH credit switch requires ordinary onboarding rules")
    if obligation_switch_day is not None:
        onboarding.validate_switch_day(obligation_switch_day)
        if rules is None:
            raise ValueError("obligation switch requires ordinary onboarding rules")
        onboarding.validate_obligation_switch(noah_credit_switch_day, obligation_switch_day, predecessor_mode)
    elif predecessor_mode is not None:
        raise ValueError("direct predecessor requires an obligation switch")
    if maintenance_day is not None:
        if obligation_switch_day is None:
            raise ValueError("maintenance deposit requires the obligation switch")
        onboarding.validate_maintenance_switch(obligation_switch_day, maintenance_day)
    if registration_start is not None:
        onboarding.validate_switch_day(registration_start)
        if maintenance_day is None or registration_start < maintenance_day:
            raise ValueError("registration start requires a day on or after the maintenance day")
        # Nothing before the current registration counts, including a migrated balance.
        balance = None
    if forecast_commits is not None and maintenance_day is None:
        raise ValueError("forecast commits require the maintenance day")
    if any_deposit_from_day is not None and (
        type(any_deposit_from_day) is not int or any_deposit_from_day < 0
    ):
        raise ValueError("any-deposit streak start must be a whole day")
    state = onboarding.initial_state() if rules else State()
    noah_before = 0
    adjusted = False
    start = (
        miner.first_activity_day
        if registration_start is None
        else max(miner.first_activity_day, registration_start)
    )
    for day in range(start, eval_day + 1):
        if day == cutoff + 1 and balance is not None:
            state = replace(state, balance=balance)
        prior, today = miner.days.get(day - 1), miner.days[day]
        earned = prior.paid_rao + prior.pay_unlocked_rao if prior and day != registration_start else 0
        deposit = today.noah_deposit_rao + today.foreign_deposit_noah_equiv_rao
        if noah_credit_switch_day is not None and day >= noah_credit_switch_day:
            if not adjusted:
                if noah_before > state.contributed:
                    raise ValueError("NOAH lifetime exceeds recorded deposits")
                state = replace(state, contributed=state.contributed - noah_before)
                adjusted = True
            deposit = today.foreign_deposit_noah_equiv_rao
        else:
            noah_before += today.noah_deposit_rao
        state = settle(
            state,
            earned,
            deposit,
            rules=rules,
            obligation_bps=1000
            if obligation_switch_day is not None and day >= obligation_switch_day
            else 5000,
            **(
                {"maintenance_old_noah": noah_before}
                if maintenance_day is not None and day >= maintenance_day
                else {}
            ),
            **(
                {"daily_requirement": forecast_commits[day - maintenance_day] != 0}
                if forecast_commits is not None
                and day >= maintenance_day
                and day != registration_start
                else {}
            ),
            **(
                {"any_deposit_above_line": True}
                if any_deposit_from_day is not None
                and maintenance_day is not None
                and day >= maintenance_day
                and day >= any_deposit_from_day
                else {}
            ),
        )
    if eval_day == cutoff and balance is not None:
        state = replace(state, balance=balance)
    return state


def migration_balances(raw, fixture):
    """Authenticate structure here; runtime authenticates these pins to its policy.

    Replayed contribution/maturity never count the balance bridge as a deposit.
    Only the signed liability/prepaid balance is replaced at the finalized cutoff.
    """
    import re

    value = raw.get("pointsMigration")
    if "pointsMigration" not in raw:
        return -2, {}
    if (
        raw.get("schema") not in (INPUT_SCHEMA, AMENDED_INPUT_SCHEMA, ema_policy.INPUT_SCHEMA)
        or not isinstance(value, dict)
        or set(value) != {"policySha256", "cutoffDay", "balances"}
    ):
        raise ValueError("invalid points migration fields")
    cutoff = value["cutoffDay"]
    if type(cutoff) is not int or not 0 <= cutoff <= fixture.eval_day:
        raise ValueError("invalid points migration cutoff")
    if not isinstance(value["policySha256"], str) or not re.fullmatch(
        "[0-9a-f]{64}", value["policySha256"]
    ):
        raise ValueError("invalid points migration policy hash")
    if not isinstance(value["balances"], list):
        raise ValueError("invalid points migration balances")
    miners = {m.uid: m for m in fixture.miners if m.uid is not None}
    balances = {}
    for row in value["balances"]:
        if not isinstance(row, dict) or set(row) != {"uid", "coldkey", "balanceRao"}:
            raise ValueError("invalid points migration row")
        uid = row["uid"]
        if type(uid) is not int or uid in balances or uid not in miners:
            raise ValueError("invalid points migration uid")
        miner = miners[uid]
        if row["coldkey"] != miner.coldkey or miner.first_activity_day > cutoff:
            raise ValueError("points migration identity differs")
        balance = row["balanceRao"]
        if not isinstance(balance, str) or not re.fullmatch(r"0|-?[1-9][0-9]*", balance):
            raise ValueError("invalid points migration balance")
        balances[uid] = int(balance)
    return cutoff, balances
