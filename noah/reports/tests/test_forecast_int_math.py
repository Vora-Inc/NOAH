"""Golden vectors for the integer log and the single final round-half-up."""

import ast
from decimal import Decimal, ROUND_HALF_UP, getcontext
from pathlib import Path

import pytest

from noah.reports.forecast_int_math import (
    equal_group_mean,
    ln_micro,
    rhu,
    score_error,
)

getcontext().prec = 80

# Independent 80-digit decimal reference, rounded half-up to micronats.
GOLDEN = (
    (1, 1, 0),
    (2, 1, 693147),
    (1, 2, 693147),
    (10, 1, 2302585),
    (3, 2, 405465),
    (7, 3, 847298),
    (999, 1000, 1001),
    (1001, 1000, 1000),
    (100, 100, 0),
    (1_000_100, 100, 9_210_440),
    (100, 1_000_100, 9_210_440),
    (500_100, 500_100, 0),
    (1100, 100, 2_397_895),
    (123_456, 789, 5_052_874),
    (2**40, 3**20, 5_753_641),
    (1_000_000, 1, 13_815_511),
    (1_000_100, 1_000_100, 0),
    (101, 100, 9950),
    (100_000_100, 100, 13_815_512),
    (250_100, 100_100, 915_691),
)


def _decimal_ln_micro(a, b):
    value = abs((Decimal(a) / Decimal(b)).ln()) * Decimal(10**6)
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


@pytest.mark.parametrize(("a", "b", "expected"), GOLDEN)
def test_ln_micro_golden_vectors(a, b, expected):
    assert ln_micro(a, b) == expected
    assert _decimal_ln_micro(a, b) == expected
    assert ln_micro(b, a) == expected
    assert type(ln_micro(a, b)) is int


def test_repeated_calls_are_identical_and_floats_are_rejected():
    first = [ln_micro(a, b) for a, b, _ in GOLDEN]
    second = [ln_micro(a, b) for a, b, _ in GOLDEN]
    assert first == second
    with pytest.raises(ValueError):
        ln_micro(1.5, 1)
    with pytest.raises(ValueError):
        ln_micro(0, 1)
    with pytest.raises(ValueError):
        score_error(True, 0)


def test_integer_module_has_no_float_constants_or_math_import():
    source = Path(__file__).parents[1].joinpath("forecast_int_math.py").read_text()
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant):
            assert not isinstance(node.value, float)
        if isinstance(node, ast.Import):
            assert all(alias.name != "math" for alias in node.names)
        if isinstance(node, ast.ImportFrom):
            assert node.module != "math"


def test_score_error_floor_and_symmetry():
    assert score_error(0, 0) == 0
    assert score_error(1_000_000, 0) == ln_micro(1_000_100, 100) == 9_210_440
    assert score_error(0, 1_000_000) == score_error(1_000_000, 0)
    assert score_error(10_000, 10_000) == 0
    assert 0 <= score_error(123, 456) <= 9_210_440


def test_round_half_up_and_equal_group_mean_round_once():
    assert rhu(1, 2) == 1
    assert rhu(1, 3) == 0
    assert rhu(2, 3) == 1
    assert rhu(5, 2) == 3
    # 6/12 is exactly one half. Floor would yield 0; half-up yields 1.
    assert equal_group_mean([3, 0, 0], [2, 2, 1]) == 1
    samples = [(1, 1, 0, 1, 4, 2), (5, 2, 7, 3, 1, 4), (0, 1, 0, 1, 1, 1)]
    for s1, c1, s2, c2, s3, c3 in samples:
        expanded = rhu(s1 * c2 * c3 + s2 * c1 * c3 + s3 * c1 * c2, 3 * c1 * c2 * c3)
        assert equal_group_mean([s1, s2, s3], [c1, c2, c3]) == expanded
