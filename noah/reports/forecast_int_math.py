"""Deterministic integer log for the emission-share forecast.

Python ints only: addition, subtraction, multiplication, floor division,
shifts, and comparisons. No float and no math library. The series is the
routine checked in the S0 integer note, at scale 10**40, then rounded
half-up to micronats (scale 1,000,000).

Nothing here turns a reward policy on or reads the chain.
"""

from __future__ import annotations

S = 10**40
LN2 = 6931471805599453094172321214581765680755  # ln(2) * 10**40, truncated
MICRO = 10**6
PPM_MAX = 1_000_000
EPSILON_PPM = 100


def ln_abs_scaled(a: int, b: int) -> tuple[int, int]:
    """Return ``(sign, |ln(a/b)| * S)`` for positive ints. Truncation is far below 1e-30."""
    if type(a) is not int or type(b) is not int or a <= 0 or b <= 0:
        raise ValueError("positive integers required")
    if a == b:
        return 1, 0
    k = a.bit_length() - b.bit_length()
    if k >= 0:
        x, y = a, b << k
    else:
        x, y = a << -k, b
    # x/y is in (1/2, 2); move it into [1/sqrt(2), sqrt(2)].
    if x * x > 2 * y * y:
        k += 1
        y <<= 1
    elif 2 * x * x < y * y:
        k -= 1
        x <<= 1
    num = x - y
    zs = 1 if num >= 0 else -1
    z = (abs(num) * S) // (x + y)  # |z| <= 0.1716 * S
    z2 = (z * z) // S
    acc, term, n = 0, z, 1
    while term:
        acc += term // n
        term = (term * z2) // S
        n += 2
    total = k * LN2 + 2 * zs * acc
    return (1 if total >= 0 else -1), abs(total)


def ln_micro(a: int, b: int) -> int:
    """``round_half_up(|ln(a/b)| * 1_000_000)``."""
    _, value = ln_abs_scaled(a, b)
    return (value * MICRO + S // 2) // S


def score_error(prediction_ppm: int, truth_ppm: int, eps: int = EPSILON_PPM) -> int:
    """Per-forecast error in micronats: ``|ln((p+eps)/(t+eps))|``."""
    if (
        type(prediction_ppm) is not int
        or type(truth_ppm) is not int
        or type(eps) is not int
        or prediction_ppm < 0
        or truth_ppm < 0
        or eps <= 0
    ):
        raise ValueError("score error requires nonnegative integer ppm and a positive floor")
    return ln_micro(prediction_ppm + eps, truth_ppm + eps)


def rhu(numerator: int, denominator: int) -> int:
    """Round-half-up of ``numerator / denominator`` for a nonnegative rational."""
    if (
        type(numerator) is not int
        or type(denominator) is not int
        or numerator < 0
        or denominator <= 0
    ):
        raise ValueError("round-half-up requires a nonnegative rational")
    return (2 * numerator + denominator) // (2 * denominator)


def equal_group_mean(sums: tuple[int, ...] | list[int], counts: tuple[int, ...] | list[int]) -> int:
    """Equal average of group means, rounded half-up once.

    ``sums[i] / counts[i]`` is kept exact. The average of those ratios is one
    rational, and only that quotient is rounded.
    """
    if len(sums) != len(counts) or not sums:
        raise ValueError("group totals")
    product = 1
    for count in counts:
        if type(count) is not int or count <= 0:
            raise ValueError("group count")
        product *= count
    numerator = 0
    for total, count in zip(sums, counts):
        if type(total) is not int or total < 0:
            raise ValueError("group total")
        numerator += total * (product // count)
    return rhu(numerator, len(sums) * product)
