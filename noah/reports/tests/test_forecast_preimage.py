"""Wire format for the packed forecast reveal and the 79-byte commit envelope."""

import hashlib

import pytest

from noah.reports.backing.commitment_quota import required_space_for_payload
from noah.reports.backing.protocol.context_commitment import (
    ENVELOPE as REPORT_ENVELOPE,
    HEADER as REPORT_HEADER,
    decode_commitment as decode_report,
)
from noah.reports.backing.protocol.forecast_preimage import (
    COMMIT_DOMAIN,
    COMMIT_ENVELOPE,
    COMMIT_HEADER,
    FORECAST_DOMAIN,
    HEADER,
    MAX_SUBNETS,
    PPM_MAX,
    bind_netuids,
    build_commitment,
    commitment_matches,
    decode_commitment,
    decode_forecast,
    encode_forecast,
    payload_space,
)
from noah.reports.common import ReportError

SALT = bytes(range(16))


def reveal(netuids=(1, 2), ppm=(66051, 1)):
    return encode_forecast(list(netuids), list(ppm), SALT)


def test_header_widths_match_the_report_envelope_and_domains_differ():
    assert HEADER.size == 30
    assert COMMIT_HEADER.size == REPORT_HEADER.size == 47
    assert COMMIT_ENVELOPE.size == REPORT_ENVELOPE.size == 79
    assert FORECAST_DOMAIN != b"noah-rpt-v1"
    assert COMMIT_DOMAIN != b"noah-rpt-c1"
    assert len(FORECAST_DOMAIN) == len(COMMIT_DOMAIN) == 11


def test_reveal_round_trip_is_little_endian_and_omits_netuids():
    raw = reveal()
    assert len(raw) == 36
    assert raw[:11] == FORECAST_DOMAIN
    assert raw[11] == 1
    assert int.from_bytes(raw[12:14], "little") == 2
    assert raw[14:30] == SALT
    assert raw[30:33] == (66051).to_bytes(3, "little") == bytes.fromhex("030201")
    assert raw[33:36] == b"\x01\x00\x00"
    decoded = decode_forecast(raw)
    assert decoded.version == 1 and decoded.salt == SALT and decoded.ppm == (66051, 1)
    assert bind_netuids(decoded, [1, 2]) == (1, 2)
    assert b"\x01\x00" not in raw[14:30]


def test_ppm_bounds_and_unsorted_or_duplicate_netuids_fail():
    assert reveal(ppm=(0, PPM_MAX))
    with pytest.raises(ValueError):
        reveal(ppm=(0, PPM_MAX + 1))
    with pytest.raises(ValueError):
        reveal(netuids=(2, 1))
    with pytest.raises(ValueError):
        reveal(netuids=(1, 1))
    with pytest.raises(ValueError):
        reveal(netuids=(0, 1))
    with pytest.raises(ValueError):
        encode_forecast([1], [1], SALT + b"\x00")
    with pytest.raises(ValueError):
        encode_forecast([1], [True], SALT)
    with pytest.raises(ValueError):
        bind_netuids(decode_forecast(reveal()), [2, 1])
    with pytest.raises(ValueError):
        bind_netuids(decode_forecast(reveal()), [1])


def test_more_than_160_subnets_fails_closed_and_160_fits_one_bigraw():
    netuids = list(range(1, MAX_SUBNETS + 1))
    ppm = [0] * MAX_SUBNETS
    raw = encode_forecast(netuids, ppm, SALT)
    assert len(raw) == 510
    assert decode_forecast(raw).ppm == tuple(ppm)
    assert payload_space(raw) == 510
    with pytest.raises(ValueError, match="160"):
        encode_forecast(list(range(1, MAX_SUBNETS + 2)), [0] * (MAX_SUBNETS + 1), SALT)
    crafted = HEADER.pack(FORECAST_DOMAIN, 1, MAX_SUBNETS + 1, SALT) + b"\x00" * (3 * (MAX_SUBNETS + 1))
    assert len(crafted) == 513
    with pytest.raises(ValueError):
        decode_forecast(crafted)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda raw: b"noah-fct-v2" + raw[11:],
        lambda raw: b"noah-rpt-v1" + raw[11:],
        lambda raw: raw[:11] + bytes([2]) + raw[12:],
        lambda raw: raw[:-1],
        lambda raw: raw + b"\x00",
        lambda raw: raw[:12] + (1).to_bytes(2, "little") + raw[14:],
    ],
)
def test_malformed_reveal_lengths_and_domains_fail(mutate):
    with pytest.raises(ValueError):
        decode_forecast(mutate(reveal()))


def test_hand_built_ppm_above_the_cap_fails_even_though_it_fits_in_three_bytes():
    body = HEADER.pack(FORECAST_DOMAIN, 1, 1, SALT) + (PPM_MAX + 1).to_bytes(3, "little")
    with pytest.raises(ValueError, match="ppm"):
        decode_forecast(body)


def test_commit_envelope_layout_hash_and_separation_from_reports():
    preimage = reveal()
    identity = bytes(range(32))
    raw = build_commitment(82, identity, preimage)
    assert len(raw) == 79
    assert raw[:11] == COMMIT_DOMAIN
    assert raw[11:15] == bytes.fromhex("52000000")
    assert raw[15:47] == identity
    assert raw[47:] == hashlib.sha256(raw[:47] + preimage).digest()
    decoded = decode_commitment(raw)
    assert decoded.mining_netuid == 82 and decoded.round_id == identity
    assert commitment_matches(raw, preimage)
    assert not commitment_matches(raw, preimage[:-1] + bytes([preimage[-1] ^ 1]))
    flipped = bytearray(raw)
    flipped[20] ^= 1
    assert not commitment_matches(bytes(flipped), preimage)
    with pytest.raises(ValueError):
        decode_report(raw)
    report_like = REPORT_ENVELOPE.pack(b"noah-rpt-c1", 82, 64, identity, b"\x00" * 32)
    with pytest.raises(ValueError):
        decode_commitment(report_like)


@pytest.mark.parametrize("bad", [b"", b"\x00" * 78, b"\x00" * 80, COMMIT_DOMAIN + b"\x00" * 68])
def test_commitment_malformed_lengths_fail(bad):
    with pytest.raises(ValueError):
        decode_commitment(bad)


def test_reserved_field_and_root_mining_subnet_are_rejected():
    identity = b"\x11" * 32
    raw = bytearray(build_commitment(82, identity, reveal()))
    raw[13] = 1
    with pytest.raises(ValueError):
        decode_commitment(bytes(raw))
    with pytest.raises(ValueError):
        build_commitment(0, identity, reveal())


def test_payload_space_and_the_unchanged_report_allowlist():
    preimage = reveal()
    commit = build_commitment(82, b"\x22" * 32, preimage)
    assert payload_space(commit) == 100
    assert payload_space(preimage) == 100  # 36 bytes, still under the 100-unit minimum
    empty = encode_forecast([], [], SALT)
    assert len(empty) == 30 and payload_space(empty) == 100
    assert required_space_for_payload(b"\x00" * 79) == 100
    assert required_space_for_payload(commit) == 100
    with pytest.raises(ReportError):
        required_space_for_payload(preimage)
    with pytest.raises(ValueError):
        payload_space(b"\x00" * 79)
