"""Above-the-line streak deposit (decided Dec 19, 2026): from the start day, a
seat at or above the 10% lifetime line keeps its streak with any deposit that
day greater than zero. Below the line, V2.3 is unchanged."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from noah.points import ledger
from noah.points.engine import replay_state
from noah.points.ledger import MAINTENANCE_MINIMUM_RAO, R, ordinary_maturity, settle
from noah.points.onboarding import RULES, initial_state

TINY = 1  # smallest deposit greater than zero
BIG = 1000 * R  # earnings; 100 NOAH is due the next day at 10%


def day(start, earned, deposit, *, on=True, **kw):
    return settle(start, earned, deposit, rules=RULES, obligation_bps=1000,
                  maintenance_old_noah=0, any_deposit_above_line=on, **kw)


def above_line(prepaid=10_000 * R):
    return replace(initial_state(), earned=10_000 * R, contributed=5_000 * R,
                   balance=prepaid, streak=5, qualified=60, maturity=ordinary_maturity(60))


def below_line(prepaid=10_000 * R):
    return replace(initial_state(), earned=10_000 * R, contributed=100 * R,
                   balance=prepaid, streak=5, qualified=60, maturity=ordinary_maturity(60))


def test_recorded_start_is_the_first_day_this_code_scores(tmp_path):
    import json

    from noah.points.any_deposit import FIELD, recorded_start

    assert recorded_start(tmp_path, 10) == 10  # nothing recorded yet: this day
    (tmp_path / "day-9.fixture.json").write_text(json.dumps({"evalDay": 9}))  # old code
    assert recorded_start(tmp_path, 10) == 10
    (tmp_path / "day-10.fixture.json").write_text(json.dumps({FIELD: 10}))
    (tmp_path / "day-11.fixture.json").write_text(json.dumps({FIELD: 10}))
    assert recorded_start(tmp_path, 12) == 10  # later days keep the first start
    assert recorded_start(None, 12) == 12


def test_above_line_any_deposit_greater_than_zero_keeps_the_streak():
    start = above_line()
    assert day(start, BIG, TINY).streak == 6
    assert day(start, BIG, 0).streak == 0
    # V2.3 needed 1 NOAH here.
    assert day(start, BIG, TINY, on=False).streak == 0
    assert day(start, BIG, MAINTENANCE_MINIMUM_RAO, on=False).streak == 6


def test_below_line_still_needs_the_full_obligation():
    start = below_line()
    assert day(start, BIG, TINY).streak == 0
    assert day(start, BIG, BIG // 10 - 1).streak == 0
    assert day(start, BIG, BIG // 10).streak == 6


def test_small_deposit_above_line_keeps_streak_only_while_prepaid_covers_obligation():
    end = day(above_line(prepaid=0), BIG, TINY)
    assert end.balance < 0 and end.streak == 0 and end.missed == 1


def test_balance_bonus_and_totals_match_v2_3_only_streak_terms_differ():
    start = above_line()
    new, old = day(start, BIG, TINY), day(start, BIG, TINY, on=False)
    for field in ("earned", "contributed", "balance", "contribution", "baseline"):
        assert getattr(new, field) == getattr(old, field)
    assert (new.streak, old.streak) == (6, 0)


def test_daily_requirement_deposit_part_accepts_any_deposit_above_line():
    start = above_line()
    assert day(start, BIG, TINY, daily_requirement=True).qualified == start.qualified + 1
    assert day(start, BIG, 0, daily_requirement=True).qualified < start.qualified
    below = below_line()
    assert day(below, BIG, TINY, daily_requirement=True).qualified < below.qualified


def test_nothing_due_day_above_line_needs_any_deposit_below_line_needs_one_noah():
    start = above_line()
    assert day(start, 0, TINY, daily_requirement=True).qualified == start.qualified
    assert day(start, 0, 0, daily_requirement=True).qualified < start.qualified
    below = below_line()
    assert day(below, 0, TINY, daily_requirement=True).qualified < below.qualified
    assert day(below, 0, MAINTENANCE_MINIMUM_RAO, daily_requirement=True).qualified == below.qualified


def test_catch_up_day_still_needs_the_full_obligation():
    start = above_line(prepaid=-50 * R)
    assert day(start, BIG, TINY).streak == 0
    cleared = day(start, BIG, 150 * R)
    assert cleared.balance == 0 and cleared.streak == 1


@pytest.mark.parametrize("kw", [
    dict(any_deposit_above_line=1, maintenance_old_noah=0, rules=RULES, obligation_bps=1000),
    dict(any_deposit_above_line=True, rules=RULES, obligation_bps=1000),
    dict(any_deposit_above_line=True, maintenance_old_noah=0, obligation_bps=1000),
    dict(any_deposit_above_line=True, maintenance_old_noah=0, rules=RULES, obligation_bps=5000),
])
def test_refuses_outside_a_ten_percent_maintenance_day(kw):
    with pytest.raises(ValueError):
        settle(above_line(), BIG, TINY, **kw)


def _miner(rows):
    days = {
        d: SimpleNamespace(paid_rao=paid, pay_unlocked_rao=0, noah_deposit_rao=0,
                           foreign_deposit_noah_equiv_rao=dep)
        for d, (paid, dep) in enumerate(rows)
    }
    return SimpleNamespace(first_activity_day=0, days=days)


def test_replay_applies_the_rule_only_from_the_start_day():
    # Credit switch day 1, 10% obligation from day 2, maintenance deposit day 3.
    # Day 1 earns 1000 NOAH and prepays 1000; day 2 pays its 100 in full; days
    # 3-5 each owe 100 but deposit only 1 rao, which prepaid balance covers.
    miner = _miner([(0, 0), (BIG, BIG), (BIG, 100 * R), (BIG, TINY), (BIG, TINY), (BIG, TINY)])
    common = dict(rules=RULES, noah_credit_switch_day=1, obligation_switch_day=2,
                  maintenance_day=3)
    unchanged = replay_state(miner, 5, **common)
    assert unchanged.streak == 0
    on = replay_state(miner, 5, any_deposit_from_day=3, **common)
    assert on.streak == unchanged.streak + 4
    assert on.balance == unchanged.balance >= 0
    later = replay_state(miner, 5, any_deposit_from_day=4, **common)
    assert later.streak == 2  # day 3 broke it under V2.3
    with pytest.raises(ValueError):
        replay_state(miner, 5, any_deposit_from_day=-1, **common)
