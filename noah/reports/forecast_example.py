"""Shipped reference forecast: the carry baseline, and nothing else.

Carry repeats the origin-block truth. The daily hurdle is the minimum of the
carry error and the roll-forward error, so a miner who submits this file
matches the carry error and earns zero edge. Zero edge is zero forecast
points. Copying this generator cannot earn a forecast bonus.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from .forecast_baselines import carry_baseline
from .forecast_round import MAX_SUBNETS, validate_round

INPUT_SCHEMA = "noah.forecast.miner-input.v1"


def carry_prediction(origin_ppm, netuids) -> dict[int, int]:
    """Origin truth shares for ``netuids``, in that order.

    More than 160 subnets fails closed. The result is exactly the carry
    baseline on those subnets.
    """
    if isinstance(netuids, (str, bytes)) or not isinstance(netuids, (list, tuple)):
        raise ValueError("subnet list")
    if len(netuids) > MAX_SUBNETS:
        raise ValueError("more than 160 subnets fails closed")
    carry = carry_baseline(origin_ppm)
    if list(netuids) != sorted(set(netuids)):
        raise ValueError("subnet list must be strictly increasing")
    if any(netuid not in carry for netuid in netuids):
        raise ValueError("origin ppm does not cover the eligible list")
    return {netuid: carry[netuid] for netuid in netuids}


def example_input(round_document, origin_ppm) -> dict:
    """Miner input whose prediction is the carry baseline only."""
    if isinstance(round_document, dict):
        netuids = round_document.get("eligible_netuids")
        if isinstance(netuids, list) and len(netuids) > MAX_SUBNETS:
            raise ValueError("more than 160 subnets fails closed")
    validate_round(round_document)
    netuids = round_document["eligible_netuids"]
    prediction = carry_prediction(origin_ppm, netuids)
    covered = {netuid: carry_baseline(origin_ppm)[netuid] for netuid in netuids}
    if prediction != covered:
        raise ValueError("example forecast must be the carry baseline")
    return {
        "schema": INPUT_SCHEMA,
        "round": round_document,
        "origin_ppm": {str(netuid): covered[netuid] for netuid in netuids},
        "prediction_ppm": {str(netuid): prediction[netuid] for netuid in netuids},
    }


def write_example_forecast(path, round_document, origin_ppm) -> dict:
    """Write the carry-only input. The file mode is private to the owner."""
    document = example_input(round_document, origin_ppm)
    target = Path(path)
    target.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n")
    os.chmod(target, 0o600)
    return document
