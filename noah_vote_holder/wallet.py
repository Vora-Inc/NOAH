"""Interactive direct wallet submission on Bittensor Finney."""

from __future__ import annotations

import hashlib
import re
from contextlib import suppress

from noah_vote.address import check_address

from .bundle import Ballot, VoteError

FINNEY_RPC = "wss://entrypoint-finney.opentensor.ai:443"
ERA_PERIOD = 16
_HASH = re.compile(r"0x[0-9a-f]{64}")
_WALLET_NAME = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*")


class UnknownVoteOutcome(Exception):
    """Sending was attempted but its exact outcome could not be established."""


def _connect(wallet_name, wallet_path):
    try:
        from async_substrate_interface import SubstrateInterface
        from bittensor import Wallet
        from noah.chain.genesis_times import MAINNET_GENESIS_HASH
        from noah.deposits.deposit_submission import BytesConvertingSigner
    except ImportError as err:
        raise VoteError("Install the public NOAH wallet dependencies before casting.") from err
    wallet = Wallet(name=wallet_name, **({"path": wallet_path} if wallet_path else {}))
    chain = SubstrateInterface(url=FINNEY_RPC, auto_discover=False,
                               max_retries=0, retry_timeout=60.0)
    return chain, wallet, MAINNET_GENESIS_HASH, BytesConvertingSigner


def _assert_open(chain, genesis: str, ballot: Ballot) -> None:
    if chain.get_block_hash(0) != genesis:
        raise VoteError("The connected chain is not Bittensor Finney.")
    finalized = chain.get_block_number(chain.get_chain_finalised_head())
    best = chain.get_block_number(chain.get_chain_head())
    proposal = ballot.proposal
    if type(best) is not int or type(finalized) is not int or not ballot.block <= finalized <= best:
        raise VoteError("The chain endpoint has not finalized the block shown in the ballot.")
    if finalized < proposal.open_block or best >= proposal.close_block:
        raise VoteError("The ballot is outside the current submission window.")


def _hex(value):
    return "0x" + value.hex() if isinstance(value, bytes) else str(value).lower()


def _fee(chain, call, public_key, era):
    info = chain.get_payment_info(call=call, keypair=public_key, era=era)
    fee = info.get("partial_fee", info.get("partialFee"))
    if type(fee) is not int or fee < 0:
        raise VoteError("The chain returned an invalid transaction fee.")
    return fee


def _coldkey_address(key) -> str:
    crypto_type = getattr(key, "crypto_type", None)
    if type(crypto_type) is not int or crypto_type != 1:  # Bittensor Wallet SR25519
        raise VoteError("Direct voting requires an SR25519 Bittensor coldkey.")
    return check_address(key.ss58_address)


def _matching_remark(receipt, address: str, remark: str) -> bool:
    expected_hash = "0x" + hashlib.blake2b(remark.encode("ascii"), digest_size=32).hexdigest()
    for item in receipt.triggered_events:
        event = getattr(item, "value", item)
        event = event.get("event", event)
        if (event.get("module_id"), event.get("event_id")) != ("System", "Remarked"):
            continue
        attributes = event.get("attributes")
        if (isinstance(attributes, dict) and attributes.get("sender") == address
                and _hex(attributes.get("hash")) == expected_hash):
            return True
    return False


def _submit(chain, signed, tx_hash: str, ballot: Ballot, address: str, remark: str):
    try:
        receipt = chain.submit_extrinsic(signed, wait_for_finalization=True)
        if _hex(receipt.extrinsic_hash) != tx_hash or not receipt.finalized:
            raise ValueError("receipt identity or finality could not be established")
        block = chain.get_block_number(receipt.block_hash)
        if (type(block) is not int
                or chain.get_block_hash(block) != receipt.block_hash):
            raise ValueError("block receipt could not be matched")
        if receipt.is_success is False:
            raise VoteError(f"Transaction finalized in block {block} with a failed call.")
        if receipt.is_success is not True or not _matching_remark(receipt, address, remark):
            raise ValueError("the expected finalized remark was not verified")
    except VoteError:
        raise
    except (Exception, KeyboardInterrupt) as err:
        raise UnknownVoteOutcome(
            f"Vote outcome unknown for {tx_hash}. Check finalized history before trying again."
        ) from err
    if not ballot.proposal.in_window(block):
        raise VoteError(f"The remark finalized in block {block}, outside the ballot window.")
    print(f"Vote finalized in block {block}: {tx_hash}")


def cast(ballot: Ballot, remark: str, wallet_name: str, wallet_path: str | None,
         still_current) -> None:
    if not _WALLET_NAME.fullmatch(wallet_name):
        raise VoteError("Enter a Bittensor wallet name, or use --wallet-path for its directory.")
    chain = None
    try:
        chain, wallet, genesis, wrap_signer = _connect(wallet_name, wallet_path)
        _assert_open(chain, genesis, ballot)
        public_key = wallet.coldkeypub
        address = _coldkey_address(public_key)
        if address in ballot.proposal.excluded_coldkeys:
            raise VoteError("This wallet is listed among the ballot's exclusions.")
        call_params = {"call_module": "System", "call_function": "remark_with_event",
                       "call_params": {"remark": remark.encode("ascii")}}
        call = chain.compose_call(**call_params)
        era = {"period": ERA_PERIOD}
        fee = _fee(chain, call, public_key, era)
        print("Network: Bittensor Finney · subnet 82")
        print(f"Voting coldkey: {address}")
        print(f"Estimated network fee: {fee} rao")
        print("The vote becomes public. Inclusion after close can incur a fee without counting.")
        proposal_id = ballot.proposal.proposal_id
        if input(f"Type {proposal_id} to approve this transaction: ") != proposal_id:
            raise VoteError("Vote cancelled before signing.")
        ballot = still_current()
        _assert_open(chain, genesis, ballot)
        key = wallet.coldkey
        if _coldkey_address(key) != address:
            raise VoteError("The unlocked coldkey does not match the reviewed wallet.")
        _assert_open(chain, genesis, ballot)
        # Always compose using current runtime metadata after the operator's approval.
        call = chain.compose_call(**call_params)
        if _fee(chain, call, public_key, era) > fee:
            raise VoteError("The fee estimate changed. Preview a new transaction before approving.")
        signed = chain.create_signed_extrinsic(call=call, keypair=wrap_signer(key), era=era)
        tx_hash = _hex(signed.extrinsic_hash)
        if not _HASH.fullmatch(tx_hash):
            raise VoteError("The SDK did not provide a transaction hash.")
        _assert_open(chain, genesis, ballot)
        print(f"Submitting once: {tx_hash}", flush=True)
        _submit(chain, signed, tx_hash, ballot, address, remark)
    except (VoteError, UnknownVoteOutcome, EOFError):
        raise
    except KeyboardInterrupt as err:
        raise VoteError("Vote cancelled before submission.") from err
    except Exception as err:
        raise VoteError("Wallet or chain preflight failed before submission.") from err
    finally:
        if chain is not None:
            with suppress(Exception):
                chain.close()
