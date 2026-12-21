"""Coldkey-swap lineage carried in points fixtures (pointsColdkeyLineage).

Covers the Python checker (noah.points.swap_lineage), Python/TypeScript twin
agreement through the engines, and the runtime migration-baseline lookup.
"""

import copy
import json
import unittest

from noah.chain.ss58 import address_of
from noah.points import swap_lineage
from noah.points.engine import evaluate, legacy_shape
from noah.points.run import agreed, typescript_text
from noah.points.runtime import RuntimePolicy
from noah.points.tests.test_engine import R, fixture

A, B, C, D, E = (address_of(bytes([n]) * 32) for n in (1, 2, 3, 4, 5))
SWAP = 1000


def lineage(current, *older, swaps=(SWAP,)):
    """A well-formed lineage: older members oldest first, then current."""
    chain = [*older, current]
    bounds = [0, *swaps, None]
    assert len(bounds) == len(chain) + 1
    return {
        "coldkey": current,
        "members": [
            {"coldkey": key, "fromBlock": bounds[i], "untilBlock": bounds[i + 1]}
            for i, key in enumerate(chain)
        ],
    }


def base_raw(field):
    return {"miners": [{"coldkey": B, "uid": 0}], swap_lineage.FIELD: field}


class Validate(unittest.TestCase):
    def test_accepts_well_formed_and_maps_predecessors(self):
        field = [lineage(B, A), lineage(E, C, D, swaps=(100, 200))]
        folds = {A: {B}, C: {E}, D: {E}}
        self.assertEqual(swap_lineage.validate(base_raw(field)), folds)
        self.assertEqual(swap_lineage.folds_of(field), folds)

    def test_accepts_a_reverse_swap_with_the_original_coldkey_as_tip(self):
        reverse = {"coldkey": A, "members": [
            {"coldkey": A, "fromBlock": 0, "untilBlock": 100},
            {"coldkey": B, "fromBlock": 100, "untilBlock": 200},
            {"coldkey": A, "fromBlock": 200, "untilBlock": None},
        ]}
        self.assertEqual(swap_lineage.validate(base_raw([reverse])), {B: {A}})

    def test_accepts_a_coldkey_in_two_lineages_with_separate_tenures(self):
        # A swapped to B at 100, registered again, and swapped to E at 300.
        later = {"coldkey": E, "members": [
            {"coldkey": A, "fromBlock": 100, "untilBlock": 300},
            {"coldkey": E, "fromBlock": 300, "untilBlock": None},
        ]}
        self.assertEqual(
            swap_lineage.validate(base_raw([lineage(B, A, swaps=(100,)), later])), {A: {B, E}}
        )
        overlapping = copy.deepcopy(later)
        overlapping["members"][0]["fromBlock"] = 99
        self.assert_refused(base_raw([lineage(B, A, swaps=(100,)), overlapping]))

    def assert_refused(self, raw):
        with self.assertRaises(ValueError):
            swap_lineage.validate(raw)

    def test_refuses_empty_or_non_list(self):
        self.assert_refused(base_raw([]))
        self.assert_refused(base_raw({}))
        self.assert_refused(base_raw(None))

    def test_refuses_unsorted_lineages(self):
        self.assertLess(B, E)
        self.assert_refused(base_raw([lineage(E, C), lineage(B, A)]))

    def test_refuses_fewer_than_two_members(self):
        one = {"coldkey": B, "members": [{"coldkey": B, "fromBlock": 0, "untilBlock": None}]}
        self.assert_refused(base_raw([one]))

    def test_refuses_last_member_not_current(self):
        bad = lineage(B, A)
        bad["coldkey"] = C
        self.assert_refused(base_raw([bad]))

    def test_refuses_non_contiguous_tenures(self):
        bad = lineage(B, A)
        bad["members"][1]["fromBlock"] = SWAP + 1
        self.assert_refused(base_raw([bad]))

    def test_a_first_tenure_may_start_after_block_zero(self):
        # The first member's earlier rows belong to a tenure it swapped away from.
        later = lineage(B, A)
        later["members"][0]["fromBlock"] = 5
        self.assertEqual(swap_lineage.validate(base_raw([later])), {A: {B}})

    def test_refuses_last_until_block_not_null(self):
        bad = lineage(B, A)
        bad["members"][1]["untilBlock"] = SWAP + 10
        self.assert_refused(base_raw([bad]))

    def test_refuses_empty_or_reversed_tenure(self):
        bad = lineage(B, A, swaps=(0,))
        self.assert_refused(base_raw([bad]))

    def test_refuses_member_repeated_across_lineages(self):
        self.assert_refused(base_raw([lineage(B, A), lineage(E, A)]))

    def test_refuses_member_repeated_within_lineage(self):
        self.assert_refused(base_raw([lineage(B, A, A, swaps=(10, 20))]))

    def test_refuses_bad_addresses(self):
        bad_member = lineage(B, "not-an-address")
        self.assert_refused(base_raw([bad_member]))
        bad_current = lineage(B, A)
        bad_current["coldkey"] = bad_current["members"][1]["coldkey"] = "test-cold-0"
        self.assert_refused(base_raw([bad_current]))

    def test_refuses_extra_or_missing_keys(self):
        bad = lineage(B, A)
        bad["extra"] = 1
        self.assert_refused(base_raw([bad]))
        bad = lineage(B, A)
        del bad["members"][0]["untilBlock"]
        self.assert_refused(base_raw([bad]))

    def test_refuses_bool_blocks(self):
        bad = lineage(B, A, swaps=(True,))
        self.assert_refused(base_raw([bad]))

    def test_an_earlier_member_may_appear_under_its_own_coldkey(self):
        # Rows outside a member's tenure are its own: an old coldkey that
        # registered again keeps its own row, owner entry, receipt and balance.
        raw = base_raw([lineage(B, A)])
        raw["miners"].append({"coldkey": A, "uid": 1})
        raw["pointsOwners"] = {"hk": A}
        raw["pointsReceipts"] = [{"coldkey": A}]
        raw["pointsMigration"] = {"balances": [{"coldkey": A}]}
        self.assertEqual(swap_lineage.validate(raw), {A: {B}})


class OwnerAt(unittest.TestCase):
    def test_member_by_block(self):
        raw = base_raw([lineage(E, C, D, swaps=(100, 200))])
        self.assertEqual(swap_lineage.owner_at(raw, E, 0), C)
        self.assertEqual(swap_lineage.owner_at(raw, E, 99), C)
        self.assertEqual(swap_lineage.owner_at(raw, E, 100), D)
        self.assertEqual(swap_lineage.owner_at(raw, E, 199), D)
        self.assertEqual(swap_lineage.owner_at(raw, E, 200), E)
        self.assertEqual(swap_lineage.owner_at(raw, E, 10**9), E)

    def test_non_head_returns_itself(self):
        raw = base_raw([lineage(B, A)])
        self.assertEqual(swap_lineage.owner_at(raw, C, 0), C)
        # A predecessor is not a lineage head either.
        self.assertEqual(swap_lineage.owner_at(raw, A, 0), A)
        self.assertEqual(swap_lineage.owner_at({}, C, 0), C)


def twin_fixture():
    raw = fixture(
        [
            [(5 * R, 0, 0), (0, 0, 0), (0, 2500000000, 0), (0, 0, 0)],
            [(100 * R, 0, 0), (0, 50 * R, 0), (3 * R, 0, 0), (0, 0, 0)],
        ]
    )
    raw["miners"][0]["coldkey"] = B
    raw["miners"][1]["coldkey"] = E
    return raw


def both_refuse(test, raw):
    with test.assertRaises(ValueError):
        evaluate(copy.deepcopy(raw))
    with test.assertRaises(ValueError):
        typescript_text(raw)


class Twin(unittest.TestCase):
    def test_valid_lineage_identical_output(self):
        plain = twin_fixture()
        expected = agreed(plain)
        with_lineage = twin_fixture()
        with_lineage[swap_lineage.FIELD] = [lineage(B, A), lineage(E, C, D, swaps=(10, 20))]
        python = evaluate(copy.deepcopy(with_lineage))
        typescript = json.loads(typescript_text(with_lineage))
        self.assertEqual(python, typescript)
        self.assertEqual(python, expected)
        self.assertNotIn(swap_lineage.FIELD, legacy_shape(with_lineage))

    def test_malformed_lineages_refused_by_both(self):
        def bad_contiguity():
            entry = lineage(B, A)
            entry["members"][1]["fromBlock"] = SWAP + 1
            return [entry]

        def overlapping():
            later = lineage(E, A, swaps=(SWAP - 1,))
            later["members"][0]["fromBlock"] = SWAP - 5
            return [lineage(B, A), later]

        def bad_last_until():
            entry = lineage(B, A)
            entry["members"][1]["untilBlock"] = SWAP + 1
            return [entry]

        def bad_current():
            entry = lineage(B, A)
            entry["coldkey"] = C
            return [entry]

        cases = {
            "empty": [],
            "unsorted": [lineage(E, C), lineage(B, A)],
            "single": [{"coldkey": B, "members": [{"coldkey": B, "fromBlock": 0, "untilBlock": None}]}],
            "last-not-current": bad_current(),
            "non-contiguous": bad_contiguity(),
            "overlapping-tenures": overlapping(),
            "adjacent-repeat": [lineage(B, A, A, swaps=(10, 20))],
            "last-until-set": bad_last_until(),
            "repeated": [lineage(B, A), lineage(E, A)],
            "bad-address": [lineage(B, "not-an-address")],
            "bool-block": [lineage(B, A, swaps=(True,))],
        }
        for name, field in cases.items():
            with self.subTest(name):
                raw = twin_fixture()
                raw[swap_lineage.FIELD] = field
                both_refuse(self, raw)

    def test_reverse_swap_and_an_earlier_member_row_agree_in_both(self):
        plain = twin_fixture()
        expected = agreed(plain)
        raw = twin_fixture()
        # Row 0 holds B, an earlier member of E's lineage scored as itself; E's
        # row folds a reverse swap E -> C -> E.
        reverse = {"coldkey": E, "members": [
            {"coldkey": E, "fromBlock": 0, "untilBlock": 10},
            {"coldkey": C, "fromBlock": 10, "untilBlock": 20},
            {"coldkey": E, "fromBlock": 20, "untilBlock": None},
        ]}
        raw[swap_lineage.FIELD] = [lineage(D, B), reverse]
        python = evaluate(copy.deepcopy(raw))
        typescript = json.loads(typescript_text(raw))
        self.assertEqual(python, typescript)
        self.assertEqual(python, expected)


class BaselinePair(unittest.TestCase):
    def policy(self, cutoff_block):
        policy = object.__new__(RuntimePolicy)
        policy.migration = {"cutoff_block": cutoff_block, "cutoff_day": 3}
        return policy

    def test_cutoff_before_swap_maps_to_old(self):
        raw = base_raw([lineage(B, A)])
        self.assertEqual(self.policy(SWAP - 1)._baseline_pair(raw, B, "hk"), (A, "hk"))

    def test_cutoff_at_or_after_swap_maps_to_new(self):
        raw = base_raw([lineage(B, A)])
        self.assertEqual(self.policy(SWAP)._baseline_pair(raw, B, "hk"), (B, "hk"))
        self.assertEqual(self.policy(SWAP + 5)._baseline_pair(raw, B, "hk"), (B, "hk"))

    def test_no_lineage_field_keeps_pair(self):
        raw = {"miners": [{"coldkey": B, "uid": 0}]}
        self.assertEqual(self.policy(0)._baseline_pair(raw, B, "hk"), (B, "hk"))

    def test_unrelated_coldkey_keeps_pair(self):
        raw = base_raw([lineage(B, A)])
        self.assertEqual(self.policy(0)._baseline_pair(raw, C, "hk"), (C, "hk"))

    def test_stand_in_policy_looks_up_the_cutoff_owner(self):
        # Backup and zero-predecessor checks call fixture_migration on a plain
        # stand-in that carries only baselines and migration.
        from types import SimpleNamespace

        class Asked(dict):
            def get(self, key, default=None):
                self.keys_asked.append(key)
                return default

        def asked(raw, cutoff_block):
            baselines = Asked()
            baselines.keys_asked = []
            policy = SimpleNamespace(baselines=baselines,
                                     migration={"cutoff_block": cutoff_block, "cutoff_day": 3},
                                     manifest_for_day=lambda day: {"sha256": "p"})
            got = RuntimePolicy.fixture_migration(policy, {**raw, "evalDay": "5"}, {0: "hk"})
            self.assertEqual(got, {"policySha256": "p", "cutoffDay": 3, "balances": []})
            return baselines.keys_asked

        off = {"miners": [{"coldkey": B, "uid": 0, "firstActivityDay": "1"}]}
        self.assertEqual(asked(off, SWAP - 1), [(B, "hk")])
        on = base_raw([lineage(B, A)])
        self.assertEqual(asked(on, SWAP - 1), [(A, "hk")])
        self.assertEqual(asked(on, SWAP), [(B, "hk")])


if __name__ == "__main__":
    unittest.main()


def test_python_refuses_an_unsafe_block_number_like_the_typescript_twin():
    import pytest as _pytest

    from noah.chain.ss58 import address_of
    from noah.points import swap_lineage

    old, new = address_of(bytes([41]) * 32), address_of(bytes([42]) * 32)
    raw = {swap_lineage.FIELD: [{"coldkey": new, "members": [
        {"coldkey": old, "fromBlock": 0, "untilBlock": 2**60},
        {"coldkey": new, "fromBlock": 2**60, "untilBlock": None},
    ]}]}
    with _pytest.raises(ValueError):
        swap_lineage.validate(raw)
