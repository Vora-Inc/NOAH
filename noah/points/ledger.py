"""Offline scoring candidate. All monetary inputs are integer NOAH-equivalent rao.

No network, wallet, persistence, publication, or live-validator code. Historical
foreign credits must already be authenticated and attributed by the reader.
"""

from dataclasses import dataclass, replace

Q = 10**6
R = 10**9


def natural(value, name):
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a nonnegative integer")
    return value


def maturity(qualified):
    natural(qualified, "qualified days")
    return 0 if qualified == 0 else Q // 10 + 9 * Q * min(qualified - 1, 29) // 290


def ordinary_maturity(qualified):
    """The ordinary onboarding maturity curve: 1% at registration, 100% at 90 qualified days."""
    return Q // 100 + 99 * Q * min(max(qualified - 1, 0), 89) ** 2 // (100 * 89**2)


def cut_qualified(maturity_before):
    """Policy /8 missed day: the qualified-day count whose maturity is at most 80% of
    ``maturity_before``, the most such days (rounded down along the curve). 0 when even
    the curve's floor is above that."""
    target = maturity_before * 8 // 10
    for qualified in range(90, -1, -1):
        if ordinary_maturity(qualified) <= target:
            return qualified
    return 0


@dataclass(frozen=True)
class State:
    earned: int = 0
    contributed: int = 0
    balance: int = 0
    streak: int = 0
    qualified: int = 0
    missed: int = 0
    points: int = 0
    last_compliant: int = 0
    contribution: int = 0
    consistency: int = 0
    baseline: int = 40 * Q
    maturity: int = 0


# Ordinary contribution curve, (slope, floor) in points per unit ratio:
# bonus = min(40Q, max(0, slope*Q*D // E - floor*Q)). Keyed by the day kind's
# obligation only to select the curve; the curve is not derived from it.
V6_BONUS_CURVE = (160, 80)  # 0 at 50%, 40 at 75%
V2_2_BONUS_CURVE = (800, 80)  # 0 at 10%, 40 at 15%
ORDINARY_BONUS_CURVES = {5000: V6_BONUS_CURVE, 1000: V2_2_BONUS_CURVE}
# Maintenance deposit (policy /8): a deposit worth at least 1 NOAH keeps the
# streak once lifetime contributions reach 10% of lifetime earnings.
MAINTENANCE_MINIMUM_RAO = R

# Above-the-line streak deposit (decided Dec 19, 2026). From the start day
# recorded in the fixture (``pointsAnyDepositStreakFromDay``) on, a seat whose
# lifetime contributions, including pre-switch SN82 NOAH, reach 10% of lifetime
# earnings keeps its streak with any deposit that day greater than zero,
# instead of 1 NOAH. Below that line the V2.3 rule is unchanged.


def _above_lifetime_line(state, earned, contributed, old_noah):
    """Lifetime contributions, including pre-switch NOAH, reach 10% of lifetime earnings."""
    return earned > 0 and 10 * (contributed + old_noah) >= earned


def daily_deposit_met(
    start, due, deposit, covered, any_deposit_above_line=False, *, above_line=False
):
    """Policy /8 daily deposit part: a real deposit made that day.

    Nothing due: at least ``MAINTENANCE_MINIMUM_RAO``. A catch-up day: the full
    obligation. Otherwise the existing V2.3 streak test (the full obligation, or
    the maintenance deposit at the 10% line). Prepaid balance never counts.

    With ``any_deposit_above_line`` (the Dec 19, 2026 rule, only on days from
    its start day), a nothing-due day needs any deposit greater than zero when
    the seat is at or above the 10% lifetime line, and 1 NOAH below it.
    ``covered`` is then already the new streak test. A catch-up day is unchanged.
    """
    if due == 0:
        if any_deposit_above_line and above_line:
            return deposit > 0
        return deposit >= MAINTENANCE_MINIMUM_RAO
    if start.balance < 0:
        return deposit >= due
    return covered


def settle(start, earned, deposit, *, rules=None, obligation_bps=5000, maintenance_old_noah=None,
           daily_requirement=None, any_deposit_above_line=False):
    """One complete UTC day. earned is yesterday's eligible earned NOAH.

    Same-day native and accepted foreign credits are summed once as deposit.
    Previously deposited credits cover obligations, but never count again as a
    new daily deposit. Entry amounts are removed by the caller before this call.

    ``obligation_bps`` is 5000 on v6 days and 1000 on V2.2 days. The ordinary
    contribution curve has its own fixed constants per day kind (see
    ``ORDINARY_BONUS_CURVES``): v6 days are 0 at 50% and 40 points at 75%; V2.2
    days are 0 at 10% and 40 points at 15%. The default keeps every earlier mode.

    ``maintenance_old_noah`` is None except on maintenance deposit days. There it
    is the SN82 NOAH deposited before the NOAH credit switch. It never changes
    scores, bonus, balance or the stored totals; it only lets a deposit of at
    least ``MAINTENANCE_MINIMUM_RAO`` extend the streak once end-of-day
    contributions plus that NOAH reach 10% of lifetime earnings. A catch-up day
    still needs the full obligation.

    ``daily_requirement`` is None except on policy /8 requirement days (each day
    from the maintenance day on, after the current registration day). There it is
    whether the forecast part is met: an on-time commit, or no usable round. The
    deposit part is ``daily_deposit_met``. A day missing either part, and every
    debt day, moves the seat back along the maturity curve to at most 80% of its
    maturity before the day (``cut_qualified``) and is scored at that maturity.

    ``any_deposit_above_line`` is False on every day before the Dec 19, 2026
    rule's start day, which keeps those days unchanged. When True, a seat at or
    above the 10% lifetime line keeps its streak with any deposit that day
    greater than zero. Below the line the V2.3 streak test is unchanged, so a
    deposit below the full obligation breaks the streak. The daily 10%
    obligation, balance, debt, catch-up day and bonus curve are unchanged, so a
    deposit smaller than the obligation keeps the streak only while prepaid
    balance covers the rest.
    """
    if rules is not None:
        from .onboarding import validate

        validate(rules)
    natural(earned, "earned")
    natural(deposit, "deposit")
    if type(obligation_bps) is not int or obligation_bps not in (1000, 5000):
        raise ValueError("obligation basis points must be 1000 or 5000")
    if maintenance_old_noah is not None:
        natural(maintenance_old_noah, "pre-switch NOAH")
    if daily_requirement is not None and (
        type(daily_requirement) is not bool or rules is None or maintenance_old_noah is None
    ):
        raise ValueError("daily requirement needs a maintenance deposit day under ordinary rules")
    if any_deposit_above_line is not False and (
        any_deposit_above_line is not True
        or rules is None
        or maintenance_old_noah is None
        or obligation_bps != 1000
    ):
        raise ValueError("above-the-line any-deposit streak needs a 10% maintenance deposit day")
    due = earned * obligation_bps // 10000
    total_earned = start.earned + earned
    total_deposits = start.contributed + deposit
    balance = start.balance + deposit - due
    common = dict(earned=total_earned, contributed=total_deposits, balance=balance)
    if balance < 0:
        missed = start.missed + 1
        cut = {}
        if daily_requirement is not None:
            # A debt day is also a missed day. Its points are unchanged.
            qualified = cut_qualified(start.maturity)
            cut = dict(qualified=qualified, maturity=ordinary_maturity(qualified))
        return replace(
            start,
            **common,
            missed=missed,
            streak=0,
            points=start.last_compliant // 2 if missed == 1 else 0,
            contribution=0,
            consistency=0,
            **cut,
        )
    # Clearing the first genuine obligation is the starter-to-ordinary bridge.
    # No new emissions may be due after starter weight has already stopped.
    first_catchup = start.qualified == 0 and start.balance < 0 and balance >= 0 and total_earned > 0
    qualified = start.qualified + int(due > 0 or first_catchup)
    covered = due > 0 and deposit >= due
    if maintenance_old_noah is not None and due > 0 and not covered:
        covered = (
            total_earned > 0
            and 10 * (total_deposits + maintenance_old_noah) >= total_earned
            and deposit >= (1 if any_deposit_above_line else MAINTENANCE_MINIMUM_RAO)
        )
    above_line = maintenance_old_noah is not None and _above_lifetime_line(
        start, total_earned, total_deposits, maintenance_old_noah
    )
    streak = (
        int(due > 0 and deposit >= due)
        if start.balance < 0
        else (start.streak + 1 if covered else 0 if due > 0 else start.streak)
    )
    bonus = (
        min(20 * Q, max(0, 80 * Q * total_deposits // total_earned - 40 * Q)) if total_earned else 0
    )
    if rules is not None:
        slope, floor = ORDINARY_BONUS_CURVES[obligation_bps]
        bonus = (
            min(40 * Q, max(0, slope * Q * total_deposits // total_earned - floor * Q))
            if total_earned
            else 0
        )
        if daily_requirement is not None and not (
            daily_requirement
            and daily_deposit_met(
                start, due, deposit, covered, any_deposit_above_line, above_line=above_line
            )
        ):
            qualified = cut_qualified(start.maturity)
        factor = ordinary_maturity(qualified)
        baseline = 20 * Q
    else:
        factor, baseline = maturity(qualified), 40 * Q
    consistency = 40 * Q * min(streak, 30) ** 2 // 900
    points = (baseline + bonus + consistency) * factor // Q
    return State(
        **common,
        streak=streak,
        qualified=qualified,
        missed=0,
        points=points,
        last_compliant=points,
        contribution=bonus,
        consistency=consistency,
        maturity=factor,
        baseline=baseline,
    )


def historical_foreign_credit(amount_rao, foreign_price_rao, noah_price_rao):
    """Reproduce the reader's recorded, same-block, two-floor conversion.

    TAO prices are scaled by 1e9 per whole token. Root TAO has price 1e9.
    This is historical reconciliation, NOT a manipulation-resistant live oracle.
    """
    for n, v in [
        ("amount", amount_rao),
        ("foreign price", foreign_price_rao),
        ("NOAH price", noah_price_rao),
    ]:
        natural(v, n)
    if foreign_price_rao == 0 or noah_price_rao == 0:
        raise ValueError("prices must be positive")
    tao_rao = amount_rao * foreign_price_rao // R
    return tao_rao * R // noah_price_rao


def migration_review(candidate_balance, existing_coverage, existing_debt):
    """Report needed protection; never apply or silently mint migration credit."""
    natural(existing_coverage, "existing coverage")
    natural(existing_debt, "existing debt")
    if type(candidate_balance) is not int:
        raise ValueError("candidate balance must be an integer")
    if existing_coverage and existing_debt:
        raise ValueError("inconsistent existing coverage and debt")
    topup = max(0, existing_coverage - candidate_balance) if existing_coverage else 0
    return dict(
        protection_needed_rao=topup,
        old_debt_rao=existing_debt,
        new_debt_rao=max(0, -candidate_balance),
        debt_change_rao=max(0, -candidate_balance) - existing_debt,
    )
