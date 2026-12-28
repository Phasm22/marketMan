# G-003 post-mortem: RSI2 with broader ETF coverage

2026-12-28 · run records `R-aa37fa2e6c34` (in-sample) and `R-f05004b7ae05` (holdout) · every number quoted
from the ledger and `desk status`/`desk scorecard` tool output.

## What ran

Goal `G-003` (goals/G-003-rsi2-breadth.yaml): hypothesis "Nine liquid ETF sleeves provide enough independent
oversold entries to answer the edge question sooner." Strategy `strategies/rsi2-nine-etfs.yaml`: same RSI2
rule as G-002 (`rsi2 < 10 and close > sma200`, exits `close > sma5`, `max_days: 10`) across nine ETFs — SPY,
QQQ, IWM, TLT, GLD, EFA, XLE, XLF, XLK — all `hindsight: false`. claimed_edge_bps 20, cost_bps 5, idle
benchmark, trial_budget 10, same windows as G-002.

## The verdicts

| Stage | Run | matched_random_null | Required | Passed | Decides |
|---|---|---|---|---|---|
| in_sample | R-aa37fa2e6c34 | 0.99675 | 0.995 | True | True |
| holdout | R-f05004b7ae05 | 0.86825 | 0.95 | False | True |

Goal stage: `failed`. One holdout look burned (desk-wide: 1 of the allowed, expected lucky passes 0.0150).

In-sample record: 1063 trades, exposure 0.1039460020768432, sharpe 0.4970140695977359 vs 0.5544369582382855
(failed, non-deciding), expectancy_bps 17.40085228815566, time_to_answer 749.2567594474652 trades /
11.971281228759393 years.

Holdout record: 342 trades, exposure 0.11155555555555556, expectancy_bps 14.523596550195496, win_rate
0.6286549707602339, payoff 0.7141346357766222, sharpe 0.3416791824751709 vs 0.44408532302171005 (failed,
decides), cagr 0.08743898331606825 vs 0.10773936218786906 (failed, decides), drawdown 0.25570624311844714 vs
0.26946026344178187 (passed, decides), time_to_answer 838.6363433849656 trades / 12.163457593418814 years.

## Why it failed (and why the in-sample pass was the trap)

1. **The in-sample pass was a boundary pass, not a discovery.** 0.99675 vs 0.995 required is a margin of
   0.00175 percentile points — exactly the luck class the desk counts desk-wide in `expected lucky passes`
   (docs/desk/SPEC.md: after the trial rule was fixed, the counter exists precisely because boundary
   in-sample passes happen by chance).
2. **Breadth lifted the in-sample percentile without adding a real edge.** Nine sleeves produced 1063
   in-sample trades against G-002's 280 and pushed the percentile over the bar. The holdout then showed what
   the extra trades were worth: expectancy fell from 17.40085228815566 bps in-sample to 14.523596550195496
   bps out-of-sample, and the percentile collapsed from 0.99675 to 0.86825 — classic in-sample-only fit.
3. **The holdout could not have confirmed the claim even in principle.** Time to answer 12.163457593418814
   years against a holdout of about five years (docs/desk/SPEC-power.md "Problem"); at a 20 bps claim the
   fresh-data gate was never resolvable for this family.
4. **The desk worked as designed.** docs/desk/SPEC-power.md section 1 records this outcome in advance:
   "G-003: holdout already failed cleanly (R-f05004b7ae05). A recorded failure is the desk working as
   designed; the flag marks what the failure was always going to be."

## What the ledger trades show

The holdout book kept the family's shape — win_rate 0.6286549707602339 with payoff 0.7141346357766222 — but
each trade earned less than in-sample (expectancy_bps 14.523596550195496 vs 17.40085228815566), and with
~342 trades over five years the percentile of the strategy among matched-random clones settled at 0.86825,
well under the 0.95 the holdout requires.

## Salvageable or dead

- The goal is **dead as specced**: stage `failed`, its one decisive holdout look burned, and the 20 bps claim
  is unresolvable on this holdout (12.16-year time to answer).
- What survives is the lesson, already encoded in the live gates: a 20 bps claim on daily-bar mean reversion
  is in-sample lottery tickets; breadth alone buys percentile, not edge. Any successor must claim 40 bps
  with pre-2022 published evidence and pass the draft power gate in both windows before spending — see
  docs/desk/SPEC-G-007-reversal.md.
- Open question for TJ: keep G-003 as the `UNDERPOWERED` flag only (its ledger value is the clean holdout
  failure), or retire it from the scorecard?
