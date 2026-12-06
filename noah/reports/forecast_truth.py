"""Integer emission-share truth for one forecast target.

Twenty samples, at the target block T and then every 360 blocks back through
T-6840. Each sample's numerator is ``SubnetTaoInEmission + SubnetExcessTao``.
A subnet missing from a sample is outside the emit set for that block and
contributes 0. Per sample, ``ppm = floor(1_000_000 * num / den)``. The truth
is ``floor`` of the sum of those twenty ppm values divided by 20.

A missing sample, a short series, or a sample whose denominator is 0 voids
the day. A zero denominator is not scored as a zero-share truth: that reading
cannot be told apart from a failed read. A subnet that is simply absent from
a sample with a positive denominator still contributes 0, which is the
outside-the-emit-set rule.

Pure data. No chain reads.
"""

from __future__ import annotations

from dataclasses import dataclass

from .forecast_int_math import MICRO

SAMPLE_COUNT = 20
SAMPLE_SPACING = 360


@dataclass(frozen=True)
class TruthResult:
    status: str
    reason: str | None
    ppm: dict[int, int] | None
    blocks: tuple[int, ...] | None


def sample_block_numbers(target_block: int) -> tuple[int, ...]:
    """``(T, T-360, ..., T-6840)``."""
    if type(target_block) is not int or target_block < (SAMPLE_COUNT - 1) * SAMPLE_SPACING:
        raise ValueError("target block does not cover 20 samples")
    return tuple(target_block - index * SAMPLE_SPACING for index in range(SAMPLE_COUNT))


def _void(reason: str, blocks: tuple[int, ...] | None) -> TruthResult:
    return TruthResult("void", reason, None, blocks)


def _numerator(value) -> int:
    if type(value) is int:
        if value < 0:
            raise ValueError("negative emission")
        return value
    if (
        type(value) is tuple
        and len(value) == 2
        and type(value[0]) is int
        and type(value[1]) is int
        and value[0] >= 0
        and value[1] >= 0
    ):
        return value[0] + value[1]
    raise ValueError("emission value")


def _sample_nums(sample) -> dict[int, int] | None:
    """Return numerators, or None when the sample slot is missing."""
    if sample is None:
        return None
    if not isinstance(sample, dict):
        raise ValueError("sample")
    nums = {}
    for netuid, value in sample.items():
        if type(netuid) is not int or not 1 <= netuid <= 65535:
            raise ValueError("sample netuid")
        nums[netuid] = _numerator(value)
    return nums


def truth_ppm(samples, *, target_block: int | None = None) -> TruthResult:
    """Floor-of-floors truth. ``samples[0]`` is block T when a target is given."""
    blocks = sample_block_numbers(target_block) if target_block is not None else None
    if isinstance(samples, (str, bytes)) or not isinstance(samples, (list, tuple)):
        raise ValueError("samples")
    if len(samples) != SAMPLE_COUNT:
        return _void("incomplete_sample", blocks)
    parsed = []
    for sample in samples:
        nums = _sample_nums(sample)
        if nums is None:
            return _void("incomplete_sample", blocks)
        if sum(nums.values()) == 0:
            return _void("zero_denominator", blocks)
        parsed.append(nums)
    netuids = set()
    for nums in parsed:
        netuids.update(nums)
    totals = {netuid: 0 for netuid in netuids}
    for nums in parsed:
        denominator = sum(nums.values())
        for netuid in netuids:
            totals[netuid] += (MICRO * nums.get(netuid, 0)) // denominator
    return TruthResult(
        "ok",
        None,
        {netuid: value // SAMPLE_COUNT for netuid, value in totals.items()},
        blocks,
    )
