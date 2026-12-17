# Mainnet miner participation

> Mainnet used V2.2 (`points-204040-v2-2`, policy/7) for December 8 through December 16, 2026 UTC. V2.3 applies from December 17, 2026 at 00:00 UTC. The current deposit obligation is 10% of the previous UTC day's eligible earnings, and the contribution bonus is 0 at a 10% lifetime ratio and 40 at 15%. Scoring days before 1359 keep the V2.1 (`points-204040-v6`, policy/6) 50% obligation and the bonus of 0 at 50% and 40 at 75%, from November 24, 2026 at 00:00 UTC (scoring day 1345). V2 (`points-204040-v5`, policy/5) remains the policy for its earlier results.
>
> V2.3 (`points-204040-v2-3`, policy/8) applies on Mainnet from December 17, 2026 at 00:00 UTC. December 16 stays on V2.2; older days keep their recorded policies. V2.3 adds the [Maintenance Deposit](ORDINARY_SCORING.md#maintenance-deposit), starts a newly registered seat's history on its registration day, and adds a [daily requirement](ORDINARY_SCORING.md#daily-requirement): a forecast commit and a Maintenance Deposit every day. Forecast scoring itself is already on under V2.2 and does not wait for V2.3; see [Forecast scoring](FORECAST_SCORING.md).

Under V2.2, register a hotkey, maintain control of its owning coldkey,
and make correctly attributed contributions against actual earnings. No upfront
NOAH purchase or entry deposit is required. The initial score is 0.2 points;
verified daily calculations, publication and chain consensus determine rewards.

The target is a share of eligible earnings received on the previous UTC day.
Scoring days before 1359 keep a 50% obligation, with a bonus of 0 at 50% and 40 at 75%. From scoring day 1359 (December 8, 2026 UTC) the current rule is a 10% obligation, with a bonus of 0 at 10% and 40 at 15%.
The obligation is due the UTC day after the earnings, and that later day chooses the rate. Deposits counted on day 1359 (December 8, 2026 UTC) are the first at 10%: they cover 10% of eligible earnings from day 1358 (December 7, 2026 UTC). Earnings on day 1359 are due at 10% on day 1360 (December 9, 2026 UTC). Deposits counted on day 1358 (December 7) are the last at 50%: they cover 50% of earnings from day 1357 (December 6, 2026 UTC). Earlier unpaid debt is not reduced.
Eligible foreign subnet tokens, root TAO or a mixture can satisfy it after
receipt verification and valuation. SN82 NOAH earns zero miner credit. Registration collateral
and its return are separate from earnings. Contributed assets belong to the Ark;
read the [deposit notices](DEPOSIT_NOTICES.md) before sending.

## V2.3 (effective December 17, 2026 UTC)

From December 17, 2026 at 00:00 UTC, V2.3 adds three rules on Mainnet:

1. A seat registered on or after the effective day starts fresh on its registration day. Earlier maturity, streak, missed days, earnings, deposits, prepaid balance and debt do not carry over, and deposits made before that registration day are not credited. Register first, then deposit. Seats registered earlier keep their history.
2. On every UTC day after its registration day, a seat must send an on-time forecast commit for that day's round and make a Maintenance Deposit that day. Only whether the commit was sent counts. Prepaid credit covers neither part. Send both by 23:55 UTC; 00:00 UTC is the cutoff.
3. Each missed day cuts maturity by about 20% (slightly more, because it rounds down along the curve). The cuts stack.

See [daily requirement](ORDINARY_SCORING.md#daily-requirement).

Read [ordinary scoring](ORDINARY_SCORING.md) for the complete rules,
[the miner quickstart](MINER_QUICKSTART.md) to participate, and
[contribution attribution](CONTRIBUTIONS.md) to avoid an uncredited payment.
Older policy descriptions
are retained in [historical participation](LEGACY_PARTICIPATION.md).
