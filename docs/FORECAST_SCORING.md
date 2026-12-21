# Forecast scoring

> Forecast scoring is on now, on its own, under the live mode. It does not wait for V2.3. The validator publishes a round each day, and your commits for rounds dated December 5, 2026 and later count toward payment.
>
> Forecast points are paid from scoring day 1370, which starts on December 19, 2026 at 00:00 UTC. Rounds dated December 5, 2026 and later are collected before that day. Every time and date in this guide is UTC.

Miners can forecast how the subnets' emission shares will move. Each day the validator publishes one forecast round. A miner commits a forecast, then reveals it seven days later. The validator scores the reveal against what actually happened. The miners with the largest 7-day edge over two simple baselines earn up to 100 points a day.

This guide gives the exact rules. For commands, see [Miner reports](REPORTS.md#daily-emission-forecasts). Forecast points are an allocation input, like the report bonus. They are not a token payment. Rewards depend on other miners' scores and the final published weights.

Forecast round publication and collection are polled every 30 seconds by a dedicated dispatcher inside the validator. Scoring and epoch maintenance do not postpone these polls. The existing paired-reader checks, assignment signer, immutable documents, collector limits and independent website delivery remain in place.

## When payment starts

- Scoring day 1370 is December 19, 2026. It is the first day that can pay forecast points.
- Day 1370 uses the rounds dated December 5 through December 11, 2026. That is exactly seven rounds.
- A scoring day D uses rounds dated eight days before D or earlier. A round's reveal window closes about eight days after its date, so a later round has not finished.
- Before day 1370 the Mainnet reward is `bonus-20`. Forecast points are 0, even for a perfect forecast.
- On day 1370 the Mainnet reward becomes `bonus-110-split-v1`. The switch is a fixed day, not "the first day a forecast resolves".

Payment on day 1370 needs all seven rounds to resolve and you to have a valid reveal in each. If any round is void, nobody is paid on day 1370. See [void rounds](#void-rounds).

## What a miner can earn

From day 1370 a miner's daily amount has three parts.

| Part | Range | Scaled by maturity? | Needs |
|---|---|---|---|
| Ordinary points | 0 to 100 | Yes (existing rules) | [Ordinary scoring](ORDINARY_SCORING.md) |
| Report part | 0 to 10 | Yes: 10 × maturity | All three assigned reports verified that day |
| Forecast part | 0 to 100 | No | Valid reveals in the latest 7 resolved rounds, and a positive edge |

The most one miner can earn in a day is 100 + 10 + 100 = 210 points.

The report bonus is added on top of the ordinary score. It is not inside the 100-point limit. Up to scoring day 1369 a fully mature miner who earns it can reach 120 points a day (100 plus 20 x maturity).

Things to know:

- **The report part is smaller.** Up to scoring day 1369 the report bonus is 20 × maturity. From day 1370 it is 10 × maturity. The 10 replaces the 20. It is not added to it. At 1% maturity the report part is 0.1 points.
- **The forecast part is not scaled by maturity.** A new miner at 1% maturity can earn the full forecast part.
- **Reports and forecasts are independent.** A missing or failed report does not remove forecast points. If no report can be assigned for a day, the forecast part is still paid.
- **The debt rule applies to each part separately.** With no uncovered debt days, a part is paid in full. On the first uncovered debt day it is halved. From the second it is 0.
- **Neither part carries forward.** Neither changes earnings, deposits, maturity or any later day.
- The forecast part is the number of milli-points divided by 1,000. 100,000 milli-points is 100.000 points.

## The daily round

One forecast round is published for each UTC date R at:

`https://subnet82.com/miner-assignment/forecast/YYYY-MM-DD.json`

The file is signed. The miner CLI checks the signature against the assignment signer public key in your configuration.

A round holds:

- A snapshot block B. It is the first finalized block at or after the assignment template's UTC snapshot time on date R.
- The target block T = B + 50,400. That is about 7 days later at 12 seconds a block.
- The commit window: blocks B up to, but not including, B + 7,200. That is about 24 hours.
- The reveal window: blocks T up to, but not including, T + 7,200. That is about 24 hours.
- The eligible subnets, in increasing order. Root (0) and subnet 82 are never eligible. A round has at most 160 eligible subnets. With more, the round is not opened.

The validator builds a round only while the commit window is still open on the finalized chain and the finalized block is still on date R. If a round is not built that day, that date has no round and is skipped.

Windows are judged by the block number where your transaction is included, not by a clock. Dates in this guide are approximate. The block numbers decide.

For the December 5, 2026 round the published file gives:

| Item | Block |
|---|---|
| Snapshot B | 9,652,101 |
| Commit window | 9,652,101 up to 9,659,301 |
| Target T | 9,702,501 |
| Reveal window | 9,702,501 up to 9,709,701 |

### What you submit

You forecast the share of emission each eligible subnet will have at the target block, in parts per million (ppm). 1,000,000 ppm is 100%. You submit one whole number from 0 through 1,000,000 for every eligible subnet.

1. **Commit.** Inside the commit window you send a 79-byte commitment with `Commitments.set_commitment` on subnet 82. It names the round and holds a hash of your forecast plus a random 16-byte salt.
2. **Reveal.** Inside the reveal window, about 7 days later, you send the forecast itself with the salt. The same hotkey must send both.

The miner CLI prepares and sends both:

```sh
noah-miner report forecast-input --day YYYY-MM-DD --out forecast-input.json --predictions predictions.json
noah-miner report run --schedule report-schedule.json --forecast-file forecast-input.json --yes --allow-mainnet-report
```

- `forecast-input` downloads and verifies the signed round for that UTC date and writes your input file. It signs and sends nothing. `--predictions` is a JSON file mapping subnet IDs to integer ppm; without it the input uses the carry baseline.
- `report run` advances your scheduled reporting, then sends the forecast commit or the reveal. `--yes` authorizes the transactions; without it, a terminal asks you to type SUBMIT. On Mainnet, `--allow-mainnet-report` is required.
- `NOAH_FORECAST_FILE` and `NOAH_FORECAST_JOURNAL_DIR` can be set instead of `--forecast-file` and `--forecast-journal-dir`.

See [Miner reports](REPORTS.md#daily-emission-forecasts) and the [Command guide](COMMANDS.md).

## What counts as a valid reveal

A reveal counts only if every point holds.

- **Right kind of message.** The commit starts with `noah-fct-c1` and is 79 bytes. The reveal starts with `noah-fct-v1`. A report message is never read as a forecast.
- **Right round and subnet.** The commit names subnet 82 and this round's id.
- **Same signer.** Commit and reveal are both successful, finalized `Commitments.set_commitment` calls on subnet 82 from the same hotkey.
- **Hash matches.** The commit's hash covers the exact reveal bytes.
- **Right shape.** Version 1. The reveal is 30 + 3N bytes, where N is the number of eligible subnets in the round. Every value is from 0 through 1,000,000.
- **Right time.** The commit is included in the commit window. The reveal is included in the reveal window. The close block itself is late.

Only the earliest valid commit for a round counts. A later commit never replaces it. The earliest reveal that matches it and falls in the window counts.

Each miner gets one status for each round:

| Status | Meaning |
|---|---|
| `revealed` | Valid commit and valid reveal. This is the only status that counts. |
| `missing` | A valid commit, but no matching reveal in the window. A reveal sent before the window opens is also missing. |
| `late` | A matching reveal, but included after the window closed. |
| `invalid` | A reveal in the window that matches the commit hash but fails a shape check, such as the wrong number of values. A reveal whose hash does not match the commit is not matched at all, and the round is `missing`. |
| `never_committed` | No valid commit inside the commit window. |

Any status other than `revealed` is a missing reveal for the 7-round rule.

## How a round is scored

### Truth and origin shares

Emission share is measured over the eligible subnets only. For one block, a subnet's number is `SubnetTaoInEmission` plus `SubnetExcessTao`. Its share is that number divided by the total over all eligible subnets, floored to ppm.

One share is the average of 20 samples. The samples are taken at one block and every 360 blocks before it, back through 6,840 blocks before it. Each sample is floored to ppm. The average is floored again.

- The **origin share** uses block B. It sets each subnet's group and is the no-change baseline.
- The **truth** uses block T. It is the value forecasts are scored against.

### Groups and the tail

Each eligible subnet goes into a group by its origin share.

| Group | Origin share |
|---|---|
| Large | 10,000 ppm or more (1% or more) |
| Mid | 1,000 ppm up to but not including 10,000 |
| Near-cutoff | 100 ppm up to but not including 1,000 |
| Tail | Below 100 ppm (below 0.01%) |

Everyone must submit a forecast for the tail. The tail is not scored.

### Error

For one subnet, with forecast p and truth t, both in ppm:

    error = |ln((p + 100) / (t + 100))|

The error is counted in micronats (millionths of a nat) and rounded half up for each subnet. The largest possible error is 9,210,440 micronats.

A group's score is the mean error of its subnets. A day's error is the equal average of the large, mid and near-cutoff group scores. Each group counts the same, whatever its size. Group means stay exact fractions, and the day's error is rounded half up once at the end.

### Baselines and the hurdle

Two simple forecasts set the bar a miner must beat.

- **Carry baseline.** It forecasts that every subnet keeps its origin share.
- **Roll-forward baseline.** Each eligible subnet's spot alpha price at block B is capped at 1.0. Prices become shares. The hill gate is applied with its integer rank and exponent. Subnets with emission turned off get 0, and the remaining shares are renormalized. The result is floored to ppm. Miner burn does not cut the share. The roll does not model price moves after B.

The corrected roll is `spot-only-no-burn-integer-v2`. Every round first resolved after this update activates uses it, including already open rounds dated December 14–21, 2026. There is no runtime-date cutoff in the formula. Already resolved rounds dated December 5–13 keep their saved roll, hurdle and scores and are not rescored. Carry, the `min(carry, roll)` hurdle and the scoring formula are unchanged.

An open round's signed document and committed round ID remain unchanged. A newly resolved record has its own `baseline_version` identifying the roll actually used, even when its signed document names `spot-only-integer-v1`. Legacy resolved records without this marker retain their original results. The public feed's protocol version identifies the current roll; its historical rows preserve their saved numbers.

The roll-forward baseline can be unavailable. That happens if the gate rank or exponent is not a whole number of 1 or more, if an eligible subnet is missing from the snapshot data, or if the roll-forward cannot be computed. Then the carry error alone is the hurdle. A chain read that does not complete is different: it makes the round void (see [void rounds](#void-rounds)).

The daily hurdle is the smaller of the carry error and the roll-forward error:

    hurdle = min(carry error, roll-forward error)

### Void rounds

A void round is skipped for everyone. It is not scored. No points are lost or gained. It is not counted as a missing reveal. A round is void when:

- Any of the large, mid or near-cutoff groups has no subnet at the origin block.
- A required emission sample is missing, or a sample's total is 0.
- A required chain read stays incomplete. The validator retries until the finalized chain is 3,600 blocks (about 12 hours) past the end of the reveal window. After that the round is void.

A date with no retained round record is skipped the same way.

## The 7-round rule

Points are computed over the latest 7 resolved rounds dated eight days before the scoring day or earlier. Void rounds do not count. The validator looks back up to 35 dates to find them.

- With fewer than 7 resolved rounds, nobody earns forecast points. The window status is `insufficient_history`.
- A miner needs `revealed` in all 7 rounds. One missing, late, invalid or never-committed round gives 0 for that day.
- A void round is dropped. The window then reaches one round further back, and you need a valid reveal in that round too. If no earlier round exists, the window is short and nobody is paid.
- A round dated R can first help pay a miner on day R + 8 days. A miner whose first round is dated R can first be paid on the scoring day dated R + 14 days, if every reveal is valid.

## Points

For each eligible miner with 7 valid reveals:

    error_7d  = mean of the 7 daily errors
    hurdle_7d = mean of the 7 daily hurdles
    edge      = max(0, hurdle_7d − error_7d)

Both means are rounded half up to micronats.

The best edge is the largest edge among eligible miners with 7 valid reveals. Then:

    points (milli) = floor(100,000 × edge / max(best edge, 50,000))

- A miner whose edge is 0 earns 0.
- The floor of 50,000 micronats (0.05 nats) means a day where nobody beats the baseline by much does not give the best miner 100 points. If the best edge is below 50,000, the best miner earns less than 100.
- Points are never above 100.000. A value outside 0 to 100,000 milli-points is refused, not clamped.
- Copying the carry baseline gives an edge of 0 and earns 0.

### Who counts for the best edge

Only a miner who can be paid sets the best edge:

- The miner holds a seat in that day's calculation and the hotkey of the seat is known.
- The miner has `revealed` in all 7 rounds.

To be paid, the seat must also match a scored seat of that day's calculation: the same UID, hotkey, coldkey and registration block.

Points go to the UID whose hotkey signed the commit and the reveal.

## When no forecast points are paid

The rule fails closed. The validator pays no forecast points when:

- The day is before 1370.
- Fewer than 7 resolved rounds exist.
- A retained round record was altered or does not recompute. Nobody gets forecast points that day. Ordinary points and the report part are still paid.
- Two seats share one hotkey or one UID in the roster. Nobody gets forecast points that day.
- A round has more than 160 eligible subnets. That round is not opened.

A void round is never read as a zero share or a missing reveal.

## Forecast commits and V2.3

From December 17, 2026 at 00:00 UTC, V2.3 adds a daily requirement on Mainnet that uses forecast commits. See [daily requirement](ORDINARY_SCORING.md#daily-requirement).

- Forecast points need a valid reveal in each of the latest 7 resolved rounds. The V2.3 daily requirement needs only a commit each UTC day.
- For the daily requirement, only whether the commit was sent counts. The reveal and the forecast content are not read.
- A void round is skipped for forecast points, but it still requires the commit.
- The commit must be included in the round's commit window and before that UTC day ends at 00:00 UTC. Send it, and the Maintenance Deposit, by 23:55 UTC.

## Worked examples

### Points

The 7-day hurdle is 300,000 micronats. Three eligible miners reveal all 7 rounds.

| Miner | error_7d | edge | Points |
|---|---|---|---|
| A | 200,000 | 100,000 | 100.000 |
| B | 280,000 | 20,000 | 20.000 |
| C | 310,000 | 0 | 0 |

The best edge is 100,000, so A earns 100 × 100,000 / 100,000 = 100 points. B earns 100 × 20,000 / 100,000 = 20 points. C is above the hurdle, so its edge is 0.

Now the same hurdle with a weak best edge.

| Miner | error_7d | edge | Points |
|---|---|---|---|
| A | 270,000 | 30,000 | 60.000 |
| B | 290,000 | 10,000 | 20.000 |

The best edge is 30,000. It is below the floor of 50,000, so the divisor is 50,000. A earns 100 × 30,000 / 50,000 = 60 points. B earns 100 × 10,000 / 50,000 = 20 points.

One error, for scale. A forecast of 300 ppm against a truth of 200 ppm gives |ln(400 / 300)| = 0.287682, which is 287,682 micronats.

### What a day pays

A miner has 40 ordinary points, 50% maturity and 60.000 forecast points. The ordinary 40 is held fixed here to show the two bonus parts.

| Uncovered debt days | Report part | Forecast part | Total |
|---|---|---|---|
| 0 | 5.0 | 60.0 | 105.0 |
| 1 | 2.5 | 30.0 | 72.5 |
| 2 or more | 0 | 0 | 40.0 |

If the same miner's reports did not all verify, the report part is 0 and the total with no debt is 100.0.

### Timeline

A miner commits and reveals every round from December 5, 2026.

| Scoring day | Date (UTC) | Rounds used |
|---|---|---|
| 1370 | December 19, 2026 | December 5 to December 11 |
| 1371 | December 20, 2026 | December 6 to December 12 |
| 1372 | December 21, 2026 | December 7 to December 13 |
| 1373 | December 22, 2026 | December 8 to December 14 |

A miner whose first round is dated December 14, 2026 shows `never_committed` in every earlier round. That miner is withheld until the window holds only rounds from December 14 on. The window's last round must be dated December 20, so the first scoring day that can pay that miner is December 28, 2026, which is day 1379.

If the December 8 round were void, day 1370 would have only six resolved rounds. Nobody would be paid on day 1370. Day 1371 would use December 5, 6, 7, 9, 10, 11 and 12, so a valid reveal in the December 12 round would be needed as well.

## For validator operators

- `NOAH_FORECAST_LANE_ENABLED` is off by default. It is refused unless `NOAH_REPORT_REWARD` is `bonus-110-split-v1`. No other reward pays forecast points.
- The split reward needs V2 points scoring.
- Round publication needs `NOAH_FORECAST_PUBLISH_ROUNDS` with the forecast lane, weekly assignments, report processing and an absolute path to the assignment signing key file. It cannot be combined with an external round signer.
- The switch from `bonus-20` to `bonus-110-split-v1` is a retained boundary file, `report-state/reward-transition-forecast.json`. It must be written before its effective day starts. The validator refuses a boundary that would reprice a day that has started or finished.
- With round publication on, the validator's first round is dated 14 days before the effective day. For day 1370 the first round is dated December 5, 2026.
- The collector only reads the chain. It cannot sign. The scorer reads only retained, re-verified round records.

## Related

- [Miner reports](REPORTS.md)
- [Ordinary scoring](ORDINARY_SCORING.md)
- [Command guide](COMMANDS.md)
