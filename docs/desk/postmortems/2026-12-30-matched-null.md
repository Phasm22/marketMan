# Post-mortem: the matched null passed bunched luck, and the power gate overstated power

2026-12-30 · found when TJ asked whether G-009's "about 6 years" was valid. All measurements here are in-sample only
(2005-01-03 to 2021-12-31) on snapshot `badde095b5d5`; no holdout prices were read.

## What was wrong

1. **The deciding gate.** The matched null placed each fund's trades at random dates independently of the other
   funds. Rules that trade many correlated funds enter together: one dip triggers buys across most of G-009's 38
   ETFs. A schedule that bunches has a much wider spread of outcomes than the null assumed, so luck cleared the bar.
   G-009 trial 2's real schedule was shifted by one common random offset (keeping the bunching, dropping the signal),
   200 times. The matched null then passed it 11% of the time at its 99.5% bar (should be 0.5%), and 24% at 95%
   (should be 5%). For trial 1 it was 17% and 24%.
2. **The power gate.** `power_trades` / `time_to_answer` assumed independent trades. Clustering by entry week gives a
   design effect of 2.3 for trial 2 and 4.5 for trial 1. So "about 6 years" was about 9-18, against a 5-year holdout.
   The formula also described a per-trade mean test, while the gate scored the portfolio's compounded total return,
   which is noisier still.
3. **The controls could not see it.** `calibrate` placed its no-edge schedules independently too, so the null was
   right for them by construction.

## What it cost

No goal passed wrongly, so there is no false verdict to undo. G-003's in-sample pass (99.7th) followed by its holdout
failure (86.8th) fits a lucky pass, and it spent a holdout look. Under a valid gate, no trial run so far could have
detected its own claimed edge:

| Goal (claim) | Smallest edge found 80% of the time at 3 trials, first stage / holdout (bps a trade) |
|---|---|
| G-002 (20) | 60 / 90 vs cash; 15 / 20 vs the other fund, which cannot see a market-timing claim |
| G-009 trial 1 (60) | 130 / 200 vs cash; 60 / 60 vs the other funds |
| G-009 trial 2 (60) | 200 / 300 vs cash; 90 / 130 vs the other funds |
| G-004 trial 3 (20) | 60 / 90 vs cash; 30 / 40 vs the other funds |
| G-005 (40) | 300 / 300 either way |

## What changed (TJ chose the recommended options)

- The gate is the common-shift null ([SPEC](../SPEC.md)). Measured against the reference each goal declares from its
  claim: cash for timing claims, the other funds only for claims about which fund. Scoring every trade against the
  other funds was built first and caught before deploy: it cancels the timing the funds share, which for G-002 is the
  whole claim, and made its power check look like 15 bps.
  On G-009's own schedules, 300 simulated draws each, its lucky-pass rate was 2.0% at the 98.3% bar (nominal 1.7%)
  and 6.7-7.7% at 95% (nominal 5%). Both are within simulation noise of their bars, which the per-trial check now enforces.
- Power is simulated through the gate itself, on every trial, before it is registered or run. The gate also checks
  its own lucky-pass rate on each schedule.
- The controls add a no-edge case with every fund on one shared calendar, and run under both references.
- Every open goal's budget is 3. G-004 is closed (three trials spent, and its claim is under what its test can see).
- Measured against what they claim, no open goal can answer its claim on daily data. The desk refuses their trials
  instead of spending them.
- The quant timer was stopped at 15:02 before G-004's trial 4, and is disabled now that G-004 is closed.

The measurements were one-off scripts; their lasting form is the gate's code and tests (`desk/evaluate.py`
`Book`/`null`/`power`, `tests/test_power.py`, `tests/test_engine_evaluate.py`). Every power check records its
schedule's lucky-pass rate, so a repeat of this failure shows up on the ledger.
