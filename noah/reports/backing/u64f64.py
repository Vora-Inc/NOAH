"""Bit-exact U64F64 operations used by subtensor's calculate_price.

Mirrors substrate-fixed 0.6.0 (rev d5f70362) ``FixedU128<U64>`` division and
multiplication, and ``safe_div`` from subtensor ``primitives/safe-math`` at
d967d135 (``checked_div(...).unwrap_or_default()``). ``calculate_price`` follows
``pallets/swap/src/pallet/balancer.rs`` lines 220-228: ``(w1/w2) * (y/x)`` with
``w2`` the quote Perquintill parts and ``w1 = 10^18 - w2`` (saturating).

The lock helpers mirror ``ConvictionModel`` in subtensor v601
``pallets/subtensor/src/staking/lock.rs`` and the ``I64F64`` operations and
``transcendental::exp`` it uses from the same substrate-fixed revision. Every
fixed-point value here is its raw integer bits.
"""

from __future__ import annotations

from .constants import PERQUINTILL_ONE

_MASK128 = (1 << 128) - 1
_MASK64 = (1 << 64) - 1

DEFAULT_UNLOCK_RATE = 934_866
DEFAULT_MATURITY_RATE = 934_866
LOCK_STATE_ZERO_THRESHOLD = 100

_ONE = 1 << 64
_I128_MIN = -(1 << 127)
_I128_MAX = (1 << 127) - 1
_MIN_RATIO = -40 << 64
# transcendental::E is an I9F23, so exp(1) carries only 23 fractional bits.
_I64F64_E = 0x15BF0A8 << 41


def saturating_from_num(value: int) -> int:
    """U64F64 bits for a non-negative integer. Saturates outside 0..2^64-1."""
    if value <= 0:
        return 0
    if value >= (1 << 64):
        return _MASK128
    return value << 64


def safe_div(lhs_bits: int, rhs_bits: int) -> int:
    """checked_div.unwrap_or_default(): 0 on a zero divisor or overflow."""
    if rhs_bits == 0:
        return 0
    quotient = (lhs_bits << 64) // rhs_bits
    if quotient > _MASK128:
        return 0
    return quotient


def saturating_mul(lhs_bits: int, rhs_bits: int) -> int:
    """Unsigned saturating fixed multiply: (a * b) >> 64, saturating at 2^128-1."""
    shifted = (lhs_bits * rhs_bits) >> 64
    if shifted > _MASK128:
        return _MASK128
    return shifted


def price_1e9(bits: int) -> int:
    """floor(P * 1e9), matching current_alpha_price at runtime/src/lib.rs:2874-2877."""
    scaled = saturating_mul(bits, saturating_from_num(1_000_000_000))
    return scaled >> 64


def base_weight_parts(quote_parts: int) -> int:
    if quote_parts >= PERQUINTILL_ONE:
        return 0
    return PERQUINTILL_ONE - quote_parts


def calculate_price(x: int, y: int, quote_parts: int) -> int:
    """Raw U64F64 bits of (w1/w2) * (y/x)."""
    w2 = saturating_from_num(quote_parts)
    w1 = saturating_from_num(base_weight_parts(quote_parts))
    x_fixed = saturating_from_num(x)
    y_fixed = saturating_from_num(y)
    return saturating_mul(safe_div(w1, w2), safe_div(y_fixed, x_fixed))


def drop_ppm(price_before: int, price_after: int) -> int:
    """floor((P_B - P_after) * 1_000_000 / P_B) on raw bits."""
    if price_before <= 0:
        raise ValueError("drop_ppm requires a positive price")
    return ((price_before - price_after) * 1_000_000) // price_before


def qualifies(price_before: int, price_after: int, numerator: int, denominator: int) -> bool:
    """Exact integer test P_after * denominator <= P_B * numerator."""
    return price_after * denominator <= price_before * numerator


def _i64f64_checked(bits: int) -> int | None:
    return bits if _I128_MIN <= bits <= _I128_MAX else None


def _i64f64_saturate(bits: int) -> int:
    return max(_I128_MIN, min(_I128_MAX, bits))


def i64f64_saturating_from_num(value: int) -> int:
    return _i64f64_saturate(value << 64)


def i64f64_checked_mul(lhs_bits: int, rhs_bits: int) -> int | None:
    """Arithmetic shift, so a negative product rounds toward negative infinity."""
    return _i64f64_checked((lhs_bits * rhs_bits) >> 64)


def i64f64_saturating_mul(lhs_bits: int, rhs_bits: int) -> int:
    return _i64f64_saturate((lhs_bits * rhs_bits) >> 64)


def i64f64_checked_div(lhs_bits: int, rhs_bits: int) -> int | None:
    """Rust integer division: truncates toward zero, unlike Python's //."""
    if rhs_bits == 0:
        return None
    quotient = (abs(lhs_bits) << 64) // abs(rhs_bits)
    return _i64f64_checked(-quotient if (lhs_bits < 0) != (rhs_bits < 0) else quotient)


def i64f64_exp(operand_bits: int) -> int | None:
    """substrate_fixed::transcendental::exp::<I64F64, I64F64>; None is its Err(())."""
    if operand_bits == 0:
        return _ONE
    if operand_bits == _ONE:
        return _I64F64_E
    negative = operand_bits < 0
    operand = _i64f64_checked(abs(operand_bits))
    if operand is None:
        return None
    result = _i64f64_checked(operand + _ONE)
    if result is None:
        return None
    term = operand
    for index in range(2, 64):
        term = i64f64_checked_mul(term, operand)
        if term is None:
            return None
        term = i64f64_checked_div(term, index << 64)
        if term is None:
            return None
        result = _i64f64_checked(result + term)
        if result is None:
            return None
    return i64f64_checked_div(_ONE, result) if negative else result


def _u64f64_saturating_add(lhs_bits: int, rhs_bits: int) -> int:
    return min(lhs_bits + rhs_bits, _MASK128)


def exp_decay(dt: int, tau: int) -> int:
    """ConvictionModel::exp_decay: U64F64 bits of exp(-dt / tau), clamped at exp(-40)."""
    if dt == 0:
        return _ONE
    if tau == 0:
        return 0
    ratio = i64f64_checked_div(i64f64_saturating_from_num(-dt), i64f64_saturating_from_num(tau))
    clamped = _MIN_RATIO if ratio is None else max(ratio, _MIN_RATIO)
    decay = i64f64_exp(clamped)
    return 0 if decay is None else max(decay, 0)


def calculate_decayed_mass_and_conviction(
    locked_mass: int,
    conviction_bits: int,
    dt: int,
    unlock_rate: int,
    maturity_rate: int,
    perpetual_lock: bool,
) -> tuple[int, int]:
    """ConvictionModel::calculate_decayed_mass_and_conviction as (mass, conviction bits)."""
    unlock_decay = exp_decay(dt, unlock_rate)
    maturity_decay = exp_decay(dt, maturity_rate)
    mass_fixed = saturating_from_num(locked_mass)
    if perpetual_lock:
        new_locked_mass = locked_mass
        from_mass = saturating_mul(mass_fixed, max(_ONE - maturity_decay, 0))
    else:
        new_locked_mass = saturating_mul(unlock_decay, mass_fixed) >> 64
        if unlock_rate == maturity_rate:
            elapsed = safe_div(saturating_from_num(dt), saturating_from_num(maturity_rate))
            from_mass = saturating_mul(mass_fixed, saturating_mul(elapsed, maturity_decay))
        elif unlock_rate == 0 or maturity_rate == 0:
            from_mass = 0
        else:
            # Both decays are at most 1.0, so their I64F64 bits equal their U64F64 bits.
            gamma = i64f64_checked_div(
                i64f64_saturating_mul(
                    i64f64_saturating_from_num(unlock_rate), unlock_decay - maturity_decay
                ),
                i64f64_saturating_from_num(unlock_rate - maturity_rate),
            )
            from_mass = 0 if gamma is None or gamma <= 0 else saturating_mul(mass_fixed, gamma)
    from_existing = saturating_mul(maturity_decay, conviction_bits)
    return new_locked_mass, _u64f64_saturating_add(from_existing, from_mass)


def _roll_without_dust_cleanup(
    locked_mass: int,
    conviction_bits: int,
    last_update: int,
    now: int,
    unlock_rate: int,
    maturity_rate: int,
    owner_lock: bool,
    perpetual_lock: bool,
) -> tuple[int, int, int]:
    if now > last_update:
        locked_mass, conviction_bits = calculate_decayed_mass_and_conviction(
            locked_mass, conviction_bits, now - last_update, unlock_rate, maturity_rate, perpetual_lock
        )
        last_update = now
    if owner_lock:
        conviction_bits = saturating_from_num(locked_mass)
    return locked_mass, conviction_bits, last_update


def roll_forward_buy_long_lock(
    locked_mass: int,
    conviction_bits: int,
    last_update: int,
    now: int,
    unlock_rate: int,
    maturity_rate: int,
    owner_lock: bool,
    perpetual_lock: bool,
    owner_lost_at: int | None = None,
) -> tuple[int, int, int]:
    """ConvictionModel::roll_forward_lock_with_owner_lost.

    Returns (locked_mass, conviction bits, last_update) after dust cleanup.
    """
    state = (locked_mass, conviction_bits, last_update)
    if not owner_lock and owner_lost_at is not None and last_update < owner_lost_at <= now:
        # Settle under the owner policy up to the handover, then as an ordinary lock.
        state = _roll_without_dust_cleanup(
            *state, owner_lost_at, unlock_rate, maturity_rate, True, perpetual_lock
        )
    mass, conviction, updated = _roll_without_dust_cleanup(
        *state, now, unlock_rate, maturity_rate, owner_lock, perpetual_lock
    )
    if mass < LOCK_STATE_ZERO_THRESHOLD and conviction < LOCK_STATE_ZERO_THRESHOLD << 64:
        return 0, 0, updated
    return mass, conviction, updated
