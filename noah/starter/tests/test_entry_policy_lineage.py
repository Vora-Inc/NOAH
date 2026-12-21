# ruff: noqa: F811
"""A coldkey swap after the frozen entry cutoff keeps the frozen entry credit.

The snapshot names the pair that held the seat at the cutoff block. After the
swap the seat's owner is a new coldkey: the pair is matched through the
coldkey-swap lineage, receipts are validated under the original identity, and
the credit is re-keyed to the current coldkey. With lineage active, a pair no
lineage explains is returned for a zero-pay seat; with lineage inactive it still
refuses.
"""

from unittest.mock import patch

import pytest

from noah.chain import coldkey_lineage as cl
from noah.chain.ss58 import address_of
from noah.research.tests.test_entry_migration import SEAT0_COLD, SEAT0_HOT, R, snapshot
from noah.research.tests.test_entry_migration import store  # noqa: F401
from noah.starter.entry import EntryPolicy, EntryPolicyRefused
from noah.starter.tests.test_entry_policy import adapter

NEW = address_of(bytes([7]) * 32)
STRANGER = address_of(bytes([8]) * 32)
SWAP_BLOCK = 103  # after the cutoff block (101) and the day-2 receipt (102)


def registration(chain, store, seats, block):
    return {cold: {hot: 0 for hot in hots} for cold, hots in seats.items()}


def lineage(old=SEAT0_COLD, at=SWAP_BLOCK):
    return cl.Lineage(
        from_day=0, read_block=200, unconfirmed=(), pre_activation=(),
        chains={NEW: (cl.Member(old, 0, at), cl.Member(NEW, at, cl._FOREVER))},
    )


def test_a_swapped_pre_cutoff_seat_refuses_without_its_lineage(store):
    with patch("noah.core.chain_adapter._registration_days_for", side_effect=registration):
        with pytest.raises(EntryPolicyRefused, match="pre-cutoff identity missing"):
            EntryPolicy(snapshot(store)).inputs(adapter(), store, {NEW: {SEAT0_HOT: 0}}, 2, 102)


def test_a_swapped_pre_cutoff_seat_keeps_its_frozen_credit_under_the_new_coldkey(store):
    folded = lineage()
    view_store = cl.LineageStore(store, folded)
    with patch("noah.core.chain_adapter._registration_days_for", side_effect=registration):
        view, registered, credited, days = EntryPolicy(snapshot(store)).inputs(
            adapter(), store, {NEW: {SEAT0_HOT: 0}}, 2, 102,
            lineage=folded, read_store=view_store,
        )
        with patch("noah.core.chain_adapter._registration_days_for", side_effect=registration):
            _, _, unswapped_credit, unswapped_days = EntryPolicy(snapshot(store)).inputs(
                adapter(), store, {SEAT0_COLD: {SEAT0_HOT: 0}}, 2, 102
            )
    assert credited == {NEW: {SEAT0_HOT: 10 * R}}
    assert days == {NEW: {SEAT0_HOT: 1}}
    assert unswapped_credit == {SEAT0_COLD: {SEAT0_HOT: 10 * R}}
    assert unswapped_days == {SEAT0_COLD: {SEAT0_HOT: 1}}
    # Ordinary contributions after the entry are exactly the unswapped ones.
    for day, expected in ((0, 0), (1, 3 * R), (2, 20 * R)):
        assert view.noah_deposits_for_hotkey(NEW, SEAT0_HOT, day) == expected
        assert view.noah_deposits(NEW, day) == expected
    assert view.wallets_seen() == [NEW]


def test_an_unrelated_pair_is_returned_for_zero_pay_with_a_lineage_present(store):
    folded = lineage()
    with patch("noah.core.chain_adapter._registration_days_for", side_effect=registration):
        view, _, credited, _ = EntryPolicy(snapshot(store)).inputs(
            adapter(), store, {STRANGER: {SEAT0_HOT: 0}}, 2, 102,
            lineage=folded, read_store=cl.LineageStore(store, folded),
        )
    assert view.unexplained_pairs == ((STRANGER, SEAT0_HOT),)
    assert credited == {}


def test_a_swap_before_the_cutoff_is_returned_for_zero_pay_not_matched_through_an_older_member(store):
    # The new coldkey already owned the seat at the cutoff block, so the frozen
    # record would name it; the snapshot here names the old one. The pair is
    # unexplained: returned for a zero-pay seat, and the day is not refused.
    folded = lineage(at=50)
    with patch("noah.core.chain_adapter._registration_days_for", side_effect=registration):
        view, _, _, _ = EntryPolicy(snapshot(store)).inputs(
            adapter(), store, {NEW: {SEAT0_HOT: 0}}, 2, 102,
            lineage=folded, read_store=cl.LineageStore(store, folded),
        )
    assert view.unexplained_pairs == ((NEW, SEAT0_HOT),)


def test_an_active_lineage_with_no_chain_still_returns_the_pair_instead_of_refusing(store):
    empty = cl.Lineage(from_day=0, read_block=200, unconfirmed=(), pre_activation=(), chains={})
    with patch("noah.core.chain_adapter._registration_days_for", side_effect=registration):
        view, _, _, _ = EntryPolicy(snapshot(store)).inputs(
            adapter(), store, {NEW: {SEAT0_HOT: 0}}, 2, 102, lineage=empty, read_store=store,
        )
    assert view.unexplained_pairs == ((NEW, SEAT0_HOT),)


def test_only_the_unexplained_pre_cutoff_seat_is_returned_beside_an_explained_one(store):
    # SEAT0 is explained through its lineage; a second pre-cutoff seat owned
    # by STRANGER is not. Only STRANGER's pair is returned; nothing refuses.
    other_hot = address_of(bytes([9]) * 32)
    folded = lineage()
    with patch("noah.core.chain_adapter._registration_days_for", side_effect=registration):
        view, _, credited, _ = EntryPolicy(snapshot(store)).inputs(
            adapter(), store, {NEW: {SEAT0_HOT: 0}, STRANGER: {other_hot: 1}}, 2, 102,
            lineage=folded, read_store=cl.LineageStore(store, folded),
        )
    assert view.unexplained_pairs == ((STRANGER, other_hot),)
    assert credited == {NEW: {SEAT0_HOT: 10 * R}}
