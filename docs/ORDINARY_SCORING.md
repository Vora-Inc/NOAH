# Ordinary scoring: 20 / 40 / 40

> Mainnet used V2.2 (`points-204040-v2-2`, policy/7) for December 8 through December 16, 2026 UTC. V2.3 applies from December 17, 2026 at 00:00 UTC. The current deposit obligation is 10% of the previous UTC day's eligible earnings, and the contribution bonus is 0 at a 10% lifetime ratio and 40 at 15%. Scoring days before 1359 keep the V2.1 (`points-204040-v6`, policy/6) 50% obligation and the bonus of 0 at 50% and 40 at 75%, from November 24, 2026 at 00:00 UTC (scoring day 1345). V2 (`points-204040-v5`, policy/5) remains the policy for its earlier results.
>
> V2.3 (`points-204040-v2-3`, policy/8) applies on Mainnet from December 17, 2026 at 00:00 UTC. December 16 stays on V2.2; older days keep their recorded policies. V2.3 adds the [Maintenance Deposit](#maintenance-deposit), starts a newly registered seat's history on its registration day, and adds a [daily requirement](#daily-requirement): a forecast commit and a Maintenance Deposit every day. Forecast scoring itself is already on under V2.2 and does not wait for V2.3; see [Forecast scoring](FORECAST_SCORING.md).

V2 introduced ordinary 20 / 40 / 40 scoring on Mainnet on November 20, 2026.
V2.1 keeps that scoring structure and, from November 24, 2026 (scoring day 1345), changes which deposits earn credit.
V2.2 keeps that structure and, from December 8, 2026 (scoring day 1359), changes the obligation to 10% and the contribution curve.
V2.3 (`points-204040-v2-3`, policy/8) adds the [Maintenance Deposit](#maintenance-deposit), starts a newly registered seat's history at its [registration day](#re-registration), and adds a [daily requirement](#daily-requirement): a forecast commit and a deposit every day. It applies on Mainnet from December 17, 2026 at 00:00 UTC.
Check the policy in the retained calculation when verifying published weights.

## Joining

Register a miner hotkey normally. There is no upfront NOAH purchase, ten-NOAH
entry deposit, five-NOAH allowance or reserved starter pool in this mode.
An eligible newcomer starts with **0.2 points**: 20 base points at 1% maturity.
It enters the first completed-day calculation with verified identity and history.
Registration alone does not cause immediate payment: publication and the chain's
next applicable epoch must follow. Registration charges and transaction fees remain.

If a miner earns 10 NOAH on December 7, 2026 UTC (day 1358), 1 NOAH-equivalent
becomes due on December 8 (day 1359), assessed at that day's close. Earnings on
December 6 (day 1357) still made 5 NOAH-equivalent due on December 7. No earnings
means no new obligation. Existing debt is not forgiven on a day with no earnings,
and it is not reduced when the rate changes.

## The score

For a miner whose obligation is covered:

    score = (20 base + contribution bonus + consistency bonus) × maturity

| Component | Rule |
|---|---|
| Base | 20 points |
| Contribution | 0 to 40 points, based on cumulative credited contributions divided by cumulative earnings through the previous UTC day |
| Consistency | 0 to 40 points for consecutive earning days with a real payment meeting that day's obligation (50% before scoring day 1359, 10% from day 1359) |
| Maturity | 1% initially, growing with a squared curve to 100% at 90 qualifying earning days |

The final score is **not squared or cubed**. A fully mature miner can earn at most
100 points.

The report bonus is added on top of the ordinary score. It is not inside the 100-point limit. Up to scoring day 1369 a fully mature miner who earns it can reach 120 points a day (100 plus 20 x maturity). From scoring day 1370 (December 19, 2026 UTC) the report part is 10 x maturity and a forecast part of up to 100 is added, so the most is 210.

Weights are proportional to final points, rounded to the chain's
integer weight units. Other validators, consensus and the size of the emission
pool affect actual payments; points are not a promise of a fixed NOAH amount.
Configured owner-seat exclusions remain enforced.

### Contribution bonus

Scoring days before 1359 keep a 50% obligation, with a bonus of 0 at 50% and 40 at 75%. From scoring day 1359 (December 8, 2026 UTC) the current rule is a 10% obligation, with a bonus of 0 at 10% and 40 at 15%. The curve is linear between its
two points and does not rise above 40. Surplus credit still covers future
obligations. The obligation is due the UTC day after the earnings, and that later day chooses the rate. Deposits counted on day 1359 (December 8, 2026 UTC) are the first at 10%: they cover 10% of eligible earnings from day 1358 (December 7, 2026 UTC). Earnings on day 1359 are due at 10% on day 1360 (December 9, 2026 UTC). Deposits counted on day 1358 (December 7) are the last at 50%: they cover 50% of earnings from day 1357 (December 6, 2026 UTC). Earlier unpaid debt is not reduced.

    V2.1 days: bonus = clamp(160 × cumulative credited contributions / cumulative earnings through the previous UTC day − 80, 0, 40)
    V2.2 days: bonus = clamp(800 × cumulative credited contributions / cumulative earnings through the previous UTC day − 80, 0, 40)

Cumulative earnings means everything the miner has earned up to the previous UTC day: the whole amount, not only the share that is owed. Cumulative credited contributions means all credited deposits to date, including today's. Example: lifetime earnings of 1,000 NOAH and credited deposits of 125 NOAH make a 12.5% ratio, which gives 20 points on a V2.2 day.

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
and preserves the streak if there is no debt. On a day with nothing due, the streak stays where it is. It does not go up. Previously earned maturity is
retained after a miss (from the V2.3 effective day, a missed day cuts it: see
[daily requirement](#daily-requirement)). Clearing the first genuine debt can establish the first
qualifying day even when no new earnings are due; it cannot repeatedly mature
a miner on empty days.

### Maintenance Deposit

**Maintenance Deposit.** SN82 NOAH you deposited before the switch to TAO and foreign alpha still counts toward the lifetime contribution line. Once your total contributions (your credited deposits plus pre-switch SN82 NOAH) reach 10% of your lifetime earnings, a positive credited deposit that day, paid in TAO or foreign alpha, keeps your streak going from the December 21, 2026 scoring day (1372). It must remain positive after conversion and integer rounding: at least one NOAH-equivalent rao. Your prepaid balance must still cover the full daily 10% obligation. Contribution credit, the obligation and balance arithmetic are unchanged. Below the 10% line, the full daily deposit is still required to keep the streak.

For a seat registered on or after the V2.3 effective day, only deposits made from its registration day count here. See [Re-registration](#re-registration).

V2.3 (`points-204040-v2-3`, policy/8, rule `maintenance-deposit-10-registration-start-daily-forecast-deposit/1`) adds this
rule from December 17, 2026 at 00:00 UTC on Mainnet; earlier scoring days
keep the V2.2 streak rule. The
original minimum is 1 NOAH-equivalent (1,000,000,000 rao), pinned in the policy,
and remains the minimum for scoring days December 17–20. The December 21
update records `pointsAnyDepositStreakFromDay=1372` in new scoring fixtures;
later days retain that same first day. Fixtures without the field keep the
original V2.3 rule, and earlier days are not rescored. At or above the lifetime
line, the new positive-deposit test also applies on a day with no new obligation;
below the line that day still needs 1 NOAH-equivalent for the daily requirement. The
10% line uses the same end-of-day totals as the contribution bonus. A catch-up
day still needs the full obligation, and a day that ends in debt still resets
the streak.

### Re-registration

V2.3 (policy/8, rule `maintenance-deposit-10-registration-start-daily-forecast-deposit/1`) also starts
a seat's scoring history on its current registration day. This applies on Mainnet from
December 17, 2026 at 00:00 UTC.

- The registration day is the UTC day (00:00 to 24:00 UTC) of the block in
  which the seat's hotkey last registered on SN82, as the chain records it
  (`BlockAtRegistration`).
- If that day is on or after the V2.3 effective day, the seat's history starts
  on that day. Nothing before it counts: no earlier pay, earnings or deposits
  of any kind, no prepaid balance or debt, and no qualified days, streak,
  missed days or last compliant score. On its registration day the seat scores
  the same as a new registration: 0.2 points.
- This applies to every registration on or after the effective day, whether
  the hotkey is new or registering again after a deregistration. It does not
  matter which coldkey owns the hotkey.
- Deposits made on a UTC day before the registration day are not credited,
  including any made while the hotkey was deregistered.
- If a hotkey is deregistered and registers again on the same UTC day, that
  whole day belongs to the new registration: all of that day's pay and
  deposits count for it. Earnings from the previous UTC day create no
  obligation for it. Its earnings on the registration day are due the next UTC
  day as usual.
- Seats registered before the V2.3 effective day keep their full history. No
  earlier scoring day is recalculated.

Register first, then deposit. A deposit made on a UTC day before your hotkey's
current registration day earns nothing for that registration.

### Daily requirement

V2.3 (policy/8, rule `maintenance-deposit-10-registration-start-daily-forecast-deposit/1`)
also asks every seat to do two things on every UTC day. This applies on Mainnet from
December 17, 2026 at 00:00 UTC.

From the V2.3 effective day on, on every UTC day after the seat's current
registration day, the seat must do both:

- **Forecast commit.** Send an on-time forecast commit for that day's forecast
  round: a successful, finalized `noah-fct-c1` commit from the seat's hotkey on
  SN82 that names that day's round. It must be included inside the round's
  commit window, which opens at the round's snapshot block, and before this UTC
  day ends at 00:00 UTC. A commit included before the round's snapshot block is
  early and does not count. Only whether the commit was sent counts. The reveal
  and the forecast's accuracy do not matter here, and the forecast round's own
  commit window and reward are unchanged.
- **Deposit.** Make a real deposit that UTC day, in TAO or foreign alpha: at
  least the full obligation, or 1 NOAH-equivalent (1,000,000,000 rao) once your
  contributions reach the 10% line, as in the
  [Maintenance Deposit](#maintenance-deposit). On a day with nothing due, at
  least 1 NOAH-equivalent. A catch-up day needs the full obligation.

To send the forecast commit, use the commands in [Commands](COMMANDS.md).

Prepaid credit does not count for either part.

- **Registration day.** The current registration day itself has no requirement.
  The first requirement day is the next UTC day.
- **Missed day.** A day missing either part, or both, cuts the seat's maturity
  to at most 80% of its maturity before that day. The seat moves back along the
  maturity curve to the most qualifying days whose maturity is no more than
  that, rounded down. That day is scored at the cut maturity. From there the
  seat rebuilds maturity normally, one qualifying day at a time. Each missed
  day cuts again. A seat already at the curve's lowest maturity (1%) stays there.
  The cut is 20% or slightly more, because it rounds down along the curve. The
  cut changes maturity only. The streak follows the deposit rules as before.

  | Missed days in a row, from 100% maturity (90 qualifying days) | Qualifying days | Maturity |
  |---|---|---|
  | 1 | 80 | 79.0026% |
  | 2 | 71 | 62.2422% |
  | 3 | 63 | 49.0439% |

- **Debt day.** A day that ends in debt is scored as before (half of the last
  compliant score, then 0). It is also a missed day and takes the cut.
- **No round.** If no round document was accepted for a day (a document is
  accepted only after its signature and chain checks pass), the forecast part
  is skipped for everyone that day. The Maintenance Deposit part still applies.
  A round that is later found void still counts: only whether the commit was
  sent matters. A round document that arrives after "no round" was saved for
  its date is refused, and the operator's monitor reports it. The saved "no
  round" stands.

Validators read the commits from the chain through the forecast lane, so V2.3
scoring needs the forecast lane switched on and a source of round documents. A
day is scored only once its commits for that day's round are recorded; until
then it is retried, never scored as if nobody committed. A day is treated as
having no round only once the chain reaches 00:00 UTC two days after that day
began (24 hours after it ended), so a day with no round can take up to a day
longer to score.

Send both your forecast commit and your deposit by 23:55 UTC every day.
Anything included in a block after 00:00 UTC counts for the next UTC day.

## Debt, prepayment and catch-up examples

On a V2.2 day (December 8 through December 16, 2026 UTC):

- Earn 100, deposit 10: the obligation is covered. Normal scoring applies;
  the payment can count toward the daily streak.
- Earn 100, deposit 20: 10 covers the obligation and 10 remains prepaid.
  If the next day's obligation is 10 and nothing is deposited, there is no
  debt penalty, but that day's missing actual payment resets the streak.
- Have no prepaid credit and leave 10 due: the first uncovered day receives
  **half the last compliant score**, with no new bonuses. A second consecutive
  uncovered day receives **zero**, even if no additional earnings arrived.
- Pay only part of the debt: the uncovered-day count does not reset.
- Pay all outstanding debt: normal scoring resumes with earned maturity and
  current contribution credit. The old streak is not restored. The catch-up
  day starts a new streak only if new earnings are due and the actual payment
  also meets that day's obligation.

A part payment that leaves debt still counts as an uncovered day. If you pay
part of your debt on your second uncovered day, that day still scores zero.
Only paying all outstanding debt ends the debt days.

On a V2.1 day before scoring day 1359, the same 100 of earnings made 50 due.
Depositing 50 covered that day; depositing 100 left 50 prepaid.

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
Keeping stake in your own wallet does not count. From November 24, 2026, only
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
