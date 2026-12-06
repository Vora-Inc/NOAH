"""Build an unsigned round from two independently checked finalized readers."""

from datetime import datetime, timezone
from urllib.parse import urlsplit

from .adjudication_contract import fields, require
from .assignments import snapshot_target_ms, validate_template
from .backing.sdk_client import live_sdk
from .forecast_chain_reader import read_registered_subnets, sdk_layout
from .forecast_round import REVEAL_WINDOW_BLOCKS
from .forecast_round_doc import build_round
from .schedule import _Reader


def _round_from_reader(connection, template, day, target_ms):
    reader = _Reader(connection)
    evidence = reader.boundary(template, target_ms)
    snapshot, finalized = evidence["snapshot"], evidence["finalized"]
    require(datetime.fromtimestamp(finalized["timestamp_ms"] / 1000, timezone.utc).date().isoformat() == day,
            "forecast round is not in the current finalized UTC day")
    require(finalized["block_number"] < snapshot["block_number"] + REVEAL_WINDOW_BLOCKS,
            "forecast round commit window has closed")
    pin = "0x" + snapshot["block_hash"]
    subnets = read_registered_subnets(reader.rpc, pin, sdk_layout(connection, pin))
    return build_round(genesis_hash=template["genesis_hash"], mining_netuid=template["mining_netuid"],
                       round_date=day, subnet_netuids=subnets, block_number=snapshot["block_number"],
                       block_hash=snapshot["block_hash"], block_timestamp_ms=snapshot["timestamp_ms"])


def build(invocation, *, connect=live_sdk):
    fields(invocation, "template day endpoints", "forecast round invocation")
    template, day, endpoints = (invocation[key] for key in ("template", "day", "endpoints"))
    validate_template(template)
    target = snapshot_target_ms(template, day)
    require(type(endpoints) is list and len(endpoints) == 2
            and all(type(endpoint) is str and urlsplit(endpoint).scheme in ("http", "https", "ws", "wss")
                    and urlsplit(endpoint).hostname for endpoint in endpoints)
            and len({(urlsplit(endpoint).hostname, urlsplit(endpoint).port or
                      (443 if urlsplit(endpoint).scheme in ("https", "wss") else 80))
                     for endpoint in endpoints}) == 2,
            "forecast round requires distinct reader addresses")
    rounds = []
    for endpoint in endpoints:
        connection = connect(endpoint, auto_discover=False)
        try:
            rounds.append(_round_from_reader(connection, template, day, target))
        finally:
            connection.close()
    require(rounds[0] == rounds[1], "forecast snapshot or eligible subnets differ between readers")
    return rounds[0]
