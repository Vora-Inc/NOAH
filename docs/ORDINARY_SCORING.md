# Ordinary scoring: 20 / 40 / 40

> Mainnet uses V2.1 (`points-204040-v6`, policy/6) from November 24, 2026 at 00:00 UTC (scoring day 1345). V2 (`points-204040-v5`, policy/5) remains the policy for its earlier results.

V2 introduced ordinary 20 / 40 / 40 scoring on Mainnet on November 20, 2026.
V2.1 keeps that scoring structure and changes which deposits earn credit.
Check the policy in the retained calculation when verifying published weights.

## Joining

Register a miner hotkey normally. There is no upfront NOAH purchase, ten-NOAH
entry deposit, five-NOAH allowance or reserved starter pool in this mode.
An eligible newcomer starts with **0.2 points**: 20 base points at 1% maturity.
It enters the first completed-day calculation with verified identity and history.
Registration alone does not cause immediate payment: publication and the chain's
next applicable epoch must follow. Registration charges and transaction fees remain.

If a miner actually earns 10 NOAH on Monday UTC, 5 NOAH-equivalent becomes due
on Tuesday UTC, assessed at Tuesday's close. No earnings means no new obligation.
Existing debt is not forgiven on a day with no earnings.

## The score

For a miner whose obligation is covered:

    score = (20 base + contribution bonus + consistency bonus) × maturity

| Component | Rule |
|---|---|
| Base | 20 points |
| Contribution | 0 to 40 points, based on cumulative credited contributions divided by cumulative earnings already due |
| Consistency | 0 to 40 points for consecutive earning days with a real payment meeting that day's obligation (50% on V2.1 days, 10% from the V2.2 switch day) |
| Maturity | 1% initially, growing with a squared curve to 100% at 90 qualifying earning days |

The final score is **not squared or cubed**. A fully mature miner can earn at most
100 points. Weights are proportional to final points, rounded to the chain's
integer weight units. Other validators, consensus and the size of the emission
pool affect actual payments; points are not a promise of a fixed NOAH amount.
Configured owner-seat exclusions remain enforced.

### Contribution bonus

V2.1 days: 50% obligation, bonus 0 at 50% / 40 at 75%. From the V2.2 switch
day: 10% obligation, bonus 0 at 10% / 40 at 15%. The curve is linear between its
two points and does not rise above 40. Surplus credit still covers future
obligations.

    V2.1 days: bonus = clamp(160 × cumulative credited contributions / due earnings − 80, 0, 40)
    V2.2 days: bonus = clamp(800 × cumulative credited contributions / due earnings − 80, 0, 40)

For example, a 60% ratio gives 16 points on a V2.1 day, and a 12.5% ratio gives
20 points on a V2.2 day. Nothing else in the formula changes at the V2.2 switch.

The ratio uses credited ongoing contributions, including qualifying foreign
receipts. Historical entry tokens already excluded by migration are not counted
again. The migration balance adjustment is not a new deposit or bonus credit.
There is no bonus when the denominator is zero.

### Consistency and maturity are separate

    consistency = 40 × (min(consecutive qualifying payments, 30) / 30)²
    maturity = 0.01 + 0.99 × (min(max(qualifying days − 1, 0), 89) / 89)²

A 15-day payment streak earns 10 consistency points; 30 days earns 40.
Day zero and the first qualifying earning day have 1% maturity; qualifying day
90 reaches 100%. These are earning/compliance days, not simply calendar age.

Prepaid coverage can advance maturity on a day with positive earnings. Prepaid
coverage does not count as an actual payment toward the consistency streak.
An earning day without a real payment of at least
the new daily obligation resets the consistency streak, even if prepaid credit
covers the obligation. A zero-new-earnings day adds no streak or maturity day
and preserves the streak if there is no debt. Previously earned maturity is
retained after a miss. Clearing the first genuine debt can establish the first
qualifying day even when no new earnings are due; it cannot repeatedly mature
a miner on empty days.

## Debt, prepayment and catch-up examples

- Earn 100, deposit 50: the obligation is covered. Normal scoring applies;
  the payment can count toward the daily streak.
- Earn 100, deposit 100: 50 covers the obligation and 50 remains prepaid.
  If the next day's obligation is 50 and nothing is deposited, there is no
  debt penalty, but that day's missing actual payment resets the streak.
- Have no prepaid credit and leave 50 due: the first uncovered day receives
  **half the last compliant score**, with no new bonuses. A second consecutive
  uncovered day receives **zero**, even if no additional earnings arrived.
- Pay only part of the debt: the uncovered-day count does not reset.
- Pay all outstanding debt: normal scoring resumes with earned maturity and
  current contribution credit. The old streak is not restored. The catch-up
  day starts a new streak only if new earnings are due and the actual payment
  also meets that day's obligation.

A daily calculation and successful chain publication must occur for these
changes to affect rewards. A score of zero in a preview is not immediate proof
of zero chain emissions. Without a reserved pool, a new miner's percentage also
depends on other scores. If all other miners score zero, a small positive score
can receive a large share; the 0.2 starting score is not an absolute payout cap.

## Which tokens count

**Since November 24, 2026 at 00:00 UTC, SN82 NOAH deposited into
the Ark earns zero miner credit and carries no deposit penalty.** V2.1 carries
forward prepaid balances and debt and removes historical SN82 NOAH once from
the lifetime deposits used for the contribution bonus. Earlier V2 results
retain their original policy, under which attributed NOAH counted one-for-one. Tokens must actually reach the
Ark with the required Ark Validator delegation and miner attribution.
Keeping stake in your own wallet does not count. From the switch day, only
qualifying foreign alpha and root TAO add new credit. The validator continues to
record raw SN82 NOAH receipts for audit. The existing first missed day still
uses half of the last compliant score, even when that score came from V2.
The second consecutive missed day receives zero.

Foreign and root receipts use
the existing authenticated parent-block EMA conversion and spot-price safeguard:

    credited NOAH-equivalent = received amount × min(foreign EMA / NOAH EMA,
                                                     foreign spot / NOAH spot)

The reference is the finalized block immediately before the deposit. Root TAO
has a price numerator of one TAO. The selected chain EMA source is pinned by
the preserved pricing policy. There is no separate root-token bonus, no native
matching requirement and no change to the predecessor EMA policy in this update.
Credit requires an eligible asset and the required verification. Records must
retain the evidence and status of unsupported or unverifiable receipts.
Missing/contradictory required evidence prevents
a new verified daily calculation; it does not silently erase debt or invent prices.

Historical accepted credits and balances retain their migration treatment.
The historical entry snapshot remains necessary to prevent lost or double-counted
credit. Old source files and historical examples do not activate a starter pool.

## Publication and outages

The validator calculates daily scores from finalized records, collects history
throughout the day and refreshes the verified daily weights each epoch. Refreshing
weights is not recalculating scores. Verified weights may be refreshed within the
approved 24-hour daily-publication outage limit, subject to identity and evidence
checks. No new refresh is authorized after expiry. Recovery can still verify an
already submitted transaction included after midnight; that does not extend the
send deadline. Unknown transactions remain a refusal, not an assumed success.

If the validator misses several daily publications, it still verifies every missed
complete day and preserves its earnings, deposits, debt, maturity and streak
accounting. Older days receive an explicit **accounted, not published** record;
only the latest fully completed day's verified scores are sent to the chain.
These records are not publication receipts. Incomplete history, disagreement
between the scorers or an unresolved transaction stops catch-up.

For example, a validator catching up on Wednesday verifies Monday and Tuesday
using the original dates of earnings and deposits, then publishes Tuesday's
scores. It does not apply Monday's old weights to Wednesday's chain or pretend
Monday's publication happened. This preserves accounting; it cannot retroactively
recreate rewards missed while the validator was unavailable.

No new research-work bonus is implemented here. That would require a separate
specified, reviewed rule. See [validator setup](VALIDATOR_QUICKSTART.md) and
[verification](VERIFYING_SCORES.md).
