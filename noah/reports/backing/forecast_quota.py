"""Forecast-aware commitment space check. Arithmetic only; no chain read here.

``commitment_quota.required_space_for_payload`` keeps its report allowlist
``(32, 79, 203, 207)`` exactly as it is. That list is by length alone, and two
lengths collide with the forecast lane:

* 79 bytes is both the report context envelope (``noah-rpt-c1``) and the
  forecast commit envelope (``noah-fct-c1``).
* 207 bytes is both a report reveal and a forecast reveal with 59 subnets
  (``30 + 3 * 59``).

So this module classifies by the 11-byte domain tag first and by length
second. An unknown tag or an unknown length is refused, never charged as
something else.

The chain charges ``max(100, len)`` per field against ``MaxSpace`` (3,100) for
one tempo. ``daily_budget`` adds a miner's whole day of fields and compares
that sum with the limit. It is a conservative check: the chain's counter
resets every tempo, and a day spans many tempos, so a day that fits in one
tempo's limit always fits.

Worked budgets (three assigned reports plus one forecast commit and one reveal):

* 3 x (100 + 203) + 100 + (30 + 3 x 106) = 1,357  (the S0 figure, 106 subnets)
* 3 x (100 + 203) + 100 + (30 + 3 x 160) = 1,519  (the 160-subnet cap)
* 3 x (100 + 207) + 100 + (30 + 3 x 160) = 1,531  (cap, 207-byte report reveals)

All are below 3,100.

This file is private to the forecast lane and is not part of the public
package. ``commitment_quota.py`` is unchanged.
"""

from ..common import ReportError
from .commitment_quota import assess_quota, required_space_for_payload
from .protocol.forecast_preimage import (
    COMMIT_DOMAIN as FORECAST_COMMIT_DOMAIN, COMMIT_ENVELOPE, FORECAST_DOMAIN, HEADER, MAX_SUBNETS,
    payload_space,
)

MAX_SPACE = 3_100
MINIMUM_CHARGE = 100
REPORT_CONTEXT_DOMAIN = b'noah-rpt-c1'
REPORT_REVEAL_DOMAIN = b'noah-rpt-v1'
REPORT_LENGTHS = (32, 79, 203, 207)
FORECAST_REVEAL_LENGTHS = frozenset(HEADER.size + 3 * count for count in range(MAX_SUBNETS + 1))
SPEC_WORST_CASE = 1_357
CAP_WORST_CASE = 1_531
# Every charge one forecast field can cost: 100 for the 79-byte commit, and
# max(100, 30 + 3N) for a reveal with N subnets, N <= 160.
FORECAST_CHARGES = frozenset({MINIMUM_CHARGE} | {max(MINIMUM_CHARGE, size) for size in FORECAST_REVEAL_LENGTHS})
QUOTA_RULE = 'noah-forecast-quota/1'


def _require(condition, message):
    if not condition:
        raise ReportError('commitment quota: ' + message)


def payload_kind(payload):
    """One of the five accepted field kinds. Anything else is refused."""
    _require(type(payload) is bytes, 'payload must be bytes')
    size = len(payload)
    if payload.startswith(FORECAST_COMMIT_DOMAIN):
        _require(size == COMMIT_ENVELOPE.size, 'unsupported forecast commit length')
        return 'forecast-commit'
    if payload.startswith(FORECAST_DOMAIN):
        _require(size in FORECAST_REVEAL_LENGTHS, 'unsupported forecast reveal length')
        return 'forecast-reveal'
    if payload.startswith(REPORT_CONTEXT_DOMAIN):
        _require(size == 79, 'unsupported report context length')
        return 'report-context-commit'
    if payload.startswith(REPORT_REVEAL_DOMAIN):
        _require(size in (203, 207), 'unsupported report reveal length')
        return 'report-reveal'
    # A bare 32-byte digest carries no tag. Every other untagged length,
    # including an untagged 79, 203 or 207, is not a known field here.
    _require(size == 32, 'unknown payload domain or length')
    return 'report-commit'


def required_space(payload):
    """``max(100, len)`` for a known field, after a full structural check."""
    kind = payload_kind(payload)
    if kind.startswith('forecast-'):
        try:
            return payload_space(payload)
        except ValueError:
            raise ReportError('commitment quota: malformed forecast payload') from None
    return required_space_for_payload(payload)


def daily_budget(payloads, *, max_space=MAX_SPACE):
    """Sum a day's fields. ``allowed`` is false above ``max_space``."""
    _require(type(max_space) is int and 0 < max_space < 2**32, 'invalid space limit')
    _require(isinstance(payloads, (list, tuple)), 'payload list')
    rows = [{'kind': payload_kind(payload), 'bytes': len(payload), 'required_space': required_space(payload)}
            for payload in payloads]
    counts = {}
    for row in rows:
        counts[row['kind']] = counts.get(row['kind'], 0) + 1
    # One forecast commit and one reveal a day; a second is a different day's
    # reveal landing in the same day, which the caller budgets separately.
    _require(counts.get('forecast-commit', 0) <= 1, 'more than one forecast commit in a day')
    total = sum(row['required_space'] for row in rows)
    return {'schema': 'noah.forecast-commitment-budget/1', 'fields': rows, 'required_space': total,
            'max_space': max_space, 'allowed': total <= max_space}


def require_daily_budget(payloads, *, max_space=MAX_SPACE):
    budget = daily_budget(payloads, max_space=max_space)
    _require(budget['allowed'], 'daily forecast and report fields exceed the space limit')
    return budget


def require_forecast_charge(required_space):
    """The integer a forecast field is charged, or a refusal.

    The miner's quota hook passes only this integer. A value no forecast field
    can cost (for example a report batch, or a reveal above 160 subnets) is
    refused here instead of being read against the chain.
    """
    _require(type(required_space) is int and required_space in FORECAST_CHARGES,
             'not the charge of a forecast commit or reveal')
    return required_space


def assess_forecast_charge(*, epoch_index, stored_usage, max_space, required_space):
    """Dispatch arithmetic for one forecast charge. Arithmetic only."""
    return {'quota_rule': QUOTA_RULE,
            **assess_quota(epoch_index=epoch_index, stored_usage=stored_usage, max_space=max_space,
                           required_space=require_forecast_charge(required_space))}


def forecast_commitment_quota(substrate, *, mining_netuid, hotkey, required_space, read=None):
    """The ``chain.forecast_commitment_quota`` hook of the forecast miner.

    Checks that the integer is a forecast field charge, then makes the same
    read-only finalized quota read as a report (``read_commitment_quota``) and
    returns its public receipt with the rule name added. No wallet, nonce or
    transaction. The report allowlist is not consulted.
    """
    require_forecast_charge(required_space)
    if read is None:
        from .commitment_quota import read_commitment_quota as read
    receipt = read(substrate, mining_netuid=mining_netuid, hotkey=hotkey, required_space=required_space)
    _require(type(receipt) is dict and receipt.get('required_space') == required_space
             and type(receipt.get('allowed')) is bool, 'quota receipt does not answer the forecast charge')
    return {**receipt, 'quota_rule': QUOTA_RULE}


def assess_forecast_quota(*, epoch_index, stored_usage, max_space, payload):
    """The existing dispatch arithmetic, charged for one classified field."""
    return {'kind': payload_kind(payload),
            **assess_quota(epoch_index=epoch_index, stored_usage=stored_usage, max_space=max_space,
                           required_space=required_space(payload))}
