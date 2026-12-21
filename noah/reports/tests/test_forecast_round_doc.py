"""Round document builder, the 160-subnet fail-closed rule, and the signed envelope."""

import copy

import pytest

from noah.reports import forecast_round_doc as doc
from noah.reports.forecast_round import HORIZON_BLOCKS, REVEAL_WINDOW_BLOCKS, round_id
from noah.reports.tests import forecast_chain_fixture as f

KEY = "ab" * 32


def test_builder_orders_the_eligible_list_and_fills_versions_and_bounds():
    built = f.document(0, subnets=[12, 0, 82, 3, 1, 7])
    assert built["eligible_netuids"] == [1, 3, 7, 12]            # root, 82 and the mining subnet removed
    assert built["target_block"] == built["block_number"] + HORIZON_BLOCKS == 150_400
    assert built["reveal_open_block"] == built["target_block"]
    assert built["reveal_close_block"] == built["target_block"] + REVEAL_WINDOW_BLOCKS
    assert (built["truth_version"], built["baseline_version"], built["eligibility_policy_version"]) == (
        "noah-emission-share-v1", "spot-only-no-burn-integer-v2", "noah-forecast-eligible-v1")
    assert doc.eligible_subnets([5, 9, 82], mining_netuid=9) == [5]


def test_one_hundred_sixty_subnets_open_and_one_more_fails_closed():
    at_cap = [0, 82] + [n for n in range(1, 200) if n != 82][:160]
    assert len(f.document(0, subnets=at_cap)["eligible_netuids"]) == 160
    over = [0, 82] + [n for n in range(1, 200) if n != 82][:161]
    with pytest.raises(doc.ForecastRoundRefused, match="161 eligible subnets exceed 160"):
        f.document(0, subnets=over)
    with pytest.raises(doc.ForecastRoundRefused, match="exceed 160"):
        doc.eligible_subnets(list(range(1, 400)), mining_netuid=82)       # never truncated to the first 160


@pytest.mark.parametrize("subnets", [[1, 1, 2], [1, -1], [1, 70_000], [1, True], "12", None, [1.0], {1: 2}])
def test_malformed_subnet_lists_are_refused(subnets):
    with pytest.raises(doc.ForecastRoundRefused):
        doc.eligible_subnets(subnets, mining_netuid=82)
    with pytest.raises(doc.ForecastRoundRefused, match="mining subnet"):
        doc.eligible_subnets([1, 2], mining_netuid=0)


def test_builder_refuses_a_snapshot_outside_its_round_date():
    with pytest.raises(doc.ForecastRoundRefused, match="round UTC date"):
        doc.build_round(genesis_hash=f.GENESIS, mining_netuid=82, round_date="2027-01-04",
                        block_number=f.FIRST_BLOCK, block_hash=f.block_hash(f.FIRST_BLOCK),
                        block_timestamp_ms=f.block_ms(f.FIRST_BLOCK), subnet_netuids=[1, 2])


def test_module_exposes_no_way_to_load_or_use_a_private_key():
    names = {name for name in dir(doc) if not name.startswith("_")}
    assert not {name for name in names if "seed" in name or "keypair" in name or name.startswith(("sign_", "load_"))}
    source = open(doc.__file__).read()
    assert "sr25519.sign" not in source and "pair_from_seed" not in source and "wallet" not in source.lower()


def test_unsigned_envelope_binds_the_round_id_and_the_configured_signer():
    built = f.document(0)
    unsigned = doc.unsigned_publication(built, trusted_public_key=KEY)
    assert unsigned == {"schema": doc.PUBLICATION_SCHEMA, "round": built, "round_id": round_id(built).hex(),
                        "signer_public_key": KEY}
    payload = doc.signature_payload(unsigned)
    assert payload.startswith(b"noah-forecast-round-signature-v1\x00")
    assert payload == doc.signature_payload({**unsigned, "signature": "00" * 64})
    for bad in ("", "AB" * 32, "ab" * 31, None):
        with pytest.raises(doc.ForecastRoundRefused, match="signer required"):
            doc.unsigned_publication(built, trusted_public_key=bad)


def test_signature_made_elsewhere_verifies_and_every_alteration_is_refused():
    sr25519 = pytest.importorskip("sr25519")
    pair = sr25519.pair_from_seed(bytes([7]) * 32)            # a throwaway test key, generated here
    key = pair[0].hex()
    built = f.document(0)
    unsigned = doc.unsigned_publication(built, trusted_public_key=key)
    signature = sr25519.sign(pair, doc.signature_payload(unsigned)).hex()
    published = doc.attach_signature(unsigned, signature, trusted_public_key=key)
    assert doc.verify_publication(published, trusted_public_key=key) == built

    other = sr25519.pair_from_seed(bytes([8]) * 32)
    with pytest.raises(doc.ForecastRoundRefused, match="differs from the trusted key"):
        doc.verify_publication(published, trusted_public_key=other[0].hex())
    forged = sr25519.sign(other, doc.signature_payload(unsigned)).hex()
    with pytest.raises(doc.ForecastRoundRefused, match="round signature"):
        doc.attach_signature(unsigned, forged, trusted_public_key=key)

    def altered(change):
        value = copy.deepcopy(published)
        change(value)
        return value

    for change in (
        lambda v: v["round"]["eligible_netuids"].pop(),               # a shorter subnet list
        lambda v: v["round"].__setitem__("block_number", v["round"]["block_number"] + 1),
        lambda v: v.__setitem__("round_id", "00" * 32),
        lambda v: v.__setitem__("signature", "00" * 64),
        lambda v: v.__setitem__("signature", v["signature"].upper()),
        lambda v: v.__setitem__("schema", "noah.weekly-assignments.v1"),
        lambda v: v.__setitem__("extra", 1),
        lambda v: v.pop("signature"),
    ):
        with pytest.raises(doc.ForecastRoundRefused):
            doc.verify_publication(altered(change), trusted_public_key=key)
    # A weekly-assignment style payload (other domain) signed by the same key is not a round signature.
    weekly = sr25519.sign(pair, b"noah-weekly-assignments-v1\x00" + doc.signature_payload(unsigned)[33:]).hex()
    with pytest.raises(doc.ForecastRoundRefused, match="round signature"):
        doc.attach_signature(unsigned, weekly, trusted_public_key=key)
