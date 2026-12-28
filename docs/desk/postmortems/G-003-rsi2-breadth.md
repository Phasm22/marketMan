# G-003 post-mortem: RSI2 with broader ETF coverage

2026-12-28 · run records `R-aa37fa2e6c34` (in-sample) and `R-f05004b7ae05` (holdout) · every number is quoted
from `desk status` / `desk scorecard --json` tool output of 2026-12-28 (excerpts in the card brief's Facts
appendix; full-precision values were read by the desk agent from those outputs and were NOT re-verified in
review — see the README's provenance note).

## What ran

Goal `G-003` (goals/G-003-rsi2-breadth.yaml): hypothesis "Nine liquid ETF sleeves provide enough independent
oversold entries to answer the edge question sooner." Strategy `strategies/rsi2-nine-etfs.yaml`: same RSI2
rule as G-002 (`rsi2 < 10 and close > sma200`, exits `close > sma5`, 10-session cap) across nine ETFs — SPY,
QQQ, IWM, TLT, GLD, EFA, XLE, XLF, XLK — all `hindsight: false`. claimed_edge_bps 20, cost_bps 5, idle
benchmark, trial_budget 10, same windows as G-002.

## The verdicts

| Stage | Run | matched_random_null | Required | Passed | Decides |
|---|---|---|---|---|---|
| in_sample | R-aa37fa2e6c34 | 0.99675 | 0.995 | True | True |
| holdout | R-f05004b7ae05 | 0.86825 | 0.95 | False | True |

Goal stage: `failed`. Holdout looks burned: 1 and the desk-wide expected lucky passes 0.0150 are quoted
from the scorecard output (appendix-sourced, not re-verified in review — see the README's provenance
note); 0.0150 is the desk's standing allowance for chance in-sample passes — see the caveat below.

In-sample record: 1063 trades, exposure 0.1039460020768432, sharpe 0.4970140695977359 vs 0.5544369582382855
(failed, non-deciding), expectancy_bps 17.40085228815566, time_to_answer 749.2567594474652 trades /
11.971281228759393 years.

Holdout record: 342 trades, exposure 0.11155555555555556, expectancy_bps 14.523596550195496, win_rate
0.6286549707602339, payoff 0.7141346357766222, sharpe 0.3416791824751709 vs 0.44408532302171005 (failed,
decides), cagr 0.08743898331606825 vs 0.10773936218786906 (failed, decides), drawdown 0.25570624311844714 vs
0.26946026344178187 (passed, decides), time_to_answer 838.6363433849656 trades / 12.163457593418814 years.

## Why it failed (and why the in-sample pass was the trap)

1. **The in-sample pass was a boundary pass, not a discovery.** 0.99675 against 0.995 required is a pass with
   no information about whether the edge survives out-of-sample. The desk counters the chance-pass class
   desk-wide: desk/report.py sums an allocated-alpha allowance across distinct in-sample trials (the
   expected lucky passes figure, currently 0.0150), and the holdout gate exists to catch exactly this.
2. **Breadth coincided with the in-sample pass without adding demonstrated edge.** Nine sleeves produced 1063
   in-sample trades against G-002's 280 and coincided with the percentile clearing the bar. The holdout then
   showed what the extra trades were worth: expectancy fell from 17.40085228815566 bps in-sample to 14.523596550195496
   bps out-of-sample, and the percentile fell from 0.99675 to 0.86825 — classic in-sample-only fit.
3. **The holdout could not practically confirm the claim.** On the model's own estimate — time to answer
   12.163457593418814 years against a holdout of about five years (docs/desk/SPEC-power.md "Problem") — the
   fresh-data gate was not practically resolvable at a 20 bps claim; an implication of the model, not a
   proof. The strategy's one decisive holdout look is spent (a goal may spend up to three across strategies,
   desk/goals.py:330), which is why the record stands rather than the budget.
4. **The desk worked as designed.** docs/desk/SPEC-power.md section 1 records this outcome:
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
  is in-sample lottery tickets; breadth bought percentile without demonstrating edge — an association across
  two runs, not a causal claim (desk/evaluate.py:41-68 ranks each strategy against its own matched-random
  distribution, and SPEC-power:203 leaves breadth's effect on trade counts and power to measurement). Any successor needs a claim its
  power check can support — the desk's working number for new claims is 40 bps/trade net (the G-005
  precedent TJ approved); there is no desk rule imposing a 40 bps minimum (desk/goals.py, desk/evaluate.py
  impose claimed-edge trade-count tests, not a claim floor). See docs/desk/SPEC-G-007-reversal.md.
- Open question for TJ: keep G-003 as the `UNDERPOWERED` flag only (its ledger value is the clean holdout
  failure), or retire it from the scorecard?
