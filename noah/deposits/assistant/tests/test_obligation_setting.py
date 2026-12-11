"""Default advice is current Mainnet V2.2 at 10%; V2.1 days require explicit 50."""

import json

import pytest

from noah.deposits.assistant import amounts, cli, miner_cli
from noah.deposits.assistant.amounts import (
    MAINTENANCE,
    PERCENT,
    DepositRefused,
    Evidence,
    Limits,
    propose,
    rule_line,
)
from noah.deposits.assistant.config import EXAMPLE, load_config

from .fakes import ARK, COLD, MINER, VAL, N
from .test_cli import factory, write

V22_LINE = ("Rule: V2.2, 10% of your daily earnings to the Ark (bonus 0 at 10%, full at 15%). "
            "Current Mainnet from scoring day 1359 (December 8, 2026 UTC). Use --obligation 50 only for a V2.1 day before that.")
V21_LINE = ("Rule: V2.1, 50% of your daily earnings to the Ark (bonus 0 at 50%, full at 75%). "
            "That rate is only for a day before scoring day 1359 (December 8, 2026 UTC). Current Mainnet uses --obligation 10.")


def ev(**kw):
    base = dict(through_day="2026-09-29", history_complete=True, period_start_day="2026-09-28",
                period_eligible_earnings_rao=100 * N, cumulative_eligible_earnings_rao=1000 * N,
                credited_contributions_rao=30 * N, cumulative_obligation_rao=100 * N)
    base.update(kw)
    return Evidence(**base)


LIM = Limits(available_rao=10_000 * N, reserve_rao=0)


def credited(path, rao):
    evidence = path.parent / "e.json"
    data = json.loads(evidence.read_text())
    data["credited_contributions_rao"] = rao
    evidence.write_text(json.dumps(data))


# ------------------------------------------------------------------ defaults ----

def test_default_is_current_mainnet_v22_and_explicit_v21_still_works():
    assert amounts.DEFAULT_OBLIGATION == 10
    assert amounts.REQUIRED_CONTRIBUTION_BP == 1000 and amounts.SUGGESTED_PERCENT == 10
    assert rule_line() == V22_LINE
    assert "obligation = 10" in EXAMPLE
    assert propose(MAINTENANCE, limits=LIM, evidence=ev()).amount_rao == 70 * N
    assert propose(PERCENT, limits=LIM, evidence=ev()).amount_rao == 10 * N
    assert propose(PERCENT, limits=LIM, evidence=ev(), required_bp=5000).amount_rao == 50 * N
    low = propose(PERCENT, limits=LIM, evidence=ev(), percent_bp=500)
    assert "below the subnet's 10% requirement" in low.warnings[0]


def test_missing_or_blank_rule_uses_10_and_explicit_50_is_kept(tmp_path):
    for value in (None, ""):
        assert load_config(write(tmp_path, obligation=value), environ={}).obligation_bp == 1000
    for value, bp in (("10", 1000), ("50", 5000)):
        assert load_config(write(tmp_path, obligation=value), environ={}).obligation_bp == bp
    for bad in ("25", "0.5", "fifty"):
        with pytest.raises(DepositRefused, match="obligation must be 10"):
            load_config(write(tmp_path, obligation=bad), environ={})


def test_default_run_prints_v22_and_refuses_the_legacy_send_route(tmp_path, capsys):
    path = write(tmp_path, obligation=None)
    credited(tmp_path / "c.ini", 30 * N)
    assert cli.main(["--config", path, "preview"], factory(tmp_path)) == 2
    out = capsys.readouterr().out
    assert out.splitlines()[0] == V22_LINE
    assert "standard deposit transfers native NOAH" in out


def test_obligation_50_prints_the_v21_rule_and_uses_50_percent(tmp_path, capsys):
    path = write(tmp_path, obligation=None)
    assert cli.main(["--config", path, "--obligation", "50", "preview"], factory(tmp_path)) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == V21_LINE
    assert "Required so far: 50% of 1000 NOAH" in out and "Still needed: 200 NOAH" in out


def test_command_line_overrides_the_file_both_ways(tmp_path, capsys):
    path = write(tmp_path, obligation="50")
    credited(tmp_path / "c.ini", 30 * N)
    assert cli.main(["--config", path, "--obligation", "10", "preview"], factory(tmp_path)) == 2
    out = capsys.readouterr().out
    assert out.splitlines()[0] == V22_LINE and "standard deposit transfers native NOAH" in out
    path = write(tmp_path, obligation="10")
    assert cli.main(["--config", path, "--obligation", "50", "preview"], factory(tmp_path)) == 0
    assert capsys.readouterr().out.splitlines()[0] == V21_LINE


def test_every_run_prints_the_rule_first_even_when_it_stops(tmp_path, capsys):
    assert cli.main(["--config", str(tmp_path / "missing.ini"), "preview"], factory(tmp_path)) == 2
    out = capsys.readouterr().out
    assert out.splitlines()[0] == V22_LINE and "Stopped." in out
    assert cli.main(["--config", str(tmp_path / "new.ini"), "--obligation", "50", "init-config"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == V21_LINE
    with pytest.raises(SystemExit):
        cli.main(["--config", str(tmp_path / "new.ini"), "--obligation", "25", "preview"])


# --------------------------------------------------------------- maintenance ----

@pytest.mark.parametrize("bp,required,due", [(1000, 100, 70), (5000, 500, 470)])
def test_maintenance_at_10_and_50(bp, required, due):
    p = propose(MAINTENANCE, limits=LIM, evidence=ev(), required_bp=bp)
    assert p.amount_rao == due * N
    if bp == 5000:
        assert p.explanation[0].startswith("Required so far: 50% of 1000 NOAH")
        assert f"= {required} NOAH" in p.explanation[0]
    else:
        assert "historical daily policies" in p.explanation[0]
        assert f": {required} NOAH." in p.explanation[0]


def test_maintenance_nothing_due_at_10_when_already_above_it():
    p = propose(MAINTENANCE, required_bp=1000, limits=LIM, evidence=ev(credited_contributions_rao=300 * N))
    assert p.status == "nothing_due" and p.amount_rao == 0


# ---------------------------------------------------------- percent/warnings ----

def test_percent_unset_sends_exactly_the_selected_obligation():
    assert propose(PERCENT, limits=LIM, evidence=ev(), required_bp=1000).amount_rao == 10 * N
    assert propose(PERCENT, limits=LIM, evidence=ev(), required_bp=5000).amount_rao == 50 * N


@pytest.mark.parametrize("bp,chosen,warned", [
    (1000, 500, "5% is below the subnet's 10% requirement"),
    (5000, 3000, "30% is below the subnet's 50% requirement"),
])
def test_warnings_cite_the_selected_rule(bp, chosen, warned):
    p = propose(PERCENT, limits=LIM, evidence=ev(), percent_bp=chosen, required_bp=bp)
    assert p.warnings and p.warnings[0].startswith(warned)


def test_a_share_above_10_is_not_warned_under_v22():
    p = propose(PERCENT, limits=LIM, evidence=ev(), percent_bp=3000, required_bp=1000)
    assert p.amount_rao == 30 * N and not p.warnings


# ------------------------------------------------------------------ noah-miner --

def test_noah_miner_forwards_the_setting_and_prints_the_rule(tmp_path, capsys):
    seen = []
    path = write(tmp_path, obligation=None)

    def run(argv):
        seen.append(argv)
        return cli.main(argv, factory(tmp_path))

    assert miner_cli.main(["--config", path, "--obligation", "50", "deposit", "--preview"],
                          transaction_runner=run) == 0
    assert seen[-1] == ["--config", path, "--obligation", "50", "preview"]
    assert capsys.readouterr().out.splitlines()[0] == V21_LINE
    assert miner_cli.main(["deposit", "--config", path, "--preview"], transaction_runner=run) == 2
    assert "--obligation" not in seen[-1]
    assert capsys.readouterr().out.splitlines()[0] == V22_LINE


def test_noah_miner_config_shows_the_selected_rule(tmp_path, capsys):
    path = write(tmp_path, obligation=None)
    assert miner_cli.main(["--config", path, "--obligation", "50", "config", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["obligation_bp"] == 5000
    assert miner_cli.main(["--config", path, "config", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["obligation_bp"] == 1000


def test_addresses_are_untouched_by_the_rule():
    assert len({ARK, COLD, MINER, VAL}) == 4


def test_v22_maintenance_preserves_v21_debt():
    # 100 earned at 50%, then 100 at 10%; 20 credited => 40 still due.
    p = propose(MAINTENANCE, required_bp=1000, limits=LIM, evidence=ev(
        cumulative_eligible_earnings_rao=200 * N,
        cumulative_obligation_rao=60 * N,
        credited_contributions_rao=20 * N,
    ))
    assert p.wanted_rao == p.amount_rao == 40 * N
    assert "does not reduce earlier obligations" in p.explanation[0]


def test_v22_maintenance_requires_historical_due_even_for_zero_earnings():
    for earned in (0, 200 * N):
        with pytest.raises(DepositRefused, match="Cumulative obligation") as error:
            propose(MAINTENANCE, required_bp=1000, limits=LIM, evidence=ev(
                cumulative_eligible_earnings_rao=earned, cumulative_obligation_rao=None))
        assert error.value.code == "missing_evidence"


def test_v22_maintenance_uses_daily_rounding_and_pending_credit_once():
    # Two 9-rao V2.2 days each floor to zero, rather than ceiling 10% of 18.
    p = propose(MAINTENANCE, required_bp=1000, limits=LIM, evidence=ev(
        cumulative_eligible_earnings_rao=18, cumulative_obligation_rao=0,
        credited_contributions_rao=0))
    assert p.status == "nothing_due"
    p = propose(MAINTENANCE, required_bp=1000, limits=LIM, evidence=ev(
        cumulative_obligation_rao=60 * N, credited_contributions_rao=20 * N),
        pending_rao=5 * N)
    assert p.amount_rao == 35 * N


@pytest.mark.parametrize("bad", [-1, True, 1.5, "2"])
def test_v22_maintenance_refuses_invalid_obligation_evidence(bad):
    with pytest.raises(DepositRefused):
        propose(MAINTENANCE, required_bp=1000, limits=LIM, evidence=ev(cumulative_obligation_rao=bad))


def test_v22_cli_refuses_legacy_evidence_without_cumulative_due(tmp_path, capsys):
    path = write(tmp_path, obligation="10")
    data = json.loads((tmp_path / "e.json").read_text())
    del data["cumulative_obligation_rao"]
    (tmp_path / "e.json").write_text(json.dumps(data))
    assert cli.main(["--config", path, "preview"], factory(tmp_path)) == 2
    assert "standard deposit transfers native NOAH" in capsys.readouterr().out


@pytest.mark.parametrize("value,expected", [("60000000000", 60 * N), (0, 0)])
def test_json_evidence_reads_exact_historical_due(tmp_path, value, expected):
    from noah.deposits.assistant.evidence import JsonFileEvidence
    path = tmp_path / "e.json"
    path.write_text(json.dumps({"cumulative_obligation_rao": value}))
    assert JsonFileEvidence(path).read().cumulative_obligation_rao == expected


@pytest.mark.parametrize("value", [True, 1.5, "1.5", [], {}])
def test_json_evidence_refuses_non_integer_historical_due(tmp_path, value):
    from noah.deposits.assistant.evidence import JsonFileEvidence
    path = tmp_path / "e.json"
    path.write_text(json.dumps({"cumulative_obligation_rao": value}))
    with pytest.raises(DepositRefused):
        JsonFileEvidence(path).read()


@pytest.mark.parametrize("choice,bp,line", [(None, 1000, V22_LINE), ("10", 1000, V22_LINE), ("50", 5000, V21_LINE)])
def test_init_config_persists_selected_rule_for_next_preview(tmp_path, capsys, choice, bp, line):
    # Create evidence, then initialize a separate real example configuration.
    write(tmp_path)
    path = tmp_path / "initialized.ini"
    args = ["--config", str(path)] + ([] if choice is None else ["--obligation", choice])
    assert cli.main(args + ["init-config"]) == 0
    choice = choice or "10"
    assert capsys.readouterr().out.splitlines()[0] == line
    initialized = path.read_text()
    assert f"\nobligation = {choice}\n" in initialized
    # A later init attempt must not change the selected rule.
    other = "50" if choice == "10" else "10"
    assert cli.main(["--config", str(path), "--obligation", other, "init-config"]) == 1
    assert path.read_text() == initialized
    capsys.readouterr()
    # Fill only the required operator inputs, leaving generated deposit settings intact.
    for old, new in (
        ("MINER_HOTKEY_ADDRESS", MINER), ("COLDKEY_ADDRESS", COLD),
        ("ARK_VALIDATOR_HOTKEY_ADDRESS", VAL), ("ARK_ADDRESS", ARK),
        ("./evidence.json", str(tmp_path / "e.json")),
    ):
        initialized = initialized.replace(old, new)
    path.write_text(initialized)
    assert load_config(path, environ={}).obligation_bp == bp
    assert cli.main(["--config", str(path), "preview"], factory(tmp_path)) == 2
    output = capsys.readouterr().out
    assert output.splitlines()[0] == line
    assert "standard deposit transfers native NOAH" in output


def test_published_config_binding_fields_and_changed_policy_identity():
    from dataclasses import replace
    from .fakes import config
    from noah.deposits.assistant.config import binding_config
    # Exact AssistantConfig field list from public main 6337694, not a current
    # serialization with fields opportunistically removed by the test.
    published_fields = set("network endpoint netuid miner_hotkey coldkey wallet_name hotkey_name ark_coldkey validator_hotkey mode percent_bp amount_rao cap_rao minimum_rao reserve_rao evidence_file state_dir stake_position genesis_hash wallet_path signing assignments_url assignment_signer_public_key report_proxy_address late_joiner_assignments".split())
    legacy = config(native_scoring_policy=None, obligation_bp=5000)
    assert set(binding_config(legacy)) == published_fields
    for changed in (1000, 5000.0, True, None, 2500):
        actual = binding_config(replace(legacy, obligation_bp=changed))
        assert 'obligation_bp' in actual and actual['obligation_bp'] == changed
    assert binding_config(replace(legacy, native_scoring_policy='private-legacy-50'))['native_scoring_policy'] == 'private-legacy-50'
