"""The miner's readable settings file (INI). No cron, no secrets.

The file names a wallet and hotkey by NAME or ADDRESS only. Any key that looks
like key material is refused on load, so a recovery phrase pasted here cannot be
read, logged or reused.
"""

import configparser
import math
import os
import re
from dataclasses import dataclass

from ...chain.ss58 import NotAnAddress, public_key_of
from ...pathtext import plain_path_text
from .amounts import MODES, REQUIRED_CONTRIBUTION_BP, SUGGESTED_PERCENT, DepositRefused, obligation_bp, parse_noah

_SECRETISH = ("mnemonic", "seed", "secret", "private", "password", "phrase", "recovery")

WRAPPED_DEPOSIT_NOTICE = (
    "A transfer made with transfer_stake_and_hotkey is attributed to your miner hotkey "
    "from the transfer itself, even when it is sent inside a proxy, multisig or batch. A plain "
    "transfer_stake is attributed only through a remark in a top-level batch_all; a plain "
    "transfer_stake with no remark, or one whose remark sits inside a proxy, multisig, "
    "Utility.batch or another wrapper where it is not read, names no miner hotkey, so the "
    "deposit is recorded as unattributed, with a reason, and credits nobody (the chain "
    "itself shows no error). This helper sends NOAH directly, using "
    "transfer_stake_and_hotkey (stake_position = miner) or a top-level batch_all that "
    "carries the remark (stake_position = validator), with optional proxy signing only for the miner position. "
    "Every contribution must identify its miner; an unnamed attempt receives no mining credit. "
    "Current Mainnet starters do not need an upfront NOAH purchase or Ark deposit."
)

STAKE_POSITION_HELP = (
    "stake_position = miner: your NOAH is staked to your own miner hotkey (where mining "
    "earnings land); the helper moves it to the Ark and re-delegates it to the Ark Validator in "
    "one step.\n"
    "stake_position = validator: your NOAH is already staked to the designated Ark Validator, and "
    "you own the miner hotkey with the same coldkey; the helper moves it to the Ark and names "
    "your miner hotkey in a note so the deposit is attributed to you."
)

EXAMPLE = """\
# Noah deposit assistant settings. Addresses and names only, never recovery words.
# Keep every comment on its own line; text after a value is read as part of the value.
#
# A transfer made with transfer_stake_and_hotkey is attributed to your miner hotkey from the
# transfer itself, even when it is sent inside a proxy, multisig or batch. A plain transfer_stake is
# attributed only through a remark in a top-level batch_all; a plain transfer_stake with no
# remark, or one whose remark sits inside a proxy, multisig, Utility.batch or another wrapper
# where it is not read, names no miner hotkey, so the deposit is recorded as unattributed, with
# a reason, and credits nobody (the chain itself shows no error). This helper sends NOAH
# directly, using transfer_stake_and_hotkey (stake_position = miner) or a top-level batch_all
# that carries the remark (stake_position = validator), with optional proxy signing only for the miner position.
# Every contribution must identify its miner; an unnamed attempt receives no mining credit.
# Current Mainnet starters do not need an upfront NOAH purchase or Ark deposit.
# This generic example selects a test network; see docs/MINER_QUICKSTART.md for Mainnet settings.

[miner]
network = private-test
# The chain node this tool talks to, as ws://host:port. The default ws://127.0.0.1:9944 means a
# node running on THIS computer. Point it at a node you run or trust: it supplies every number the
# tool reads, and the tool will sign what you approve based on those numbers.
# If it points at the wrong network, set genesis_hash below and the tool refuses to run.
# Reports need this one endpoint to serve the Sunday roster block as well as today's snapshot.
# A lite node that drops that block cannot report. Use an archive, or keep about eight days of state.
# There is no second endpoint. Do not put a password in this file.
endpoint = ws://127.0.0.1:9944
netuid = 2
# Your registered miner hotkey address.
miner_hotkey = MINER_HOTKEY_ADDRESS
# Your coldkey address (it owns the stake and signs).
coldkey = COLDKEY_ADDRESS
wallet_name = my-wallet
hotkey_name = my-miner-hotkey
# Optional: only if your wallets are NOT in the usual bittensor folder (~/.bittensor/wallets).
# wallet_path = /path/to/your/wallets
# Optional: the chain's block-0 hash. If set, the tool refuses to run on any other chain.
# genesis_hash = 0x...
# Where your NOAH is staked, and so which of the two direct forms is used:
#   miner (default): your NOAH is staked to your own miner hotkey, where mining earnings land.
#     The helper sends one transfer_stake_and_hotkey to the Ark and re-delegates it to the
#     Ark Validator in the same step. Choose this for ordinary earnings.
#   validator: your NOAH is already staked to the designated Ark Validator, and you own the
#     miner hotkey with the same coldkey. The helper sends a top-level batch_all with the Ark
#     transfer and a note naming your miner hotkey. Choose this only in that situation.
stake_position = miner

[ark]
# The official Ark.
ark_coldkey = ARK_ADDRESS
# The designated Ark Validator. Required. This is not your miner hotkey.
designated_validator_hotkey = ARK_VALIDATOR_HOTKEY_ADDRESS

[deposit]
# Standard NOAH scoring transfers are unavailable on Mainnet/Public Testnet and V2.2.
# No public creditable foreign/root send route is provided by this helper.
# Do not add a private test policy to bypass this refusal.
# obligation: 10 for current Mainnet V2.2 (default, scoring day 1359 / December 8, 2026 UTC).
# Use 50 only for a V2.1 day before that switch. --obligation on the command line overrides this.
obligation = 10
# mode: custom | fixed | percent | maintenance
mode = percent
# percent: leave unset to send exactly your obligation; set it only to choose another share.
# percent = 50
# amount_noah = 5
# cap_noah = 20
# minimum_noah = 0.5
# Kept back for fees and protected holdings.
reserve_noah = 1

[evidence]
# A JSON file of finalized earnings and credited contributions.
file = ./evidence.json

[report]
# Optional weekly reporting. Obtain this public key independently from the operator.
# assignments_url = https://HOST/assignments/
# assignment_signer_public_key = LOWERCASE_64_HEX_PUBLIC_KEY
# Optional report-only routing. Grant zero-delay Validate from the miner hotkey first.
# With this set, wallet_name/hotkey_name locate the delegate software key, not the Ledger.
# proxy_address = DELEGATE_PUBLIC_ADDRESS

[state]
dir = ./noah-deposit-state
"""


@dataclass(frozen=True)
class AssistantConfig:
    network: str
    endpoint: str
    netuid: int
    miner_hotkey: str
    coldkey: str
    wallet_name: str
    hotkey_name: str
    ark_coldkey: str
    validator_hotkey: str
    mode: str
    percent_bp: int
    amount_rao: int
    cap_rao: int
    minimum_rao: int
    reserve_rao: int
    evidence_file: str
    state_dir: str
    stake_position: str  # "miner" (earnings on the miner hotkey) or "validator"
    genesis_hash: str = None
    wallet_path: str = None
    signing: dict = None
    assignments_url: str = None
    assignment_signer_public_key: str = None
    report_proxy_address: str = None
    late_joiner_assignments: bool = False
    obligation_bp: int = REQUIRED_CONTRIBUTION_BP
    native_scoring_policy: str = None


def _address(value, what):
    if not value or not value.strip():
        raise DepositRefused(f"{what} is missing from the settings file.", "config")
    try:
        public_key_of(value.strip())
    except NotAnAddress as exc:
        raise DepositRefused(f"{what} is not a valid chain address: {exc}", "config") from None
    return value.strip()


def _known_designated_validators(network, environ):
    """(label, address) pairs the repo or environment already carries for the designated
    Ark Validator. Nothing is hard-coded here: the mainnet value is read from the repo's own
    mainnet identity module, and the other from the validator's launch environment."""
    known = []
    env_value = environ.get("NOAH_VALIDATOR_HOTKEY")
    if env_value:
        known.append(("the NOAH_VALIDATOR_HOTKEY environment setting", env_value))
    if (network or "").strip().lower() in ("mainnet", "finney"):
        from ...core.mainnet import ARK_VALIDATOR_HOTKEY

        known.append(("the mainnet launch configuration", ARK_VALIDATOR_HOTKEY))
    return known


def _check_designated_validator(validator, network, environ):
    """Refuse a validator hotkey that differs from the designated Ark Validator on record.

    A deposit staked to any other validator is a real Ark receipt that earns no mining credit,
    and the read-back would agree with whatever was typed, so the typed value is checked here.
    """
    for label, expected in _known_designated_validators(network, environ):
        try:
            same = public_key_of(expected) == public_key_of(validator)
        except NotAnAddress:
            continue
        if not same:
            raise DepositRefused(
                f"The designated Ark Validator hotkey in your settings ({validator}) is not the "
                f"designated Ark Validator on record in {label} ({expected}). Deposits must be "
                f"delegated to the designated Ark Validator; a deposit to any other validator "
                f"earns no mining credit. Nothing was sent. Correct designated_validator_hotkey "
                f"and run again.",
                "wrong_validator",
            )


def load_config(path, environ=None):
    environ = os.environ if environ is None else environ
    parser = configparser.ConfigParser(inline_comment_prefixes=("#",))
    if not parser.read(path):
        raise DepositRefused(f"Settings file {plain_path_text(path)} could not be read.", "config")
    for section in parser.sections():
        for key in parser[section]:
            # This field identifies a backend, never secret contents.
            # validate_signing below restricts it to supported metadata.
            public_signer_metadata = section == 'signing' and key in ('secret_type',)
            if not public_signer_metadata and any(word in key.lower() for word in _SECRETISH):
                raise DepositRefused(
                    f"The settings file has a field named {key!r}. This tool never stores or "
                    f"reads key material. Remove it and keep recovery words out of every file.",
                    "secret_in_config",
                )

    def get(section, key, default=None):
        return parser.get(section, key, fallback=default)

    validator = get("ark", "designated_validator_hotkey") or environ.get("NOAH_VALIDATOR_HOTKEY")
    if not validator:
        raise DepositRefused(
            "The designated Ark Validator hotkey is not set (settings file or "
            "NOAH_VALIDATOR_HOTKEY). Without it the tool cannot tell whether a deposit would "
            "count, so it refuses to run.",
            "no_validator",
        )
    validator = _address(validator, "The designated Ark Validator hotkey")
    miner_hotkey = _address(get("miner", "miner_hotkey"), "The miner hotkey")
    _check_designated_validator(validator, get("miner", "network", "unspecified"), environ)
    if public_key_of(miner_hotkey) == public_key_of(validator):
        raise DepositRefused(
            "The miner hotkey and the designated Ark Validator hotkey are the same address. They "
            "are different things; check both.",
            "config",
        )
    mode = (get("deposit", "mode") or "").strip().lower()
    if mode not in MODES:
        raise DepositRefused(f"deposit mode must be one of {', '.join(MODES)}.", "config")

    def noah(key):
        raw = get("deposit", key)
        return None if raw is None or not raw.strip() else parse_noah(raw, key)

    native_policy = get("deposit", "native_scoring_policy") or None
    if native_policy not in (None, "private-legacy-50"):
        raise DepositRefused("native_scoring_policy supports only explicit private-legacy-50 testing.", "config")
    raw_obligation = get("deposit", "obligation")
    obligation = (REQUIRED_CONTRIBUTION_BP if raw_obligation is None or not raw_obligation.strip()
                  else obligation_bp(raw_obligation))
    percent_bp = None
    raw_percent = get("deposit", "percent")
    if raw_percent is not None and raw_percent.strip():
        try:
            value = float(raw_percent)
            if not math.isfinite(value):
                raise ValueError
            percent_bp = int(round(value * 100))
        except (ValueError, OverflowError):
            raise DepositRefused("deposit percent is not a usable number.", "config") from None
    try:
        netuid = int(get("miner", "netuid"))
    except (TypeError, ValueError):
        raise DepositRefused("netuid is missing or not a whole number.", "config") from None
    position = (get("miner", "stake_position", "miner") or "miner").strip().lower()
    if position not in ("miner", "validator"):
        raise DepositRefused("stake_position must be 'miner' or 'validator'.", "config")
    from .proxy_signing import validate_signing
    raw_signing = dict(parser['signing']) if parser.has_section('signing') else None
    if raw_signing and 'delay_blocks' in raw_signing:
        try:
            raw_signing['delay_blocks'] = int(raw_signing['delay_blocks'])
        except ValueError:
            raise DepositRefused('delay_blocks must be an integer', 'config') from None
    signing = validate_signing(raw_signing)
    if signing['mode'] == 'proxy':
        from .proxy_signing import same
        if same(signing['proxy_address'], get('miner', 'coldkey')):
            raise DepositRefused('proxy delegate must differ from real coldkey', 'config')
    if signing['mode'] == 'proxy' and position != 'miner':
        raise DepositRefused('proxy requires stake_position=miner for attribution', 'config')
    assignment_key = get("report", "assignment_signer_public_key") or None
    if assignment_key is not None and not re.fullmatch("[0-9a-f]{64}", assignment_key):
        raise DepositRefused("assignment_signer_public_key must be 64 lowercase hex characters.", "config")
    if get("report", "assignments_url") and assignment_key is None:
        raise DepositRefused("Weekly reporting requires an independently configured assignment_signer_public_key.", "config")
    report_proxy = get("report", "proxy_address") or None
    if report_proxy:
        report_proxy = _address(report_proxy, "Report proxy address")
        if public_key_of(report_proxy) == public_key_of(miner_hotkey):
            raise DepositRefused("Report proxy must differ from miner hotkey", "config")
    return AssistantConfig(
        report_proxy_address=report_proxy,
        signing=signing,
        network=get("miner", "network", "unspecified"),
        endpoint=get("miner", "endpoint"),
        netuid=netuid,
        miner_hotkey=miner_hotkey,
        coldkey=_address(get("miner", "coldkey"), "The coldkey address"),
        wallet_name=get("miner", "wallet_name"),
        hotkey_name=get("miner", "hotkey_name"),
        ark_coldkey=_address(get("ark", "ark_coldkey"), "The Ark address"),
        validator_hotkey=validator,
        mode=mode,
        percent_bp=percent_bp,
        amount_rao=noah("amount_noah"),
        cap_rao=noah("cap_noah"),
        minimum_rao=noah("minimum_noah") or 0,
        reserve_rao=noah("reserve_noah") or 0,
        evidence_file=get("evidence", "file"),
        state_dir=get("state", "dir", "./noah-deposit-state"),
        stake_position=position,
        genesis_hash=(get("miner", "genesis_hash") or None),
        wallet_path=(get("miner", "wallet_path") or None),
        assignments_url=(get("report", "assignments_url") or None),
        assignment_signer_public_key=assignment_key,
        late_joiner_assignments=(get("report", "late_joiner_assignments", "false") or "false").strip().lower() == "true",
        obligation_bp=obligation,
        native_scoring_policy=native_policy,
    )


__all__ = [
    "AssistantConfig",
    "load_config",
    "EXAMPLE",
    "SUGGESTED_PERCENT",
    "WRAPPED_DEPOSIT_NOTICE",
    "STAKE_POSITION_HELP",
]


def binding_config(config):
    """Preserve published legacy-50 identities; bind every changed policy."""
    from dataclasses import asdict
    result = asdict(config)
    # Published main 6337694 predates both policy fields. Its obligation was
    # always 50%; only that exact integer retains the historical identity.
    if type(result.get('obligation_bp')) is int and result['obligation_bp'] == 5000:
        result.pop('obligation_bp')
    if result.get('native_scoring_policy') is None:
        result.pop('native_scoring_policy', None)
    return result
