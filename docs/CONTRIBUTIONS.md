> Mainnet used V2.2 (`points-204040-v2-2`, policy/7) for December 8 through December 16, 2026 UTC. V2.3 applies from December 17, 2026 at 00:00 UTC. The current deposit obligation is 10% of the previous UTC day's eligible earnings, and the contribution bonus is 0 at a 10% lifetime ratio and 40 at 15%. Scoring days before 1359 keep the V2.1 (`points-204040-v6`, policy/6) 50% obligation and the bonus of 0 at 50% and 40 at 75%, from November 24, 2026 at 00:00 UTC (scoring day 1345). V2 (`points-204040-v5`, policy/5) remains the policy for its earlier results.
>
> V2.3 (`points-204040-v2-3`, policy/8) applies on Mainnet from December 17, 2026 at 00:00 UTC. December 16 stays on V2.2; older days keep their recorded policies. V2.3 adds the [Maintenance Deposit](ORDINARY_SCORING.md#maintenance-deposit), starts a newly registered seat's history on its registration day, and adds a [daily requirement](ORDINARY_SCORING.md#daily-requirement): a forecast commit and a Maintenance Deposit every day. Forecast scoring itself is already on under V2.2 and does not wait for V2.3; see [Forecast scoring](FORECAST_SCORING.md).

> [Older contribution rules](LEGACY_CONTRIBUTIONS.md) remain available for historical replay.

# Contribution rules

> **Current Mainnet entry policy:** V2.3 uses ordinary onboarding without an upfront NOAH purchase, Ark entry deposit or starter pool. Registration fees and the 10% ongoing contribution rule apply.

A Noah contribution transfers ownership of staked tokens to the Ark. Staking
tokens to the Ark Validator while retaining them in your own wallet does not
count. The validator checks both the transfer and the stake received.

## Address map

| Address | Role |
|---|---|
| Your coldkey | Owns the funds you contribute |
| Your miner hotkey | Identifies the miner that should receive scoring credit |
| Ark coldkey | Receives ownership of the contributed stake |
| Ark Validator hotkey | Required delegation for the stake arriving in the Ark |

### Mainnet addresses: Subnet 82

| Purpose | Public address |
|---|---|
| Ark receiving coldkey | `5EL1nNebm9e3iKBz3G8vELKYqYVWN4iyda8a79esydKBsba3` |
| Required Ark Validator hotkey | `5DLQGc9DoabXWGp4s4vktHyGEA3itg8twResPfDZ4qw8RZJV` |

These addresses are also listed in the
[mainnet address reference](reference/WALLET_ADDRESSES.md). Check them against
current chain records and the official Noah website before sending.

The recipient is the Ark receiving coldkey, **not** the Ark Validator's
controlling multisig. The delegation destination is the Ark Validator hotkey,
**not** the Noah scoring validator. These addresses apply only to Finney
mainnet; never copy them into a configuration for another chain.

The [on-chain address reference](reference/WALLET_ADDRESSES.md#on-chain-ark-reference)
is a field in Noah's subnet profile. It identifies the existing Ark recipient;
it does not turn the Ark into a subnet or give the owner control over its funds.

## What the validator checks

A qualifying contribution must arrive at the official Ark coldkey,
delegated to the designated Ark Validator, and be attributable to an eligible
miner. The reader uses chain events and, where needed, the transaction's
contents to establish those facts.

The destination delegation is the requirement. The source stake does not
necessarily have to be delegated to the Ark Validator already: a transfer
that changes both ownership and staking hotkey can arrive with the required
delegation.

A transfer to the Ark under the wrong validator is still a real receipt, but
it earns no qualifying mining credit. Every contribution must identify its
miner, even when a wallet has only one miner.
An unnamed deposit receives no mining credit.

## Ordinary onboarding and ongoing contributions

Under ordinary scoring, a new miner starts with 0.2 points and no
entry deposit or starter pool. Its actual earnings create the contribution
obligation the next UTC day. Scoring days before 1359 keep a 50% obligation, with a bonus of 0 at 50% and 40 at 75%. From scoring day 1359 (December 8, 2026 UTC) the current rule is a 10% obligation, with a bonus of 0 at 10% and 40 at 15%. The obligation is due the UTC day after the earnings, and that later day chooses the rate. Deposits counted on day 1359 (December 8, 2026 UTC) are the first at 10%: they cover 10% of eligible earnings from day 1358 (December 7, 2026 UTC). Earnings on day 1359 are due at 10% on day 1360 (December 9, 2026 UTC). Deposits counted on day 1358 (December 7) are the last at 50%: they cover 50% of earnings from day 1357 (December 6, 2026 UTC). Earlier unpaid debt is not reduced. Qualifying foreign alpha and root TAO can satisfy it. From November 24, 2026
at 00:00 UTC, V2.1 and V2.2 give SN82 NOAH deposits zero miner credit and no deposit
penalty. Existing prepaid balances carry forward. Read [ordinary scoring](ORDINARY_SCORING.md)
for conversion, bonuses, prepayment, debt and catch-up rules.

Historical entry amounts, consumed receipts and balances retain their frozen
migration treatment. They are not new deposits and cannot be counted twice.
The historical snapshot is an accounting record, not an active allocation pool.

## Shared wallets

When several miner hotkeys share a coldkey, their credit must remain separate.
A receipt identifying one miner does not credit its neighbors. An unidentified
receipt is not evidence that every miner in the wallet contributed.

The current parser supports two attribution mechanisms:

| Mechanism | How the miner is identified |
|---|---|
| `transfer_stake_and_hotkey` | The transfer event's `origin_hotkey`, with ownership checked |
| Top-level `utility.batch_all` containing `transfer_stake` and `system.remark_with_event` | A validated 32-byte miner hotkey in the remark, with ownership checked |

The current reader marks newly read unnamed deposits as uncredited, including
for wallets with only one miner. A legacy database row without attribution
metadata can still use a compatibility path that matches its stored hotkey.
Operators must review those old records when upgrading; changing the reader
does not automatically correct historical rows. Use a transaction that
identifies your miner, whether the wallet has one seat or several.

These describe reader behavior, not complete wallet instructions. The first
mechanism can preserve attribution inside a wrapper because the identity is
in the event itself. The second depends on parsing the top-level batch and
does not establish general support for nested proxy or multisig transactions.
A guided, rehearsed participant flow is still required before recommending
those paths.

## Advance contributions and catch-up

Unused coverage is held for future earnings without a cap or expiry. If you
already have a shortfall, surplus contributions repay it before becoming
advance coverage. No contribution can be spent twice in this accounting.

For example, under the current 10% rule, 100 NOAH of eligible earnings creates
a 10 NOAH obligation. Qualifying contributions worth 30 NOAH-equivalent leave
20 available for later obligations. A first contribution of 4 NOAH-equivalent
leaves a 6 NOAH shortfall, and a later contribution of 6 clears it. On a V2.1
day before scoring day 1359, the same 100 of earnings created a 50 NOAH
obligation. These examples exclude any preserved legacy entry credit and
assume no other earnings or deposits in the interval.

That is the coverage calculation. Your score also depends on maturity, cumulative contribution and
streak history. Clearing a debt does not turn every previous missed day into
an on-time contribution. The [scoring guide](SCORING.md) separates those parts.
See [Maintenance Deposit](ORDINARY_SCORING.md#maintenance-deposit) and the [daily requirement](ORDINARY_SCORING.md#daily-requirement). From December 17, 2026 UTC, a deposit made before your hotkey's current registration day earns nothing for that registration. Register first, then deposit.

## Other subnet tokens and root TAO

V2.1 and V2.2 accept attributed eligible foreign alpha and root TAO. SN82 NOAH
receipts remain visible in raw deposit history and earn zero new credit. Foreign/root value is converted once to NOAH-equivalent using the
verified block immediately before its receipt, applying the lower of the
foreign/NOAH EMA ratio and spot-price ratio. Root TAO has a one-TAO numerator.
See [the complete valuation rule](ORDINARY_SCORING.md#which-tokens-count).
Historical accepted credits are preserved rather than repriced.

If a historical price read is temporarily unavailable, input preparation retries
that same block after waits of 1, 5, 15 and 30 seconds. References already
completed in the current pass stay authenticated in memory. Every retry still
requires both readers and the same finalized block; no later price or substitute
credit is used. Exhausted retries stop preparation without publishing a guessed
score. Only recognized transport failures enter this retry. Disagreement, unverified
data and semantic price refusals still fail
closed. A process restart reauthenticates the references.

## Checking a receipt

Check the actual stake amount received, not just a displayed TAO-equivalent
transfer amount. The reader joins the transfer and stake events from the
transaction to establish ownership and the received alpha amount.

Keep the transaction identifier and the miner hotkey it was intended to
credit. The [deposit helper](../noah/deposits/assistant/USAGE.md) can track its own sends,
but its credited status compares supplied totals rather than proving which
individual receipt earned the credit. Once daily input
and score files are available, [recompute the score](VERIFYING_SCORES.md)
and compare the recorded receipt with the chain.

Read the [deposit notices](DEPOSIT_NOTICES.md) before transferring stake.
