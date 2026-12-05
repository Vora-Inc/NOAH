"""Forecast-aware commitment space: domain tags, 30 + 3N reveals, daily budget."""

import pytest

from noah.reports.backing import commitment_quota, forecast_quota as quota
from noah.reports.backing.protocol.forecast_preimage import build_commitment, encode_forecast
from noah.reports.common import ReportError

ROUND = bytes(range(32))


def reveal(count):
    return encode_forecast(list(range(1, count + 1)), [0] * count, bytes(16))


def forecast_commit(count=3):
    return build_commitment(82, ROUND, reveal(count))


REPORT_COMMIT = bytes(32)
REPORT_CONTEXT = b"noah-rpt-c1" + bytes(68)
REPORT_REVEAL_203 = b"noah-rpt-v1" + bytes(192)
REPORT_REVEAL_207 = b"noah-rpt-v1" + bytes(196)


def test_existing_report_allowlist_is_unchanged():
    for length, cost in ((32, 100), (79, 100), (203, 203), (207, 207)):
        assert commitment_quota.required_space_for_payload(bytes(length)) == cost
    for length in (0, 31, 33, 78, 80, 100, 202, 204, 206, 208, 348, 510):
        with pytest.raises(ReportError, match="unsupported report phase payload"):
            commitment_quota.required_space_for_payload(bytes(length))
    assert quota.REPORT_LENGTHS == (32, 79, 203, 207)


def test_the_two_79_byte_envelopes_are_told_apart_by_domain_tag():
    commit = forecast_commit()
    assert len(commit) == len(REPORT_CONTEXT) == 79
    assert quota.payload_kind(commit) == "forecast-commit"
    assert quota.payload_kind(REPORT_CONTEXT) == "report-context-commit"
    assert quota.required_space(commit) == quota.required_space(REPORT_CONTEXT) == 100
    with pytest.raises(ReportError, match="unknown payload domain or length"):
        quota.payload_kind(bytes(79))                                  # 79 bytes with no known tag


def test_a_207_byte_forecast_reveal_is_not_mistaken_for_a_report():
    forecast = reveal(59)
    assert len(forecast) == len(REPORT_REVEAL_207) == 207
    assert quota.payload_kind(forecast) == "forecast-reveal"
    assert quota.payload_kind(REPORT_REVEAL_207) == "report-reveal"
    assert quota.payload_kind(REPORT_REVEAL_203) == "report-reveal"
    assert quota.payload_kind(REPORT_COMMIT) == "report-commit"


@pytest.mark.parametrize("count", [0, 1, 23, 24, 59, 106, 159, 160])
def test_valid_reveal_lengths_are_accepted_and_charged_max_100_len(count):
    payload = reveal(count)
    assert len(payload) == 30 + 3 * count
    assert quota.required_space(payload) == max(100, 30 + 3 * count)


@pytest.mark.parametrize("payload", [
    b"noah-fct-v1" + bytes(20),                       # 31: not 30 + 3N
    reveal(10) + b"\x00",                             # one byte long
    reveal(10)[:-1],                                  # one byte short
    b"noah-fct-v1" + bytes(502),                      # 513: 161 subnets, above the cap and BigRaw
    b"noah-fct-c1" + bytes(67),                       # forecast commit tag, 78 bytes
    b"noah-fct-c1" + bytes(69),                       # forecast commit tag, 80 bytes
    b"noah-rpt-c1" + bytes(69),
    b"noah-rpt-v1" + bytes(193),
    b"noah-fct-v2" + bytes(49),                       # unknown tag at a valid length
    bytes(203), bytes(207), bytes(100), bytes(510), b"",
], ids=["31", "len+1", "len-1", "161-subnets", "commit-78", "commit-80", "context-80", "report-204",
        "unknown-tag", "untagged-203", "untagged-207", "untagged-100", "untagged-510", "empty"])
def test_unknown_lengths_and_tags_are_refused(payload):
    with pytest.raises(ReportError):
        quota.required_space(payload)


def test_structurally_bad_forecast_fields_are_refused_not_charged():
    bad_version = bytearray(reveal(10)); bad_version[11] = 2
    with pytest.raises(ReportError, match="malformed forecast payload"):
        quota.required_space(bytes(bad_version))
    count_lies = bytearray(reveal(10)); count_lies[12] = 9
    with pytest.raises(ReportError, match="malformed forecast payload"):
        quota.required_space(bytes(count_lies))
    reserved = bytearray(forecast_commit()); reserved[13] = 1
    with pytest.raises(ReportError, match="malformed forecast payload"):
        quota.required_space(bytes(reserved))
    for value in ("text", bytearray(79), None, 79):
        with pytest.raises(ReportError, match="must be bytes"):
            quota.required_space(value)


def day(report_reveal, subnets):
    return [REPORT_COMMIT, report_reveal] * 3 + [forecast_commit(), reveal(subnets)]


def test_worst_case_daily_budget_is_1357_of_3100():
    budget = quota.require_daily_budget(day(REPORT_REVEAL_203, 106))
    assert (budget["required_space"], budget["max_space"], budget["allowed"]) == (1_357, 3_100, True)
    assert budget["required_space"] == quota.SPEC_WORST_CASE == 3 * (100 + 203) + 100 + (30 + 3 * 106)
    assert [row["kind"] for row in budget["fields"]] == ["report-commit", "report-reveal"] * 3 + [
        "forecast-commit", "forecast-reveal"]
    assert quota.MAX_SPACE == 3_100


def test_the_160_subnet_cap_still_fits():
    assert quota.daily_budget(day(REPORT_REVEAL_203, 160))["required_space"] == 1_519
    cap = quota.require_daily_budget(day(REPORT_REVEAL_207, 160))
    assert cap["required_space"] == quota.CAP_WORST_CASE == 1_531 and cap["allowed"]


def test_budget_boundary_is_exact():
    fields = day(REPORT_REVEAL_203, 106)
    assert quota.daily_budget(fields, max_space=1_357)["allowed"] is True
    assert quota.daily_budget(fields, max_space=1_356)["allowed"] is False
    with pytest.raises(ReportError, match="exceed the space limit"):
        quota.require_daily_budget(fields, max_space=1_356)
    # Against the real 3,100 limit.
    assert quota.daily_budget([REPORT_COMMIT] * 31) == {
        **quota.daily_budget([REPORT_COMMIT] * 31), "required_space": 3_100, "allowed": True}
    assert quota.daily_budget([REPORT_COMMIT] * 32)["allowed"] is False               # 3,200
    six = quota.daily_budget([reveal(160)] * 6)
    assert (six["required_space"], six["allowed"]) == (3_060, True)
    seven = quota.daily_budget([reveal(160)] * 6 + [REPORT_COMMIT])
    assert (seven["required_space"], seven["allowed"]) == (3_160, False)


def test_budget_refuses_unknown_fields_and_a_second_forecast_commit():
    with pytest.raises(ReportError):
        quota.daily_budget(day(REPORT_REVEAL_203, 106) + [bytes(101)])
    with pytest.raises(ReportError, match="more than one forecast commit"):
        quota.daily_budget(day(REPORT_REVEAL_203, 106) + [forecast_commit(5)])
    for bad in (0, -1, True, 2**32, "3100"):
        with pytest.raises(ReportError, match="invalid space limit"):
            quota.daily_budget([], max_space=bad)
    with pytest.raises(ReportError, match="payload list"):
        quota.daily_budget(b"")


def test_single_field_assessment_reuses_the_dispatch_arithmetic():
    usage = {"last_epoch": 9, "used_space": 3_100 - 510}
    full = quota.assess_forecast_quota(epoch_index=9, stored_usage=usage, max_space=3_100, payload=reveal(160))
    assert (full["kind"], full["required_space"], full["used_space_after"], full["allowed"]) == (
        "forecast-reveal", 510, 3_100, True)
    usage["used_space"] += 1
    assert quota.assess_forecast_quota(epoch_index=9, stored_usage=usage, max_space=3_100,
                                       payload=reveal(160))["allowed"] is False
    fresh = quota.assess_forecast_quota(epoch_index=10, stored_usage=usage, max_space=3_100, payload=forecast_commit())
    assert (fresh["kind"], fresh["effective_used_space"], fresh["required_space"]) == ("forecast-commit", 0, 100)


# ------------------------------------------- the forecast miner's quota hook -----

def test_forecast_charges_are_exactly_the_commit_and_the_reveal_sizes():
    assert 100 in quota.FORECAST_CHARGES and max(quota.FORECAST_CHARGES) == 30 + 3 * 160 == 510
    assert quota.FORECAST_CHARGES == {100} | {30 + 3 * count for count in range(24, 161)}
    for good in (100, 102, 348, 510):
        assert quota.require_forecast_charge(good) == good
    # 203/207 are report reveals that are not 30 + 3N; 909 is a report batch.
    for bad in (0, 99, 101, 203, 209, 511, 513, 909, 3_100, True, 100.0, "100", None):
        with pytest.raises(ReportError):
            quota.require_forecast_charge(bad)


def test_hook_reads_the_chain_only_for_a_forecast_charge_and_keeps_the_receipt():
    seen = []

    def read(substrate, *, mining_netuid, hotkey, required_space):
        seen.append((substrate, mining_netuid, hotkey, required_space))
        return {"allowed": required_space <= 300, "required_space": required_space, "genesis_hash": "0x" + "ab" * 32,
                "used_space_after": 7}

    receipt = quota.forecast_commitment_quota("session", mining_netuid=82, hotkey="5X", required_space=100, read=read)
    assert receipt == {"allowed": True, "required_space": 100, "genesis_hash": "0x" + "ab" * 32,
                       "used_space_after": 7, "quota_rule": "noah-forecast-quota/1"}
    assert quota.forecast_commitment_quota("session", mining_netuid=82, hotkey="5X", required_space=348,
                                           read=read)["allowed"] is False
    assert seen == [("session", 82, "5X", 100), ("session", 82, "5X", 348)]
    with pytest.raises(ReportError):                                       # a report batch size: no read at all
        quota.forecast_commitment_quota("session", mining_netuid=82, hotkey="5X", required_space=909, read=read)
    assert len(seen) == 2
    for wrong in ({"allowed": True, "required_space": 101}, {"allowed": "yes", "required_space": 100}, None):
        with pytest.raises(ReportError):
            quota.forecast_commitment_quota("s", mining_netuid=82, hotkey="5X", required_space=100,
                                            read=lambda *a, **k: wrong)


def test_charge_assessment_is_the_dispatch_arithmetic():
    kept = quota.assess_forecast_charge(epoch_index=4, stored_usage={"last_epoch": 4, "used_space": 3_000},
                                        max_space=3_100, required_space=100)
    assert kept["allowed"] is True and kept["used_space_after"] == 3_100 and kept["quota_rule"] == quota.QUOTA_RULE
    assert quota.assess_forecast_charge(epoch_index=4, stored_usage={"last_epoch": 4, "used_space": 3_001},
                                        max_space=3_100, required_space=100)["allowed"] is False
    with pytest.raises(ReportError):
        quota.assess_forecast_charge(epoch_index=4, stored_usage=None, max_space=3_100, required_space=909)


def test_live_chain_session_offers_the_hook_and_the_miner_uses_it(monkeypatch):
    from noah.reports.backing.chain_session import SubstrateChain
    from noah.reports.forecast_miner import check_forecast_quota
    chain = object.__new__(SubstrateChain)                 # no connection is opened
    chain.substrate = "session"
    calls = []

    def read(substrate, *, mining_netuid, hotkey, required_space, at=None):
        calls.append((substrate, mining_netuid, hotkey, required_space))
        return {"allowed": True, "required_space": required_space, "genesis_hash": "0x" + "ab" * 32}

    monkeypatch.setattr(commitment_quota, "read_commitment_quota", read)
    monkeypatch.setattr(commitment_quota, "required_space_for_payload",
                        lambda *a, **k: pytest.fail("the report allowlist must not size a forecast"))
    commit = build_commitment(82, bytes(32), encode_forecast([1, 2], [5, 6], bytes(16)))
    reveal = encode_forecast(list(range(1, 107)), [9] * 106, bytes(16))
    for payload, charge in ((commit, 100), (reveal, 348)):
        receipt = check_forecast_quota(chain, mining_netuid=82, hotkey="5X", payload=payload, genesis_hash="ab" * 32)
        assert receipt["allowed"] is True and receipt["required_space"] == charge
        assert receipt["quota_rule"] == quota.QUOTA_RULE
    assert calls == [("session", 82, "5X", 100), ("session", 82, "5X", 348)]
    with pytest.raises(ReportError):
        chain.forecast_commitment_quota(82, "5X", 909)
    assert len(calls) == 2
