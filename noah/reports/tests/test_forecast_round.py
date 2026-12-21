"""Forecast round document, deterministic id, and the 7,200-block reveal window."""

from datetime import datetime, timezone

import pytest

from noah.reports.forecast_round import (
    FORECAST_LANE_ENABLED,
    HORIZON_BLOCKS,
    REVEAL_WINDOW_BLOCKS,
    inclusion_status,
    make_round,
    round_id,
    validate_round,
    window_state,
)

GENESIS = "ab" * 32
BLOCK_HASH = "cd" * 32
WHEN = int(datetime(2026, 12, 2, 15, 4, tzinfo=timezone.utc).timestamp() * 1000)


def document(**overrides):
    value = make_round(
        genesis_hash=GENESIS,
        mining_netuid=82,
        round_date="2026-12-02",
        block_number=9_000_000,
        block_hash=BLOCK_HASH,
        block_timestamp_ms=WHEN,
        eligible_netuids=[1, 4, 9],
    )
    value.update(overrides)
    return value


def test_shipping_default_is_off_and_the_window_is_24h_of_blocks():
    assert FORECAST_LANE_ENABLED is False
    assert HORIZON_BLOCKS == 50_400
    assert REVEAL_WINDOW_BLOCKS == 7_200


def test_derived_target_and_reveal_bounds():
    value = document()
    assert value["target_block"] == 9_000_000 + 50_400
    assert value["reveal_open_block"] == value["target_block"]
    assert value["reveal_close_block"] == value["target_block"] + 7_200
    assert value["truth_version"] == "noah-emission-share-v1"
    assert value["baseline_version"] == "spot-only-no-burn-integer-v2"
    assert value["eligibility_policy_version"] == "noah-forecast-eligible-v1"
    validate_round(value)


def test_round_id_is_stable_under_key_order_and_changes_with_the_list():
    first = document()
    second = {key: first[key] for key in reversed(list(first))}
    assert round_id(first) == round_id(second)
    changed = document()
    changed["eligible_netuids"] = [1, 4, 10]
    assert round_id(changed) != round_id(first)
    assert len(round_id(first)) == 32


def test_window_opens_at_the_target_and_closes_7200_blocks_later():
    value = document()
    target = value["target_block"]
    assert window_state(target - 1, value) == "not_open"
    assert window_state(target, value) == "open"
    assert window_state(target + 7_199, value) == "open"
    assert window_state(target + 7_200, value) == "closed"
    assert inclusion_status(target - 1, value) == "early"
    assert inclusion_status(target, value) == "on_time"
    assert inclusion_status(target + 7_199, value) == "on_time"
    assert inclusion_status(target + 7_200, value) == "late"
    # A later head does not relabel an inclusion that landed inside the window.
    assert window_state(target + 8_000, value) == "closed"
    assert inclusion_status(target + 10, value) == "on_time"


@pytest.mark.parametrize(
    "overrides",
    [
        {"eligible_netuids": [9, 1]},
        {"eligible_netuids": [1, 1, 4]},
        {"eligible_netuids": [1, 82]},
        {"eligible_netuids": list(range(1, 162))},
        {"target_block": 9_000_000 + 50_401},
        {"reveal_close_block": 9_000_000 + 50_400 + 7_199},
        {"round_date": "2026-12-03"},
        {"schema": "noah.backing.round.v1"},
        {"extra": 1},
    ],
)
def test_invalid_round_documents_fail_closed(overrides):
    value = document(**overrides)
    with pytest.raises(ValueError):
        validate_round(value)
    with pytest.raises(ValueError):
        round_id(value)


def test_legacy_signed_round_identity_golden_is_unchanged():
    from noah.reports.forecast_round import LEGACY_BASELINE_VERSION
    value = document(baseline_version=LEGACY_BASELINE_VERSION)
    validate_round(value)
    assert round_id(value).hex() == "5074bb0c7f2d6fcd86b94c8db305252608aef496820656daefe86479d3b118a5"
