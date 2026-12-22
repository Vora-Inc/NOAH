import json
from pathlib import Path

import pytest

from noah.reports.backing.constants import PERQUINTILL_ONE
from noah.reports.backing.u64f64 import (
    calculate_decayed_mass_and_conviction,
    calculate_price,
    drop_ppm,
    exp_decay,
    i64f64_checked_div,
    i64f64_checked_mul,
    i64f64_exp,
    i64f64_saturating_mul,
    price_1e9,
    roll_forward_buy_long_lock,
    safe_div,
    saturating_mul,
)

VECTORS = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "oracle-vectors.json"
ORACLE = Path(__file__).resolve().parents[1] / "oracle" / "target" / "release" / "backing-form-oracle"


def test_drop_ppm_floors():
    assert drop_ppm(1000, 333) == 667_000
    assert drop_ppm(3, 1) == 666_666


def test_safe_div_zero_and_overflow_are_zero():
    assert safe_div(1 << 64, 0) == 0
    huge = (1 << 128) - 1
    assert safe_div(huge, 1) == 0
    assert saturating_mul(huge, huge) == (1 << 128) - 1


def test_sn82_sketch_matches_runtime_price_scale():
    quote = int("06f05b597227b973", 16)
    bits = calculate_price(69_342_974_999_283, 2_246_289_429_597, quote)
    assert price_1e9(bits) == 32_393_900


def test_half_weight_price_is_reserve_ratio():
    bits = calculate_price(4, 2, PERQUINTILL_ONE // 2)
    assert price_1e9(bits) == 500_000_000


def test_oracle_vectors_match_python():
    if not VECTORS.exists():
        pytest.skip("oracle vectors are generated after the Rust oracle build")
    document = json.loads(VECTORS.read_text())
    assert len(document["vectors"]) >= 200
    for vector, expected in zip(document["vectors"], document["results"], strict=True):
        if vector["op"] == "price":
            bits = calculate_price(int(vector["x"]), int(vector["y"]), int(vector["quote"]))
            assert str(bits) == expected["bits"]
            assert str(price_1e9(bits)) == expected["price_1e9"]
        elif vector["op"] == "div":
            assert str(safe_div(int(vector["lhs"]), int(vector["rhs"]))) == expected["bits"]
        else:
            assert str(saturating_mul(int(vector["lhs"]), int(vector["rhs"]))) == expected["bits"]


# Expected values below were printed by Rust: the v601 lock.rs functions compiled
# against substrate-fixed d5f70362.
ONE = 1 << 64
I128_MIN = -(1 << 127)
I128_MAX = (1 << 127) - 1


def test_i64f64_mul_floors_and_div_truncates():
    assert i64f64_checked_mul(-1, 1) == -1
    assert i64f64_checked_mul(-3, ONE // 2) == -2
    assert i64f64_checked_div(-7, 2 * ONE) == -3
    assert i64f64_checked_div(7, -2 * ONE) == -3
    assert i64f64_checked_div(-7, -2 * ONE) == 3


def test_i64f64_overflow_and_zero_divisor():
    assert i64f64_checked_mul(I128_MIN, -ONE) is None
    assert i64f64_checked_mul(I128_MIN, ONE) == I128_MIN
    assert i64f64_saturating_mul(I128_MIN, -ONE) == I128_MAX
    assert i64f64_saturating_mul(I128_MAX, -2 * ONE) == I128_MIN
    assert i64f64_checked_div(I128_MIN, -ONE) is None
    assert i64f64_checked_div(ONE, 0) is None


@pytest.mark.parametrize("operand,expected", [
    (0, ONE),
    (-40 * ONE, 78),
    (-1 * ONE, 6786177901268885275),
    (1 * ONE, 50143447687050035200),
    (2 * ONE, 136304026803256390399),
    (44 * ONE, None),
    (I128_MIN, None),
    (I128_MAX, None),
])
def test_i64f64_exp_matches_rust(operand, expected):
    # exp(1) is the crate's I9F23 constant, so its low 41 bits are zero.
    assert i64f64_exp(operand) == expected


@pytest.mark.parametrize("dt,tau,expected", [
    (0, 0, ONE),
    (0, 934_866, ONE),
    (1, 0, 0),
    (612, 934_866, 18434672062389637421),
    (612, 311_622, 18410551735259355508),
    (40, 1, 78),
    (41, 1, 78),
    (99_999_999, 934_866, 78),
    ((1 << 64) - 1, 1, 78),
])
def test_exp_decay_matches_rust_and_clamps_at_minus_40(dt, tau, expected):
    assert exp_decay(dt, tau) == expected


ROLL_VECTORS = [
    ((1000000, 100 << 64, 10, 500010, 934866, 934866, False, False, None),
     (585765, 5780231443412398530680500, 500010)),
    ((1000000, 100 << 64, 10, 500010, 934866, 311622, False, False, None),
     (585765, 10647193116811651109739200, 500010)),
    ((1000000, 100 << 64, 10, 500010, 311622, 934866, False, False, None),
     (200988, 3550021332547303855680500, 500010)),
    ((1000000, 100 << 64, 10, 500010, 934866, 311622, False, True, None),
     (1000000, 14739533039218911214739200, 500010)),
    ((1000000, 100 << 64, 10, 500010, 0, 934866, False, False, None),
     (0, 0, 500010)),
    ((1000000, 100 << 64, 10, 500010, 934866, 0, False, False, None),
     (585765, 0, 500010)),
    ((1000000, 100 << 64, 10, 500010, 934866, 311622, True, False, None),
     (585765, 10805457042336475502346240, 500010)),
    ((1000000, 100 << 64, 10, 500010, 934866, 311622, False, False, 200010),
     (585765, 13364502226291628635418629, 500010)),
    ((1000000, 100 << 64, 10, 500010, 934866, 311622, False, False, 10),
     (585765, 10647193116811651109739200, 500010)),
    ((1000000, 100 << 64, 10, 500010, 934866, 311622, False, False, 500010),
     (585765, 10805457042336475502346240, 500010)),
    ((1000000, 100 << 64, 10, 500010, 934866, 311622, False, False, 500011),
     (585765, 10647193116811651109739200, 500010)),
    ((1000000, 100 << 64, 10, 100000010, 934866, 311622, False, False, None),
     (0, 0, 100000010)),
    ((120, 0, 10, 300010, 934866, 934866, False, False, None),
     (0, 0, 300010)),
    ((120, 1000 << 64, 10, 300010, 934866, 934866, False, False, None),
     (87, 13898369484632954615440, 300010)),
    ((99, 0, 10, 300010, 934866, 934866, False, True, None),
     (0, 0, 300010)),
    ((99, 0, 10, 300010, 934866, 311622, False, True, 300010),
     (0, 0, 300010)),
]


@pytest.mark.parametrize("arguments,expected", ROLL_VECTORS)
def test_roll_forward_matches_rust(arguments, expected):
    assert roll_forward_buy_long_lock(*arguments) == expected


@pytest.mark.parametrize("now,expected", [
    (9_779_476, (60_509_440_888, 2312316102444655440819350784, 9_779_476)),
    (9_779_478, (60_509_311_438, 2319465052682890363164158035, 9_779_478)),
])
def test_roll_forward_matches_mainnet_sn1(now, expected):
    assert roll_forward_buy_long_lock(
        60_549_065_714, 121_860_282_491_339_817_414_518_452, 9_778_864, now,
        934_866, 311_622, False, False,
    ) == expected


@pytest.mark.parametrize("now", [9, 10])
def test_roll_forward_without_elapsed_blocks_keeps_the_state(now):
    assert roll_forward_buy_long_lock(500, 7, 10, now, 934_866, 311_622, False, False) == (500, 7, 10)
    assert roll_forward_buy_long_lock(500, 7, 10, now, 934_866, 311_622, True, False) == (500, 500 << 64, 10)


@pytest.mark.parametrize("mass,conviction,expected", [
    (99, (100 << 64) - 1, (0, 0, 10)),
    (99, 100 << 64, (99, 100 << 64, 10)),
    (100, 0, (100, 0, 10)),
])
def test_dust_cleanup_needs_both_mass_and_conviction_below_threshold(mass, conviction, expected):
    assert roll_forward_buy_long_lock(mass, conviction, 10, 10, 934_866, 934_866, False, True) == expected


def test_decayed_mass_at_zero_elapsed_is_identity():
    for rates in ((934_866, 934_866), (934_866, 311_622), (0, 5), (5, 0)):
        for perpetual in (True, False):
            assert calculate_decayed_mass_and_conviction(12_345, 678 << 64, 0, *rates, perpetual) == (
                12_345, 678 << 64)
