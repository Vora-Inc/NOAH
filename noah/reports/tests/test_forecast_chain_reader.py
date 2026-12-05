"""Read-only roll-baseline storage decoding. Recorded and scripted payloads; no network."""
import json
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import pytest

from noah.reports import forecast_chain_reader as reader
from noah.reports.forecast_archive import (
    ArchiveIncomplete, ArchiveReader, ArchiveUnavailable, SubstrateArchiveSource,
)
from noah.reports.forecast_baselines import BURN_SCALE, ONE, roll_forward

RECORDED = json.loads((Path(__file__).parent / "fixtures/forecast_storage_layout_483.json").read_text())
LAYOUT = RECORDED["layout"]
BLOCK = "0x" + "ab" * 32
READS = {"state_getKeysPaged", "state_queryStorageAt", "state_call"}


def u(value, width):
    return "0x" + value.to_bytes(width, "little").hex()


class Node:
    """A scripted archive node: storage at one block plus the price call."""

    def __init__(self, subnets, *, rank=48, exponent=3 * 2**64, removed=()):
        self.storage, self.price, self.log = {}, {}, []
        if rank is not None:
            self.storage[reader.storage_key("EmissionBarRank")] = u(rank, 2)
        if exponent is not None:
            self.storage[reader.storage_key("EmissionGateExponent")] = u(exponent, 16)
        self.storage[reader.storage_key("NetworksAdded", 0)] = "0x01"
        self.price[0] = u(ONE, 8)
        for netuid, row in subnets.items():
            self.storage[reader.storage_key("NetworksAdded", netuid)] = "0x01"
            self.price[netuid] = u(row["spot"], 8)
            if row.get("burn") is not None:
                self.storage[reader.storage_key("MinerBurned", netuid)] = u(row["burn"], 16)
            if row.get("enabled") is not None:
                self.storage[reader.storage_key("SubnetEmissionEnabled", netuid)] = "0x01" if row["enabled"] else "0x00"
        for netuid in removed:
            self.storage[reader.storage_key("NetworksAdded", netuid)] = "0x00"
            self.price[netuid] = u(0, 8)
        self.tamper = lambda method, params, result: result

    def __call__(self, method, params):
        self.log.append((method, params))
        assert params[-1] == BLOCK, "every read names the block"
        if method == "state_getKeysPaged":
            prefix, count, start, _ = params
            keys = sorted(key for key in self.storage if key.startswith(prefix))
            if start is not None:
                keys = [key for key in keys if key > start]
            result = keys[:count]
        elif method == "state_queryStorageAt":
            keys, _ = params
            result = [{"block": BLOCK, "changes": [[key, self.storage.get(key)] for key in keys]}]
        elif method == "state_call":
            name, argument, _ = params
            assert name == "SwapRuntimeApi_current_alpha_price"
            result = self.price[int.from_bytes(bytes.fromhex(argument[2:]), "little")]
        else:
            raise AssertionError(f"unexpected method {method}")
        return self.tamper(method, params, result)


SUBNETS = {
    1: {"spot": 40_000_000, "burn": BURN_SCALE // 4, "enabled": True},
    2: {"spot": 2 * ONE, "burn": None, "enabled": None},            # price above 1.0, defaults elsewhere
    3: {"spot": 9_000_000, "burn": 0, "enabled": False},
    7: {"spot": 1_500_000, "burn": BURN_SCALE, "enabled": True},     # fully burned
    300: {"spot": 77, "burn": 5, "enabled": True},
}


def read(node, layout=LAYOUT):
    return reader.read_baseline_snapshot(node, BLOCK, layout)


def test_recorded_layout_is_the_runtime_483_metadata():
    assert RECORDED["provenance"]["runtime_spec_version"] == 483
    assert LAYOUT["EmissionBarRank"]["fallback"] == "0x2000"                                   # 32
    assert LAYOUT["EmissionGateExponent"]["fallback"] == "0x" + "00" * 8 + "03" + "00" * 7      # 3.0 as U64F64
    assert LAYOUT["MinerBurned"] == {"modifier": "Default", "hashers": ["Identity"], "fallback": "0x" + "00" * 16}
    assert LAYOUT["SubnetEmissionEnabled"]["fallback"] == "0x01"
    assert reader.check_layout(LAYOUT)["NetworksAdded"] == b"\x00"


def test_storage_keys_use_the_known_twox_prefixes_and_identity_subnet_keys():
    assert reader.twox128(b"System").hex() == "26aa394eea5630e07c48ae0c9558cef7"
    assert reader.twox128(b"SubtensorModule").hex() == "658faa385070e074c85bf6b568cf0555"
    plain = reader.storage_key("EmissionBarRank")
    assert plain == "0x658faa385070e074c85bf6b568cf0555" + reader.twox128(b"EmissionBarRank").hex()
    assert reader.storage_key("MinerBurned", 258) == (
        "0x658faa385070e074c85bf6b568cf0555" + reader.twox128(b"MinerBurned").hex() + "0201")
    with pytest.raises(ArchiveIncomplete):
        reader.storage_key("MinerBurned", 65536)
    with pytest.raises(ArchiveIncomplete):
        reader.storage_key("EmissionBarRank", 1)


def test_xxh64_matches_the_reference_library_when_it_is_installed():
    xxhash = pytest.importorskip("xxhash")
    for length in (0, 1, 3, 4, 7, 8, 15, 16, 31, 32, 33, 63, 64, 100):
        data = bytes((index * 37 + length) % 256 for index in range(length))
        for seed in (0, 1):
            assert reader.xxh64(data, seed) == xxhash.xxh64(data, seed=seed).intdigest()


def test_snapshot_decodes_stored_values_and_runtime_defaults():
    node = Node(SUBNETS, removed=(9,))
    snapshot = read(node)
    assert snapshot["rank"] == 48 and snapshot["exponent"] == 3
    assert snapshot["subnets"] == {
        1: {"spot": 40_000_000, "burn": BURN_SCALE // 4, "enabled": True},
        2: {"spot": 2 * ONE, "burn": 0, "enabled": True},
        3: {"spot": 9_000_000, "burn": 0, "enabled": False},
        7: {"spot": 1_500_000, "burn": BURN_SCALE, "enabled": True},
        300: {"spot": 77, "burn": 5, "enabled": True},
    }
    assert 0 not in snapshot["subnets"] and 9 not in snapshot["subnets"]      # root and a removed subnet
    assert {method for method, _ in node.log} == READS                        # state reads only


def test_absent_gate_values_take_the_recorded_runtime_defaults():
    snapshot = read(Node(SUBNETS, rank=None, exponent=None))
    assert (snapshot["rank"], snapshot["exponent"]) == (32, 3)


def test_snapshot_feeds_the_locked_roll_forward_math_unchanged():
    snapshot = read(Node(SUBNETS))
    eligible = {1, 2, 3, 7}
    rows = {netuid: {**row, "eligible": netuid in eligible} for netuid, row in snapshot["subnets"].items()}
    rolled = roll_forward(rows, snapshot["rank"], snapshot["exponent"])
    assert rolled.available and set(rolled.ppm) == eligible
    # Hand calculation of the same steps: clamp, share, burn, gate (rank past the
    # list uses the smallest positive weight), zero the disabled subnet.
    price = {1: 40_000_000, 2: ONE, 3: 9_000_000, 7: 1_500_000}
    total = sum(price.values())
    weight = {1: Fraction(price[1], total) * Fraction(3, 4), 2: Fraction(price[2], total),
              3: Fraction(price[3], total), 7: Fraction(0)}
    scale = sum(weight.values())
    weight = {netuid: value / scale for netuid, value in weight.items()}
    theta = min(value for value in weight.values() if value > 0)
    gated = {netuid: (value**4 / (value**3 + theta**3) if value > 0 else Fraction(0)) for netuid, value in weight.items()}
    scale = sum(gated.values())
    gated = {netuid: value / scale for netuid, value in gated.items()}
    live = gated[1] + gated[2] + gated[7]
    expected = {netuid: (0 if netuid == 3 else int(1_000_000 * gated[netuid] / live)) for netuid in eligible}
    assert rolled.ppm == expected
    assert rolled.ppm[3] == 0 and rolled.ppm[7] == 0 and sum(rolled.ppm.values()) <= 1_000_000


@pytest.mark.parametrize("rank, exponent, text", [
    (48, 3 * 2**64 + 2**63, f"{3 * 2**64 + 2**63}/2^64"),     # 3.5
    (48, 1, "1/2^64"),
])
def test_fractional_exponent_is_passed_as_text_and_makes_the_roll_unavailable(rank, exponent, text):
    snapshot = read(Node(SUBNETS, rank=rank, exponent=exponent))
    assert snapshot["exponent"] == text
    rows = {netuid: {**row, "eligible": True} for netuid, row in snapshot["subnets"].items()}
    assert roll_forward(rows, snapshot["rank"], snapshot["exponent"]).reason == "non_integer_gate"


def test_rank_zero_quantile_mode_makes_the_roll_unavailable_not_void():
    snapshot = read(Node(SUBNETS, rank=0))
    rows = {netuid: {**row, "eligible": True} for netuid, row in snapshot["subnets"].items()}
    assert snapshot["rank"] == 0 and not roll_forward(rows, 0, snapshot["exponent"]).available


def test_subnet_list_is_paged_and_complete():
    many = {netuid: {"spot": netuid, "burn": None, "enabled": None} for netuid in range(1, 601)}
    node = Node(many)
    snapshot = read(node)
    assert sorted(snapshot["subnets"]) == list(range(1, 601))
    pages = [params for method, params in node.log if method == "state_getKeysPaged"]
    assert len(pages) == 3 and pages[0][2] is None and pages[1][2] is not None
    batches = [params[0] for method, params in node.log if method == "state_queryStorageAt"]
    assert all(len(keys) <= reader.PAGE for keys in batches) and sum(map(len, batches)) == 2 + 3 * 601


def drop_one(method, params, result):
    if method == "state_queryStorageAt":
        result[0]["changes"].pop()
    return result


def repeat_one(method, params, result):
    if method == "state_queryStorageAt":
        result[0]["changes"][-1] = result[0]["changes"][0]
    return result


def stray_key(method, params, result):
    if method == "state_queryStorageAt":
        result[0]["changes"][-1] = ["0x" + "00" * 34, None]
    return result


def other_block(method, params, result):
    if method == "state_queryStorageAt":
        result[0]["block"] = "0x" + "cd" * 32
    return result


def value_of(item, netuid, value):
    def change(method, params, result):
        if method == "state_queryStorageAt":
            key = reader.storage_key(item, netuid)
            result[0]["changes"] = [[k, value if k == key else v] for k, v in result[0]["changes"]]
        return result
    return change


def price_as(value):
    return lambda method, params, result: value if method == "state_call" else result


def keys_as(change):
    return lambda method, params, result: change(result) if method == "state_getKeysPaged" else result


@pytest.mark.parametrize("tamper", [
    drop_one, repeat_one, stray_key, other_block,
    value_of("MinerBurned", 1, "0x" + "00" * 8),                 # a u64, not a U96F32
    value_of("MinerBurned", 1, "0x" + "00" * 17),
    value_of("MinerBurned", 1, "0xZZ"),
    value_of("MinerBurned", 1, 7),
    value_of("SubnetEmissionEnabled", 1, "0x02"),
    value_of("SubnetEmissionEnabled", 1, "0x0100"),
    value_of("NetworksAdded", 1, "0x05"),
    value_of("EmissionBarRank", None, "0x30"),
    value_of("EmissionGateExponent", None, "0x" + "00" * 8),
    price_as(None), price_as("0x"), price_as("0x" + "00" * 16), price_as(1_000), price_as("0x" + "0G" * 8),
    keys_as(lambda keys: keys + [keys[0]]),
    keys_as(lambda keys: [keys[0][:-2]] + keys[1:]),
    keys_as(lambda keys: ["0x" + "11" * 34] + keys[1:]),
    keys_as(lambda keys: None),
    keys_as(lambda keys: []),
    lambda method, params, result: None if method == "state_queryStorageAt" else result,
    lambda method, params, result: result * 2 if method == "state_queryStorageAt" else result,
], ids=lambda value: getattr(value, "__name__", "tamper"))
def test_any_missing_or_malformed_read_is_refused_never_guessed(tamper):
    node = Node(SUBNETS)
    node.tamper = tamper
    with pytest.raises(ArchiveIncomplete):
        read(node)


@pytest.mark.parametrize("change", [
    lambda layout: layout.pop("MinerBurned"),
    lambda layout: layout.update(Extra=layout["MinerBurned"]),
    lambda layout: layout["MinerBurned"].update(modifier="Optional"),
    lambda layout: layout["MinerBurned"].update(hashers=["Twox64Concat"]),
    lambda layout: layout["MinerBurned"].update(hashers=["Identity", "Identity"]),
    lambda layout: layout["EmissionBarRank"].update(hashers=["Identity"]),
    lambda layout: layout["MinerBurned"].update(fallback="0x00"),
    lambda layout: layout["EmissionGateExponent"].update(fallback="0x0000000000000000"),
    lambda layout: layout["SubnetEmissionEnabled"].update(fallback=None),
    lambda layout: layout["NetworksAdded"].pop("fallback"),
])
def test_an_unexpected_storage_layout_is_refused(change):
    layout = json.loads(json.dumps(LAYOUT))
    change(layout)
    with pytest.raises(ArchiveIncomplete):
        read(Node(SUBNETS), layout)


def test_bad_block_hash_and_empty_chain_are_refused():
    with pytest.raises(ArchiveIncomplete):
        reader.read_baseline_snapshot(Node(SUBNETS), "ab" * 32, LAYOUT)
    with pytest.raises(ArchiveIncomplete):
        read(Node({}))


class Metadata:
    """What the SDK returns for one storage entry (the fields the reader uses)."""

    def __init__(self, row, *, as_bytes=False):
        default = bytes.fromhex(row["fallback"][2:]) if as_bytes else row["fallback"]
        self.value = {"modifier": row["modifier"]}
        self.value_object = {"default": SimpleNamespace(value_object=default)}
        self._hashers = row["hashers"]

    def get_param_hashers(self):
        return self._hashers


class Substrate:
    """A scripted SDK session. Only ``rpc_request`` and the metadata lookup exist."""

    def __init__(self, node, *, as_bytes=False, missing=None, head=500):
        self.node, self.as_bytes, self.missing, self.head, self.metadata_at = node, as_bytes, missing, head, []

    def rpc_request(self, method, params):
        if method == "chain_getBlockHash":
            return {"result": BLOCK if params == [400] else "0x" + "00" * 32}
        return {"result": self.node(method, params)}

    def get_metadata_storage_function(self, pallet, name, block_hash=None):
        assert pallet == "SubtensorModule"
        self.metadata_at.append(block_hash)
        return None if name == self.missing else Metadata(LAYOUT[name], as_bytes=self.as_bytes)


@pytest.mark.parametrize("as_bytes", [False, True])
def test_layout_is_read_from_the_block_metadata(as_bytes):
    substrate = Substrate(Node(SUBNETS), as_bytes=as_bytes)
    assert reader.sdk_layout(substrate, BLOCK) == LAYOUT
    assert set(substrate.metadata_at) == {BLOCK}


def test_an_undeclared_or_unreadable_item_is_refused():
    with pytest.raises(ArchiveIncomplete):
        reader.sdk_layout(Substrate(Node(SUBNETS), missing="EmissionBarRank"), BLOCK)
    with pytest.raises(ArchiveIncomplete):
        reader.sdk_layout(SimpleNamespace(get_metadata_storage_function=lambda *a, **k: object()), BLOCK)


def test_live_source_reads_the_snapshot_through_the_archive_reader():
    node = Node(SUBNETS)
    source = SubstrateArchiveSource(Substrate(node), mining_netuid=82)
    source.finalized_head = lambda: 500
    snapshot = ArchiveReader(source).baseline_snapshot(400)
    assert snapshot == read(Node(SUBNETS))
    assert {method for method, _ in node.log} == READS


def test_live_source_failure_is_incomplete_and_a_node_error_is_retried():
    node = Node(SUBNETS)
    node.tamper = value_of("MinerBurned", 1, "0x00")
    source = SubstrateArchiveSource(Substrate(node), mining_netuid=82)
    source.finalized_head = lambda: 500
    with pytest.raises(ArchiveIncomplete):
        ArchiveReader(source).baseline_snapshot(400)

    class Busy(Substrate):
        calls = 0

        def rpc_request(self, method, params):
            if method == "state_queryStorageAt":
                Busy.calls += 1
                if Busy.calls == 1:
                    return {"error": {"code": -32000}}
            return super().rpc_request(method, params)

    source = SubstrateArchiveSource(Busy(Node(SUBNETS)), mining_netuid=82)
    source.finalized_head = lambda: 500
    archive = ArchiveReader(source)
    assert archive.baseline_snapshot(400)["rank"] == 48 and archive.retried == 1
    with pytest.raises(ArchiveUnavailable):
        SubstrateArchiveSource(SimpleNamespace(rpc_request=lambda method, params: {"error": {"code": 1}}),
                               mining_netuid=82)._rpc("state_call", ["x", "0x", BLOCK])


def test_reader_module_cannot_sign_or_submit():
    source = Path(reader.__file__).read_text()
    for word in ("submit_extrinsic", "create_signed_extrinsic", "Keypair", "author_submit", "sign("):
        assert word not in source
