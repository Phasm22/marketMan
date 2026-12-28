# G-002 post-mortem: RSI2 mean reversion (SPY + QQQ)

2026-12-28 · run records `R-9cd7b7a58ff9` (current in-sample) and `R-4fc0255e4e65` (first in-sample trial) ·
every number is quoted from `desk status` / `desk scorecard --json` tool output of 2026-12-28 (excerpts in the
card brief's Facts appendix; full-precision values were read by the desk agent from those outputs and were
NOT re-verified in review — see the README's provenance note).

## What ran

Goal `G-002` (goals/G-002-rsi2-meanrev.yaml): hypothesis "Short oversold moves in an uptrend revert enough to
beat matched random entries after costs." Strategy `strategies/rsi2-spy-qqq.yaml` (normalizes to S-6c63d47d):
universe SPY and QQQ (`hindsight: false`), entry `rsi2 < 10 and close > sma200`, exits `close > sma5` with a
10-session cap. claimed_edge_bps 20, cost_bps 5, idle benchmark, trial_budget 10, windows in_sample
2005-01-03..2021-12-31 and holdout 2022-01-03..2026-12-24.

## The verdicts

Two in-sample runs, same verdict shape on different seeds and engine hashes:

| Run | matched_random_null | Required | Passed | Null count |
|---|---|---|---|---|
| R-4fc0255e4e65 | 0.90925 | 0.995 | False (decides) | 4000 |
| R-9cd7b7a58ff9 | 0.907 | 0.995 | False (decides) | 4000 |

Status stays `failed_trial` (stage `in_sample`), 1/10 trials spent, 0 holdout looks. Non-deciding bars on
R-9cd7b7a58ff9: sharpe 0.47118731006894177 vs 0.5544369582382855 (failed), cagr 0.08785929466876707 vs
0.10496907645523201 (failed), drawdown 0.5570703611965876 vs 0.6070838605955501 (passed), universe_honesty
passed, exposure_matched_hold 0.7250762192094209 (passed, reported only).

## Why the null missed

1. **The reported expectancy sits under the claim — and the null judged a different book.** The reported
   (benchmark-idle) expectancy_bps 17.74898207720007 sits under the claimed_edge_bps of 20 with cost_bps 5.
   Note what each test sees: desk/evaluate.py:147-160 sends the cash-mode book's total returns to the null,
   while the benchmark-idle metrics above are the reported headline — so the null failure is about the
   strategy's terminal total return against matched-random timing, not a shortfall of the 17.7 bps figure
   as such. The exposure hurdle is a separate, additional comparison: docs/desk/SPEC.md's pressure table finds
   that at 12% exposure a strategy needs roughly +130 bps/trade more to match SPY, and revised gates detect
   a planted 20 bps edge on nine ETFs only 9% of the time — thin claims on thin exposure are hard to
   certify, which is why the draft power gate exists.
2. **Random entries with the same durations did as well or better.** The deciding gate places the strategy's
   actual trade durations at random dates; the 0.907 percentile puts it at the 90.7th percentile of 4000
   matched-random schedules — well short of the 99.5 the in-sample bar requires. The rsi2<10-in-an-uptrend
   condition showed no measurable timing skill in-sample on two symbols.
3. **The win profile is many small wins against larger losses.** win_rate 0.6392857142857142 with payoff
   0.7442827841183384 (in the benchmark-idle accounting): the average win is under three-quarters of the
   average loss. In the cash accounting (money idle in cash, only trades counted) the same book shows
   win_rate 0.6535714285714286, payoff 0.8124293712252673, expectancy_bps 27.7742493830205, cagr
   0.031937885619264916, max_drawdown 0.1449865179037656, sharpe 0.33503327644869846, total
   0.7056650336788997 — the gap between 27.7742493830205 and 17.74898207720007 bps is the benchmark-parking
   leg the `idle: benchmark` convention charges.
4. **At matched exposure, passive parking beat it on risk-adjusted terms.** The exposure-matched hold shows
   cagr 0.03262567227139157, sharpe 0.6259042701879207, max_drawdown 0.09991330934235021, total
   0.7250762192094209 — comparable cagr to the strategy's cash cagr 0.031937885619264916 with a higher sharpe
   and a smaller drawdown (strategy cash max_drawdown 0.1449865179037656). The timing added volatility
   without adding return.
5. **The evidence base was thin by construction.** 280 trades over 17 in-sample years, exposure
   0.12032710280373832, time_to_answer 564.7873536446407 trades / 34.25864333332004 years — against a
   holdout of about five years (docs/desk/SPEC-power.md "Problem").

## What the ledger trades show

Closed trades run 1–10 sessions (the `max_days: 10` bound), e.g. the first recorded trade in R-9cd7b7a58ff9:
QQQ entered 2005-01-04 at 39.67 raw, exited 2005-01-13 at 38.58, gross_return -0.02747668263171199,
net_return -0.02942027096767319 — costs visible as the gross-to-net gap on every row. The aggregate
cash-mode record above (win_rate 0.6535714285714286, payoff 0.8124293712252673) is the shape the null saw:
frequent small wins, occasional larger losses, no timing edge after costs.

## Salvageable or dead

- As specced (2 symbols, 20 bps claim): **dead for trials in practice**. The model-based time to answer
  34.25864333332004 years against a five-year holdout means the remaining budget is not practically
  resolvable against this holdout — an implication of the model, not a proof; the desk itself leaves the
  budget available (SPEC-power section 1, decision D1), and the goal is grandfathered `UNDERPOWERED`.
- The mean-reversion family's honest path is a new goal at a 40 bps claim with a cross-sectional universe and
  a passing power check — that is docs/desk/SPEC-G-007-reversal.md. The claim on G-002 itself is frozen after
  its first run (desk/goals.py:133-139); raising claimed_edge_bps to make a gate pass is forbidden.
- Open question for TJ: leave the 9 remaining trials parked, or spend any (each further trial answers the
  same unanswerable question)?
