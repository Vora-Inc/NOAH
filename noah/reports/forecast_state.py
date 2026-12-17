"""The on-disk layout of ``forecast-state/`` and the one check for each member.

Everything the forecast lane keeps lives under ``<record dir>/forecast-state/``:

``documents/<YYYY-MM-DD>.json``
    One verified round publication per round date
    (``noah.forecast.round-publication.v1``). Written once.
``rounds/<YYYY-MM-DD>.json``
    One resolved or void round record per round date
    (``noah.forecast.resolved-round/1``). Written once.
``daily-commits/<YYYY-MM-DD>.json``
    Policy /8: one daily forecast commit record per round date
    (``noah.forecast.daily-commits/1``, see ``forecast_daily``). Written once.
``work/``
    Rebuildable scratch: the resumable read cache and the last cycle status.
    Never evidence. A backup leaves it out and a restore recreates it empty.

``validate_member`` is the single authority on whether a file belongs in the
durable part. Backup, restore and the validator's own cycle all call it, so a
file that one of them accepts is a file all of them accept. It checks shape,
canonical bytes and that the name matches the content. It does not check the
publication signature: that needs the configured public key and is done by
``forecast_cycle`` when a document is first accepted.

No chain read, no key.
"""

from __future__ import annotations

import json
import re

from .forecast_collector import (
    MAX_RECORD_BYTES, STATE_DIRECTORY, ForecastStateRefused, encoded_record, validate_record,
)
from .forecast_round_doc import ForecastRoundRefused, publication_shape

DOCUMENTS = f"{STATE_DIRECTORY}/documents"
ROUNDS = f"{STATE_DIRECTORY}/rounds"
DAILY = f"{STATE_DIRECTORY}/daily-commits"
WORK = f"{STATE_DIRECTORY}/work"
DURABLE_DIRECTORIES = (STATE_DIRECTORY, DOCUMENTS, ROUNDS, DAILY)
MEMBER = re.compile(
    rf"{STATE_DIRECTORY}/(documents|rounds|daily-commits)/([0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}})\.json\Z")
MAX_DOCUMENT_BYTES = 64 * 1024


def is_work(name: str) -> bool:
    """True for the scratch directory and anything inside it."""
    return name == WORK or name.startswith(WORK + "/")


def is_member(name: str) -> bool:
    return MEMBER.fullmatch(name) is not None


def canonical(value) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def _refuse(condition, message):
    if not condition:
        raise ForecastStateRefused("forecast state: " + message)


def validate_member(name: str, data: bytes) -> dict:
    """Parse and check one durable file. Returns the decoded content."""
    match = MEMBER.fullmatch(name) if type(name) is str else None
    _refuse(match is not None, "unknown forecast-state member")
    kind, round_date = match.groups()
    from .forecast_daily import MAX_DAILY_BYTES, encoded as daily_encoded, validate_daily

    limit = (MAX_RECORD_BYTES if kind == "rounds" else MAX_DAILY_BYTES if kind == "daily-commits"
             else MAX_DOCUMENT_BYTES)
    _refuse(type(data) is bytes and 0 < len(data) <= limit, "forecast-state member size")
    try:
        value = json.loads(data)
    except (ValueError, RecursionError):
        raise ForecastStateRefused("forecast state: member is not JSON") from None
    if kind == "daily-commits":
        validate_daily(value)
        _refuse(daily_encoded(value) == data, "daily commit record is not canonical")
        _refuse(value["round_date"] == round_date, "member is filed under another date")
        return value
    if kind == "rounds":
        validate_record(value)
        _refuse(encoded_record(value) == data, "round record is not canonical")
        document = value["round"]
    else:
        try:
            document = publication_shape(value)
        except ForecastRoundRefused as error:
            raise ForecastStateRefused(f"forecast state: {error}") from None
        _refuse(canonical(value) == data, "round publication is not canonical")
    _refuse(document["round_date"] == round_date, "member is filed under another date")
    return value
