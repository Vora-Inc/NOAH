"""20-sample floor-of-floors truth, including void samples."""

import pytest

from noah.reports.forecast_truth import SAMPLE_COUNT, SAMPLE_SPACING, sample_block_numbers, truth_ppm


def _repeat(sample, count=SAMPLE_COUNT):
    return [dict(sample) for _ in range(count)]


def test_sample_blocks_are_t_then_every_360_back_through_6840():
    blocks = sample_block_numbers(100_000)
    assert blocks[0] == 100_000
    assert blocks[1] == 100_000 - SAMPLE_SPACING
    assert blocks[-1] == 100_000 - 19 * SAMPLE_SPACING == 100_000 - 6_840
    assert len(blocks) == 20
    assert all(blocks[i] - blocks[i + 1] == SAMPLE_SPACING for i in range(19))
    with pytest.raises(ValueError):
        sample_block_numbers(6_839)


def test_constant_samples_floor_each_block_then_the_average():
    result = truth_ppm(_repeat({1: 1, 2: 1, 3: 1}), target_block=20_000)
    assert result.status == "ok" and result.reason is None
    assert result.blocks[0] == 20_000
    assert result.ppm == {1: 333_333, 2: 333_333, 3: 333_333}
    assert sum(result.ppm.values()) <= 1_000_000


def test_floor_of_floors_is_below_the_exact_half():
    samples = []
    for _ in range(10):
        samples.append({1: 1, 2: 2})
    for _ in range(10):
        samples.append({1: 2, 2: 1})
    result = truth_ppm(samples)
    # Each block floors 1/3 and 2/3 to 333_333 and 666_666. The exact mean is 500_000.
    assert result.status == "ok"
    assert result.ppm[1] == 499_999
    assert result.ppm[2] == 499_999


def test_subnet_missing_from_a_sample_contributes_zero_for_that_block():
    samples = _repeat({1: 1, 2: 1}, 10) + _repeat({1: 1}, 10)
    result = truth_ppm(samples)
    assert result.ppm[1] == 750_000
    assert result.ppm[2] == 250_000
    assert 3 not in result.ppm


def test_tuple_emission_is_tao_in_plus_excess_and_order_is_the_sample_order():
    combined = _repeat({7: 3})
    parts = _repeat({7: (1, 2)})
    assert truth_ppm(combined).ppm == truth_ppm(parts).ppm == {7: 1_000_000}


def test_missing_sample_and_zero_denominator_void_the_day():
    incomplete = _repeat({1: 5})
    incomplete[4] = None
    missing = truth_ppm(incomplete, target_block=20_000)
    assert missing.status == "void" and missing.reason == "incomplete_sample" and missing.ppm is None
    assert missing.blocks[0] == 20_000
    short = truth_ppm(_repeat({1: 5}, 19))
    assert short.status == "void" and short.reason == "incomplete_sample"
    empty = _repeat({1: 5})
    empty[0] = {}
    zero = truth_ppm(empty)
    assert zero.status == "void" and zero.reason == "zero_denominator" and zero.ppm is None
    zeros = _repeat({1: 0, 2: 0})
    assert truth_ppm(zeros).reason == "zero_denominator"


def test_negative_or_non_integer_emission_is_rejected():
    with pytest.raises(ValueError):
        truth_ppm(_repeat({1: -1}))
    with pytest.raises(ValueError):
        truth_ppm(_repeat({1: 1.0}))
    with pytest.raises(ValueError):
        truth_ppm(_repeat({0: 1}))
