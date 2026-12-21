"""Starter allocation honours coldkey-swap zero pay, in Legacy and points mode.

A seat named in ``coldkeySwapZeroPayUids`` comes out of the ordinary engines
with its door shut and zero pay. The starter allocator must see the same
result: the seat gets no ordinary weight and is never a starter, while other
seats (and other starters) are allocated as usual. The JS twin independently
agrees with every result.
"""

import copy

import pytest

from noah.research.tests.test_starter_epoch import checked, request
from noah.scoring.fixture_io import ZERO_PAY_FIELD
from noah.starter.second_opinion import check

ESTABLISHED, STARTER, OTHER_STARTER, SECOND_ESTABLISHED = 0, 1, 2, 3


def with_second_established_seat(raw):
    """A second ordinary seat (uid 3), so ordinary weight remains when uid 0 is zeroed."""
    miner = copy.deepcopy(raw["fixture"]["miners"][0])
    miner.update(uid=SECOND_ESTABLISHED, coldkey="established-2")
    raw["fixture"]["miners"].append(miner)
    seat = copy.deepcopy(raw["snapshot"]["seats"][0])
    seat.update(uid=SECOND_ESTABLISHED, coldkey="established-2", hotkey=f"hotkey-{SECOND_ESTABLISHED}")
    raw["snapshot"]["seats"].append(seat)
    raw["scoredHotkeys"][str(SECOND_ESTABLISHED)] = f"hotkey-{SECOND_ESTABLISHED}"
    return raw


def scenario(mode, zeroed):
    raw = with_second_established_seat(request(2))
    if mode == "points":
        raw["fixture"]["schema"] = "noah-points-fixture/1"
    if zeroed is not None:
        raw["fixture"][ZERO_PAY_FIELD] = [zeroed]
    out = checked(raw)
    check(raw, None, out)
    return raw, out


def ordinary_row(out, uid):
    (row,) = [m for m in out["ordinaryOutput"]["miners"] if m["uid"] == uid]
    return row


def starter_row(out, uid):
    (row,) = [r for r in out["starter"] if r["uid"] == uid]
    return row


@pytest.mark.parametrize("mode", ["legacy", "points"])
def test_a_zeroed_ordinary_seat_gets_no_weight_while_starters_are_proposed(mode):
    _, baseline = scenario(mode, None)
    assert baseline["proposedWeightsU16"][str(ESTABLISHED)] > 0
    assert starter_row(baseline, STARTER)["status"] == "starter"

    _, out = scenario(mode, ESTABLISHED)
    row = ordinary_row(out, ESTABLISHED)
    assert row["payWeightFp"] == "0" and row["doorOpen"] is False
    assert out["proposedWeightsU16"][str(ESTABLISHED)] == 0
    assert out["ordinaryFallbackWeightsU16"].get(str(ESTABLISHED), 0) == 0
    # The other ordinary seat keeps its weight, and starters are still
    # proposed alongside the zeroed seat.
    assert out["proposedWeightsU16"][str(SECOND_ESTABLISHED)] > 0
    assert starter_row(out, STARTER)["status"] == "starter"
    assert out["proposedWeightsU16"][str(STARTER)] > 0


@pytest.mark.parametrize("mode", ["legacy", "points"])
def test_a_zeroed_seat_is_never_a_starter(mode):
    _, out = scenario(mode, STARTER)
    assert starter_row(out, STARTER)["status"] != "starter"
    assert out["proposedWeightsU16"][str(STARTER)] == 0
    assert starter_row(out, OTHER_STARTER)["status"] == "starter"
    assert out["proposedWeightsU16"][str(OTHER_STARTER)] > 0


def test_the_js_twin_rejects_a_result_that_pays_the_zeroed_seat():
    raw, out = scenario("legacy", ESTABLISHED)
    tampered = copy.deepcopy(out)
    tampered["proposedWeightsU16"][str(ESTABLISHED)] += 1
    tampered["proposedWeightsU16"][str(SECOND_ESTABLISHED)] -= 1
    from noah.core.publish_intent import PublicationStatusUnknown

    with pytest.raises(PublicationStatusUnknown):
        check(raw, None, tampered)
