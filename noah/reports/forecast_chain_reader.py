"""Read-only decoding of the roll-baseline inputs at one block (S0 B4).

The baseline snapshot retains these inputs at the snapshot block.
The corrected roll uses spot, enabled, rank and exponent; burn is retained
for snapshot compatibility and is ignored by ``forecast_baselines.roll_forward``:

``spot``
    Each subnet's spot price in rao per alpha (1.0 = 1,000,000,000). Read with
    the chain's own price call, ``SwapRuntimeApi_current_alpha_price``, the same
    call the reviewed EMA reader uses. Price is not re-derived from pool
    reserves here.
``burn``
    ``SubtensorModule.MinerBurned[netuid]``, a ``U96F32``: the raw 128-bit
    value, whose unit is 2**32 (``forecast_baselines.BURN_SCALE``).
``enabled``
    ``SubtensorModule.SubnetEmissionEnabled[netuid]``.
``rank``
    ``SubtensorModule.EmissionBarRank``, a ``u16``. Zero means the chain is in
    quantile mode; the roll baseline is then unavailable (carry alone).
``exponent``
    ``SubtensorModule.EmissionGateExponent``, a ``U64F64``. A whole number is
    returned as an ``int``. Anything else is returned as a ``"bits/2^64"``
    string, which the baseline treats as an unsupported gate (carry alone).

The subnet set is every netuid whose ``NetworksAdded`` value is true, root
excluded.

Everything is a state read at one explicit block hash: ``state_getKeysPaged``,
``state_queryStorageAt`` and ``state_call``. Nothing is signed or submitted and
no key is held.

Fail closed. An absent stored value takes the runtime's own declared default
(read from that block's metadata, never assumed). A missing answer, a
repeated or unrequested key, a wrong width, a boolean that is not 0 or 1, an
unexpected storage layout, or a subnet list that does not page cleanly raises
``ArchiveIncomplete``. The collector turns that into a void round. No value is
guessed.
"""

from __future__ import annotations

import re

from .forecast_archive import ArchiveIncomplete

PALLET = "SubtensorModule"
PRICE_CALL = "SwapRuntimeApi_current_alpha_price"
# name -> (kind, value width in bytes)
ITEMS = {
    "NetworksAdded": ("map", 1),
    "MinerBurned": ("map", 16),
    "SubnetEmissionEnabled": ("map", 1),
    "EmissionBarRank": ("plain", 2),
    "EmissionGateExponent": ("plain", 16),
}
PAGE = 256
MAX_SUBNET_KEYS = 4096
EXPONENT_ONE = 2**64
_HASH = re.compile(r"0x[0-9a-f]{64}\Z")
_HEX = re.compile(r"0x(?:[0-9a-f]{2})*\Z")
_MASK = 2**64 - 1
_P1, _P2, _P3, _P4, _P5 = (11400714785074694791, 14029467366897019727, 1609587929392839161,
                           9650029242287828579, 2870177450012600261)


def _require(condition, message):
    if not condition:
        raise ArchiveIncomplete("forecast baseline read: " + message)


def _rotl(value, count):
    return ((value << count) | (value >> (64 - count))) & _MASK


def _round(accumulator, lane):
    return (_rotl((accumulator + lane * _P2) & _MASK, 31) * _P1) & _MASK


def xxh64(data: bytes, seed: int) -> int:
    """XXH64. Pure Python so the key derivation needs no extra package."""
    length, offset = len(data), 0
    if length >= 32:
        v1, v2, v3, v4 = (seed + _P1 + _P2) & _MASK, (seed + _P2) & _MASK, seed, (seed - _P1) & _MASK
        while offset + 32 <= length:
            v1 = _round(v1, int.from_bytes(data[offset:offset + 8], "little"))
            v2 = _round(v2, int.from_bytes(data[offset + 8:offset + 16], "little"))
            v3 = _round(v3, int.from_bytes(data[offset + 16:offset + 24], "little"))
            v4 = _round(v4, int.from_bytes(data[offset + 24:offset + 32], "little"))
            offset += 32
        result = (_rotl(v1, 1) + _rotl(v2, 7) + _rotl(v3, 12) + _rotl(v4, 18)) & _MASK
        for lane in (v1, v2, v3, v4):
            result = ((result ^ _round(0, lane)) * _P1 + _P4) & _MASK
    else:
        result = (seed + _P5) & _MASK
    result = (result + length) & _MASK
    while offset + 8 <= length:
        result = (_rotl(result ^ _round(0, int.from_bytes(data[offset:offset + 8], "little")), 27) * _P1 + _P4) & _MASK
        offset += 8
    if offset + 4 <= length:
        result = (_rotl(result ^ (int.from_bytes(data[offset:offset + 4], "little") * _P1 & _MASK), 23) * _P2 + _P3) & _MASK
        offset += 4
    while offset < length:
        result = (_rotl(result ^ (data[offset] * _P5 & _MASK), 11) * _P1) & _MASK
        offset += 1
    result ^= result >> 33
    result = (result * _P2) & _MASK
    result ^= result >> 29
    result = (result * _P3) & _MASK
    return result ^ (result >> 32)


def twox128(data: bytes) -> bytes:
    return xxh64(data, 0).to_bytes(8, "little") + xxh64(data, 1).to_bytes(8, "little")


def storage_key(item: str, netuid: int | None = None) -> str:
    """Hex key of a plain value, or of one ``Identity``-hashed ``netuid`` entry."""
    kind = ITEMS[item][0]
    key = twox128(PALLET.encode()) + twox128(item.encode())
    if kind == "map" and netuid is not None:
        _require(type(netuid) is int and 0 <= netuid <= 65535, "subnet id")
        key += netuid.to_bytes(2, "little")
    else:
        _require(netuid is None, "plain value takes no subnet id")
    return "0x" + key.hex()


def _raw(value, width, label):
    _require(type(value) is str and _HEX.fullmatch(value) is not None and len(value) == 2 + 2 * width,
             f"{label} width")
    return bytes.fromhex(value[2:])


def check_layout(layout) -> dict:
    """The runtime's declared shape and default for every item, or a refusal."""
    _require(type(layout) is dict and set(layout) == set(ITEMS), "storage layout items")
    checked = {}
    for name, (kind, width) in ITEMS.items():
        row = layout[name]
        _require(type(row) is dict and set(row) == {"modifier", "hashers", "fallback"}, f"{name} layout")
        _require(row["modifier"] == "Default", f"{name} is not a defaulted value")
        _require(row["hashers"] == (["Identity"] if kind == "map" else None), f"{name} key layout")
        checked[name] = _raw(row["fallback"], width, f"{name} default")
    return checked


def sdk_layout(substrate, block_hash) -> dict:
    """Layout from an SDK session's metadata at ``block_hash``. Read-only."""
    layout = {}
    for name, (kind, _width) in ITEMS.items():
        try:
            item = substrate.get_metadata_storage_function(PALLET, name, block_hash=block_hash)
            _require(item is not None, f"{name} is not declared by this runtime")
            default = item.value_object["default"].value_object
            if not isinstance(default, str):
                default = "0x" + bytes(default).hex()
            layout[name] = {"modifier": item.value["modifier"],
                            "hashers": list(item.get_param_hashers()) if kind == "map" else None,
                            "fallback": default.lower()}
        except ArchiveIncomplete:
            raise
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            raise ArchiveIncomplete(
                f"forecast baseline read: {name} metadata is unreadable ({type(error).__name__})") from None
    return layout


def _subnet_ids(rpc, block_hash) -> list[int]:
    prefix = storage_key("NetworksAdded")
    seen, start = [], None
    while True:
        page = rpc("state_getKeysPaged", [prefix, PAGE, start, block_hash])
        _require(type(page) is list and len(page) <= PAGE, "subnet key page")
        for key in page:
            _require(type(key) is str and _HEX.fullmatch(key) is not None and key.startswith(prefix)
                     and len(key) == len(prefix) + 4, "subnet key")
            seen.append(key)
        _require(len(seen) <= MAX_SUBNET_KEYS, "too many subnet keys")
        if len(page) < PAGE:
            break
        start = page[-1]
    _require(len(set(seen)) == len(seen), "repeated subnet key")
    return sorted(int.from_bytes(bytes.fromhex(key[-4:]), "little") for key in seen)


def _values(rpc, block_hash, keys) -> dict:
    _require(len(set(keys)) == len(keys), "repeated storage key")
    values = {}
    for offset in range(0, len(keys), PAGE):
        chunk = keys[offset:offset + PAGE]
        answer = rpc("state_queryStorageAt", [chunk, block_hash])
        _require(type(answer) is list and len(answer) == 1 and type(answer[0]) is dict
                 and answer[0].get("block") == block_hash and type(answer[0].get("changes")) is list,
                 "storage answer shape")
        wanted = set(chunk)
        for row in answer[0]["changes"]:
            _require(isinstance(row, (list, tuple)) and len(row) == 2, "storage answer row")
            key, value = row
            _require(type(key) is str and key in wanted and key not in values, "unrequested or repeated storage key")
            _require(value is None or type(value) is str, "storage value")
            values[key] = value
        _require(wanted <= set(values), "storage answer is missing a key")
    return values


def _flag(raw, label):
    _require(raw in (b"\x00", b"\x01"), f"{label} is not a boolean")
    return raw == b"\x01"


def read_registered_subnets(rpc, block_hash, layout):
    """Read the registered subnet set without fetching prices or emissions."""
    defaults = check_layout(layout)
    listed = _subnet_ids(rpc, block_hash)
    keys = {netuid: storage_key("NetworksAdded", netuid) for netuid in listed}
    if not keys:
        raise ArchiveIncomplete("forecast subnet read: empty storage map")
    values = _values(rpc, block_hash, list(keys.values()))
    return [netuid for netuid, key in keys.items()
            if _flag(defaults["NetworksAdded"] if values[key] is None
                     else _raw(values[key], 1, "NetworksAdded"), "NetworksAdded")]


def read_baseline_snapshot(rpc, block_hash, layout) -> dict:
    """``{"subnets": {netuid: {spot, burn, enabled}}, "rank": int, "exponent": int | str}``.

    ``rpc(method, params)`` returns the JSON-RPC result. Every call names
    ``block_hash``.
    """
    _require(type(block_hash) is str and _HASH.fullmatch(block_hash) is not None, "block hash")
    defaults = check_layout(layout)

    def stored(values, item, netuid=None):
        value = values[storage_key(item, netuid)]
        if value is None:
            return defaults[item]
        return _raw(value, ITEMS[item][1], item)

    listed = _subnet_ids(rpc, block_hash)
    keys = [storage_key("EmissionBarRank"), storage_key("EmissionGateExponent")]
    keys += [storage_key(item, netuid) for netuid in listed
             for item in ("NetworksAdded", "MinerBurned", "SubnetEmissionEnabled")]
    values = _values(rpc, block_hash, keys)

    rank = int.from_bytes(stored(values, "EmissionBarRank"), "little")
    bits = int.from_bytes(stored(values, "EmissionGateExponent"), "little")
    exponent = bits // EXPONENT_ONE if bits % EXPONENT_ONE == 0 else f"{bits}/2^64"

    subnets = {}
    for netuid in listed:
        if netuid == 0 or not _flag(stored(values, "NetworksAdded", netuid), "NetworksAdded"):
            continue
        price = rpc("state_call", [PRICE_CALL, "0x" + netuid.to_bytes(2, "little").hex(), block_hash])
        subnets[netuid] = {
            "spot": int.from_bytes(_raw(price, 8, "spot price"), "little"),
            "burn": int.from_bytes(stored(values, "MinerBurned", netuid), "little"),
            "enabled": _flag(stored(values, "SubnetEmissionEnabled", netuid), "SubnetEmissionEnabled"),
        }
    _require(subnets, "no subnet is listed at this block")
    return {"subnets": subnets, "rank": rank, "exponent": exponent}
