"""Unsigned payment choices. Never increase a requested payment silently."""

from datetime import date

from ..scoring.fixture_io import parse_fixture
from .engine import INPUT_SCHEMA, AMENDED_INPUT_SCHEMA, evaluate, legacy_shape
from .ledger import natural
from . import ema_policy, onboarding


def advice(
    raw,
    *,
    contribution_bps=None,
    amount_rao=None,
    include_catch_up=False,
    earnings_from=None,
    earnings_through=None,
    execution_day=None,
    switch_day=None,
    obligation_switch_day=None,
    maintenance_day=None,
):
    if raw.get("schema") not in (INPUT_SCHEMA, AMENDED_INPUT_SCHEMA, ema_policy.INPUT_SCHEMA):
        raise ValueError("points fixture required")
    retained_obligation = raw.get(onboarding.OBLIGATION_FIELD)
    if obligation_switch_day is not None:
        # A reviewed V2.2 policy supplies the 10% day for advice from a retained V2.1 calculation.
        if retained_obligation is not None and retained_obligation != obligation_switch_day:
            raise ValueError("deposit advice obligation switch day differs from retained evidence")
        retained_obligation = obligation_switch_day
    retained_maintenance = raw.get(onboarding.MAINTENANCE_FIELD)
    if maintenance_day is not None:
        # A reviewed V2.3 policy supplies the maintenance deposit day for advice
        # from a retained V2.2 calculation.
        if retained_maintenance is not None and retained_maintenance != maintenance_day:
            raise ValueError(
                "deposit advice maintenance deposit day differs from retained evidence"
            )
        retained_maintenance = maintenance_day
    if amount_rao is not None:
        natural(amount_rao, "requested amount")
    if type(include_catch_up) is not bool:
        raise ValueError("catch-up selection must be boolean")
    result = evaluate(raw)
    fx = parse_fixture(legacy_shape(raw))
    # Policy /8 registration start. A fixture carrying the maintenance day names
    # every live seat's current registration day; evaluate() validated it.
    if onboarding.MAINTENANCE_FIELD in raw:
        registered = onboarding.validate_registration_days(
            raw[onboarding.REGISTRATION_FIELD],
            [m.uid for m in fx.miners if m.uid is not None],
            fx.eval_day,
        )
        scored_maintenance = raw[onboarding.MAINTENANCE_FIELD]
    else:
        if retained_maintenance is not None and fx.eval_day >= onboarding.validate_switch_day(
            retained_maintenance
        ):
            raise ValueError("deposit advice on a maintenance day needs current registration days")
        registered, scored_maintenance = {}, None
    anchor_day = fx.day_epoch_ts // 86400

    def day_number(value, default):
        return (
            default
            if value is None
            else (date.fromisoformat(value) - date(1970, 1, 1)).days - anchor_day
        )

    retained_switch = raw.get(onboarding.SWITCH_FIELD)
    if switch_day is None:
        switch_day = retained_switch
    elif retained_switch is not None and retained_switch != switch_day:
        raise ValueError("deposit advice switch day differs from retained evidence")
    execution = day_number(execution_day, fx.eval_day + 1)
    if execution <= fx.eval_day:
        raise ValueError("execution precedes verified completed earnings")
    foreign_only = switch_day is not None and execution >= onboarding.validate_switch_day(switch_day)
    obligation_bps = (
        onboarding.V2_2_OBLIGATION_BPS
        if retained_obligation is not None
        and execution >= onboarding.validate_switch_day(retained_obligation)
        else 5000
    )
    maintenance = (
        retained_maintenance is not None
        and execution >= onboarding.validate_switch_day(retained_maintenance)
    )
    if contribution_bps is None:
        contribution_bps = obligation_bps
    natural(contribution_bps, "contribution basis points")
    first = day_number(earnings_from, fx.eval_day)
    last = day_number(earnings_through, fx.eval_day)
    if first < 0 or first > last or last > fx.eval_day:
        raise ValueError("requested earnings range is outside verified completed days")
    by_uid = {r.uid: r for r in fx.miners}
    rows = []
    for row in result["miners"]:
        s = row["state"]
        miner = by_uid[row["uid"]]
        restart = onboarding.registration_start(scored_maintenance, registered.get(row["uid"]))
        start = miner.first_activity_day if restart is None else max(miner.first_activity_day, restart)
        today = miner.days[fx.eval_day]
        # Pay before the current registration creates no obligation for it.
        earned = today.paid_rao + today.pay_unlocked_rao if fx.eval_day >= start else 0
        selected_earned = sum(
            miner.days[d].paid_rao + miner.days[d].pay_unlocked_rao
            for d in range(max(first, start), last + 1)
        )
        required = earned * obligation_bps // 10000
        debt_payment = max(0, required - int(s["balance"]))
        requested = (
            selected_earned * contribution_bps // 10000 if amount_rao is None else amount_rao
        )
        selected = max(requested, debt_payment) if include_catch_up else requested
        native = 0 if foreign_only else selected
        if maintenance:
            # Pre-switch SN82 NOAH counts toward the 10% line, never toward points.
            old_noah = sum(
                day.noah_deposit_rao
                for d, day in miner.days.items()
                if (switch_day is None or d < switch_day) and d >= start
            )
            earned_total = int(s["earned"])
            minimum = onboarding.V2_3_MAINTENANCE_MINIMUM_RAO
            # Policy /8 daily requirement for the execution day: the smallest real
            # deposit that meets the deposit part and leaves no debt. A debt day is
            # also a missed day. Prepaid balance never meets the deposit part.
            if required == 0:
                daily_minimum = minimum
            elif int(s["balance"]) < 0:
                daily_minimum = required
            else:
                to_line = -(-(earned_total + earned) // 10) - int(s["contributed"]) - old_noah
                daily_minimum = min(required, max(minimum, to_line))
            choices_maintenance = dict(
                maintenance_minimum_noah_equiv_rao=minimum,
                maintenance_ratio_met_at_close=earned_total > 0
                and 10 * (int(s["contributed"]) + old_noah) >= earned_total,
                daily_minimum_deposit_noah_equiv_rao=max(daily_minimum, debt_payment),
                daily_forecast_commit_required=True,
            )
        else:
            choices_maintenance = {}
        choices = (
            dict(requested_contribution_noah_equiv_rao=requested,
                 selected_contribution_noah_equiv_rao=selected,
                 recommended_foreign_or_tao_noah_equiv_rao=selected,
                 recommended_asset="foreign-subnet-alpha-or-root-tao",
                 noah_credit="zero")
            if foreign_only else {}
        )
        rows.append(
            dict(
                uid=row["uid"],
                coldkey=row["coldkey"],
                closed_day_earnings_rao=earned,
                selected_earnings_rao=selected_earned,
                earnings_from_day=first,
                earnings_through_day=last,
                balance_before_new_obligation_rao=int(s["balance"]),
                minimum_to_avoid_debt_rao=debt_payment,
                new_deposit_for_consistency_rao=required,
                requested_noah_deposit_rao=0 if foreign_only else requested,
                selected_noah_deposit_rao=native,
                recommended_noah_deposit_rao=native,
                catch_up_selected=include_catch_up,
                expected_balance_rao=int(s["balance"]) + native - required,
                meets_new_daily_target=native >= required,
                reason=("SN82 NOAH earns zero credit; use qualifying foreign alpha or root TAO" if foreign_only
                        else "explicit-catch-up" if include_catch_up else "operator-requested"),
                **choices,
                **choices_maintenance,
            )
        )
    return rows
