"""Tally for the NOAH (SN82) holder vote (slice 4).

Counts a vote from slice 1 per-wallet weights and slice 3 current votes.

- A vote counts at the wallet's slice 1 total weight. Excluded wallets and
  wallets with no weight count as zero and are shown as such.
- If the proposal sets ``min_base_weight``, votes from wallets whose slice 1
  base is below it are listed but count toward neither result nor turnout.
- Choice: weight per option; abstain is separate and helps no option. The
  option with the most weight wins if turnout is met; an exact tie is a tie.
- Number: the weight-weighted median of the numbers entered (abstain left
  out). If the halfway point falls exactly between two values, the result
  is the mean of those two.
- Turnout = weight that voted (options, "no" options and abstain) divided
  by the eligible-weight total. The bar is 20%, and exactly 20% meets it.
  Turnout and the bar are decided on the exact formula values recovered
  from the slice 1 weights (see FORMULA_GRID), so rounding a single wallet's
  weight cannot move a share of exactly 20% below the bar. When they cannot
  be recovered, the exact sum of the published weights
  (``eligible_weight_exact``) is the denominator. Slice 1's own 28-digit
  total is checked against that sum and shown.
- If turnout is missed, everything is still published, the result is
  marked missed, and the proposal's own extend-or-close rule is reported.
  No extension is ever applied.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, Decimal, Inexact, localcontext
from types import MappingProxyType
from typing import Iterable, Mapping, Sequence

from .proposal import CHOICE, NUMBER, Proposal
from .snapshot import ZERO
from .votes import KIND_ABSTAIN, KIND_NUMBER, KIND_OPTION, Vote
from .weights import WeightResult

# PROPOSED: turnout bar is 20%.
TURNOUT_BAR = Decimal("0.20")
# Tally sums run at high precision so that sums of 28-digit slice 1 weights
# are exact and the median's halfway test (cumulative * 2 == total) is exact.
TALLY_PRECISION = 80
TURNOUT_PLACES = Decimal("0.000000000000000001")  # turnout shown to 18 places, cut down
SLICE1_PRECISION = 28  # noah_vote.weights works at 28 significant digits

# The turnout bar is decided on the exact formula values.
# Balances are whole rao (9 decimals); the base divides a sum by 30 days (PROPOSED);
# H(N) = (3650 + N) / 3650; a lock adds 0.15 or 0.30 of locked alpha. So every
# exact slice 1 weight times FORMULA_GRID is a whole number. A published weight
# is that value rounded at its 28th significant digit; slice 1's own steps add at
# most SLICE1_MAX_ULPS units in that digit (real SN82 weights: about 2). So the
# exact value is the integer nearest weight x FORMULA_GRID, provided the weight
# is within that error bound of it and the bound is well under half a grid step
# (true for any weight below about 2 x 10^8). Otherwise (weights not made by
# slice 1, or too large to recover without ambiguity) the bar is checked on the
# weights as given.
FORMULA_GRID = Decimal(30 * 3650) * Decimal(10) ** 10
SLICE1_MAX_ULPS = 1000
MAX_GRID_ERROR = Decimal("0.25")  # recovery is used only if the bound stays below this

# Status of each current vote.
COUNTED = "counted"
EXCLUDED = "excluded"
NO_WEIGHT = "no_weight"
BELOW_MIN_BASE = "below_min_base"

# Outcomes.
WINNER = "winner"
TIE = "tie"
NO_OPTION_WEIGHT = "no_option_weight"  # turnout met, but all of it abstained
MEDIAN = "median"
NO_NUMBER_VOTES = "no_number_votes"  # turnout met, but all of it abstained
TURNOUT_MISSED = "turnout_missed"


class TallyInputError(ValueError):
    """The tally inputs are inconsistent with each other."""


@dataclass(frozen=True)
class WeightRow:
    """The slice 1 figures the tally needs for one wallet."""

    coldkey: str
    base: Decimal
    total_weight: Decimal
    excluded: bool
    exclusion_reason: str | None


@dataclass(frozen=True)
class VoteLine:
    coldkey: str
    kind: str
    option: str | None
    number: Decimal | None
    block_number: int
    event_index: int
    wallet_base: Decimal
    wallet_total_weight: Decimal  # slice 1 total (0 if excluded or unknown)
    counted_weight: Decimal  # what this vote adds to the result and turnout
    status: str


@dataclass(frozen=True)
class TallyResult:
    proposal_id: str
    type: str
    eligible_weight_total: Decimal  # slice 1's figure, as given
    eligible_weight_exact: Decimal  # exact sum of the published eligible weights
    # (the turnout denominator unless exact formula values are recovered)
    voted_weight: Decimal  # counted weight, abstain included
    turnout: Decimal | None  # voted / eligible (exact formula values when recovered),
    # cut to 18 places; None if eligible is 0
    turnout_met: bool
    outcome: str
    missed_turnout_rule: str  # the proposal's rule, reported as is
    min_base_weight: Decimal | None
    abstain_weight: Decimal
    option_weights: Mapping[str, Decimal]  # choice only; every option, in proposal order
    leaders: tuple[str, ...]  # choice only; option(s) with the most weight, if > 0
    winner: str | None  # choice only; set only when turnout is met and one leader
    number_weight: Decimal  # number only; counted weight of number votes
    median: Decimal | None  # number only
    votes: tuple[VoteLine, ...]  # every current vote, sorted by coldkey


def weight_rows(result: WeightResult) -> dict[str, WeightRow]:
    """The tally's view of a slice 1 WeightResult."""
    return {
        ck: WeightRow(ck, w.base, w.total_weight, w.excluded, w.exclusion_reason)
        for ck, w in result.wallets.items()
    }


def weighted_median(pairs: Iterable[tuple[Decimal, Decimal]]) -> Decimal | None:
    """Weight-weighted median of (value, weight) pairs with weight > 0.

    The median is the smallest value at which the cumulative weight passes
    half the total. If the cumulative weight lands exactly on half, the
    halfway point falls between that value and the next one, and the result
    is their mean."""
    grouped: dict[Decimal, Decimal] = {}
    with localcontext() as ctx:
        ctx.prec = TALLY_PRECISION
        for value, weight in pairs:
            if weight < 0:
                raise ValueError("negative weight")
            if weight > 0:
                grouped[value] = grouped.get(value, ZERO) + weight
        if not grouped:
            return None
        items = sorted(grouped.items())
        total = sum((w for _, w in items), ZERO)
        cum = ZERO
        for i, (value, weight) in enumerate(items):
            cum += weight
            if cum * 2 > total:
                return value
            if cum * 2 == total:
                return (value + items[i + 1][0]) / 2
    raise AssertionError("unreachable: cumulative weight never reached half")


def check_inputs(proposal: Proposal, weights: Mapping[str, WeightRow],
                 eligible_weight_total: Decimal) -> Decimal:
    """Refuse to tally when slice 1 output and the proposal disagree.

    Returns the exact sum of the eligible wallets' weights."""
    excluded = proposal.excluded_coldkeys
    for ck, row in weights.items():
        if row.coldkey != ck:
            raise TallyInputError(f"weight row for {ck} names {row.coldkey}")
        if row.excluded and ck not in excluded:
            raise TallyInputError(
                f"{ck} is excluded in the slice 1 weights but not in the proposal")
        if ck in excluded and not row.excluded:
            raise TallyInputError(
                f"{ck} is excluded by the proposal but has weight in the slice 1 output;"
                " compute weights with the proposal's exclusion list")
        if row.excluded and row.total_weight != 0:
            raise TallyInputError(f"excluded wallet {ck} has non-zero weight")
        if row.total_weight < 0 or row.base < 0:
            raise TallyInputError(f"{ck} has a negative weight or base")
    eligible_rows = [weights[ck].total_weight for ck in sorted(weights)
                     if not weights[ck].excluded]
    with localcontext() as ctx:
        ctx.prec = TALLY_PRECISION
        ctx.traps[Inexact] = True  # every tally sum is over a subset of these: all exact
        try:
            exact = sum(eligible_rows, ZERO)
        except Inexact:
            raise TallyInputError(
                f"eligible wallet weights span more than {TALLY_PRECISION} digits and cannot"
                " be summed exactly") from None
    with localcontext() as ctx:
        # Slice 1 sums its eligible total at 28 significant digits, wallet by
        # wallet in coldkey order, so its last digit can differ from the exact
        # sum. Either form is accepted; anything else is refused.
        ctx.prec = SLICE1_PRECISION
        slice1_style = sum(eligible_rows, ZERO)
    if eligible_weight_total not in (exact, slice1_style):
        raise TallyInputError(
            f"eligible-weight total {eligible_weight_total} does not equal the sum of"
            f" eligible wallet weights {exact}")
    return exact


def _grid_units(weights: Iterable[Decimal]) -> list[int] | None:
    """Exact formula values of slice 1 weights, in FORMULA_GRID units; None if
    any weight is not on the grid."""
    out = []
    with localcontext() as ctx:
        ctx.prec = TALLY_PRECISION
        for w in weights:
            if w == 0:
                out.append(0)
                continue
            ulp = Decimal(10) ** (w.adjusted() - (SLICE1_PRECISION - 1))
            bound = SLICE1_MAX_ULPS * ulp * FORMULA_GRID
            if bound >= MAX_GRID_ERROR:
                return None  # too large to recover the exact value unambiguously
            x = w * FORMULA_GRID
            n = x.to_integral_value(rounding=ROUND_HALF_EVEN)
            if abs(x - n) > bound:
                return None  # not a slice 1 weight
            out.append(int(n))
    return out


def turnout_figures(eligible_weights: Iterable[Decimal], voted_weights: Iterable[Decimal],
                    eligible: Decimal, voted: Decimal) -> tuple[Decimal | None, bool]:
    """(turnout cut to 18 places, met). Both come from the exact formula values
    when the weights are slice 1's, so rounding of single weights can neither
    move a share of exactly 20% below the bar nor show it as 0.1999...;
    otherwise from the weights as given."""
    if eligible <= 0:
        return None, False
    e_units = _grid_units(eligible_weights)
    v_units = _grid_units(voted_weights)
    with localcontext() as ctx:
        ctx.prec = TALLY_PRECISION
        if e_units is not None and v_units is not None and sum(e_units) > 0:
            v, e = sum(v_units), sum(e_units)
            share = (Decimal(v) / Decimal(e)).quantize(TURNOUT_PLACES, rounding=ROUND_DOWN)
            return share, 5 * v >= e  # TURNOUT_BAR = 1/5, in integers
        share = (voted / eligible).quantize(TURNOUT_PLACES, rounding=ROUND_DOWN)
        return share, voted >= eligible * TURNOUT_BAR


def turnout_met(eligible_weights: Iterable[Decimal], voted_weights: Iterable[Decimal],
                eligible: Decimal, voted: Decimal) -> bool:
    """voted >= 20% of eligible (see turnout_figures)."""
    return turnout_figures(eligible_weights, voted_weights, eligible, voted)[1]


def tally(proposal: Proposal, weights: Mapping[str, WeightRow],
          eligible_weight_total: Decimal, current_votes: Mapping[str, Vote]) -> TallyResult:
    eligible = check_inputs(proposal, weights, eligible_weight_total)
    excluded = proposal.excluded_coldkeys
    min_base = proposal.min_base_weight

    lines: list[VoteLine] = []
    with localcontext() as ctx:
        ctx.prec = TALLY_PRECISION
        for ck in sorted(current_votes):
            vote = current_votes[ck]
            if vote.coldkey != ck:
                raise TallyInputError(f"current vote for {ck} is signed by {vote.coldkey}")
            if vote.kind == KIND_OPTION and (proposal.type != CHOICE
                                            or vote.option not in proposal.option_ids):
                raise TallyInputError(f"{ck}: vote does not fit the proposal")
            if vote.kind == KIND_NUMBER and proposal.type != NUMBER:
                raise TallyInputError(f"{ck}: number vote on a choice proposal")
            row = weights.get(ck)
            base = row.base if row else ZERO
            total = row.total_weight if row else ZERO
            if ck in excluded or (row is not None and row.excluded):
                status, base, total = EXCLUDED, ZERO, ZERO
            elif total <= 0:
                status = NO_WEIGHT
            elif min_base is not None and base < min_base:
                status = BELOW_MIN_BASE
            else:
                status = COUNTED
            lines.append(VoteLine(
                coldkey=ck, kind=vote.kind, option=vote.option, number=vote.number,
                block_number=vote.block_number, event_index=vote.event_index,
                wallet_base=base, wallet_total_weight=total,
                counted_weight=total if status == COUNTED else ZERO, status=status,
            ))

        counted = [l for l in lines if l.status == COUNTED]
        voted = sum((l.counted_weight for l in counted), ZERO)
        abstain = sum((l.counted_weight for l in counted if l.kind == KIND_ABSTAIN), ZERO)
        turnout, met = turnout_figures(
            [weights[ck].total_weight for ck in weights if not weights[ck].excluded],
            [l.counted_weight for l in counted], eligible, voted)

        option_weights: dict[str, Decimal] = {}
        leaders: tuple[str, ...] = ()
        winner = None
        number_weight = ZERO
        median = None
        if proposal.type == CHOICE:
            option_weights = {o: ZERO for o in proposal.option_ids}
            for l in counted:
                if l.kind == KIND_OPTION:
                    option_weights[l.option] += l.counted_weight
            top = max(option_weights.values())
            if top > 0:
                leaders = tuple(o for o, w in option_weights.items() if w == top)
            if not met:
                outcome = TURNOUT_MISSED
            elif not leaders:
                outcome = NO_OPTION_WEIGHT
            elif len(leaders) > 1:
                outcome = TIE
            else:
                outcome, winner = WINNER, leaders[0]
        else:
            number_votes = [(l.number, l.counted_weight) for l in counted if l.kind == KIND_NUMBER]
            number_weight = sum((w for _, w in number_votes), ZERO)
            median = weighted_median(number_votes)
            if not met:
                outcome = TURNOUT_MISSED
            elif median is None:
                outcome = NO_NUMBER_VOTES
            else:
                outcome = MEDIAN

    return TallyResult(
        proposal_id=proposal.proposal_id,
        type=proposal.type,
        eligible_weight_total=eligible_weight_total,
        eligible_weight_exact=eligible,
        voted_weight=voted,
        turnout=turnout,
        turnout_met=met,
        outcome=outcome,
        missed_turnout_rule=proposal.missed_turnout_rule,
        min_base_weight=min_base,
        abstain_weight=abstain,
        option_weights=MappingProxyType(option_weights),
        leaders=leaders,
        winner=winner,
        number_weight=number_weight,
        median=median,
        votes=tuple(lines),
    )
