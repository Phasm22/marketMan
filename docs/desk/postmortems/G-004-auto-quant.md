# G-004 post-mortem: auto-quant seat, nine ETFs

2026-12-28 · run record `R-39f64e472d9f` (in-sample) · every number quoted from the ledger and
`desk status`/`desk scorecard` tool output.

## What ran

Goal `G-004` (goals/G-004-auto-quant.yaml): hypothesis "The auto-quant seat can propose an in-sample-tuned
multi-ETF rule that beats matched random timing after costs." Strategy `strategies/G-004-trial-01.yaml`
(S-07b4e0c1): nine ETFs (SPY, QQQ, IWM, TLT, GLD, EFA, XLE, XLF, XLK), entries
`roc20 > 0 and rsi2 < 30 and close > sma200`, exits `close < sma5` with `max_days: 15`, claimed_edge_bps 20,
cost_bps 5, idle benchmark, trial_budget 10, same windows. This is the quant-seat experiment: the thing
under test is the seat, not the edge (docs/desk/SPEC-power.md section 1).

## The verdict

In-sample only; no holdout look was spent.

| Bar | Value | Required | Passed | Decides |
|---|---|---|---|---|
| matched_random_null | 0.98825 | 0.995 | False | True |
| sharpe | 0.559718838222116 | 0.5544369582382855 | True | False |
| cagr | 0.1058032681305523 | 0.10496907645523201 | True | False |
| drawdown | 0.2753899442955744 | 0.6070838605955501 | True | False |
| universe_honesty | — | — | True | False |

Stage: `failed_trial`, 1/10 trials spent, holdout intact. exposure 0.024636552440290758, 255 trades,
expectancy_bps 36.67236214192852, win_rate 0.5058823529411764, payoff 1.7557032697763842, time_to_answer
1265.4802084232385 trades / 84.28657472846967 years, exposure_matched_hold 0.320060975598774.

## Why the null missed

1. **The seat passed exactly the bars it could see and failed the one it couldn't.** sharpe 0.559718838222116
   vs 0.5544369582382855 and cagr 0.1058032681305523 vs 0.10496907645523201 are inside-the-margin passes —
   the seat optimizing in-sample metrics delivered in-sample metrics. The matched-random null, which it
   cannot optimize against, said 0.98825 vs 0.995: random entries with the same durations beat it 1.175% of
   the time, and the trial-adjusted bar allows only 0.5%.
2. **The evidence base is the thinnest of the three goals.** exposure 0.024636552440290758 and 255 trades
   mean the excess-return distribution is a handful of concentrated bets; time_to_answer
   1265.4802084232385 trades / 84.28657472846967 years against a five-year holdout (docs/desk/SPEC-power.md
   "Problem"). A 0.98825 vs 0.995 near-miss on 4000 clones is indistinguishable from noise at this trade
   count — which is precisely what the draft power gate now measures before a trial is spent.
3. **The per-trade economics were the best of the three goals and still not enough.** expectancy_bps
   36.67236214192852 with payoff 1.7557032697763842 (fewer, larger wins) — a real metric profile, but at 2.46%
   exposure the matched-random null cannot certify it at the 99.5th percentile.

## What the ledger trades show

The 255 trades are concentrated bets (exposure 0.024636552440290758): win_rate 0.5058823529411764 barely
above coin-flip, carried by payoff 1.7557032697763842. That profile is exactly the one where a few outliers
dominate the excess distribution, so the matched-random percentile is computed on thin evidence — the
structural problem shared with G-002 (see postmortems README).

## Salvageable or dead

- **The goal verdict stands; the experiment survives.** SPEC-power section 1: "it is the quant-seat
  experiment — the thing under test is the seat, not the edge. Retiring it kills the only automation
  experiment the desk has." Trial 2 of 10 remains.
- The seat's shape is the problem: thin exposure, 20 bps claim, few trades — the exact class the draft power
  gate rejects at draft time. The next seat proposal should be written to pass the gate (breadth, trade
  rate, 40 bps claim with pre-2022 published evidence — see docs/desk/SPEC-G-007-reversal.md for the shape),
  or it will be rejected by the gate before spending anything.
- Open question for TJ: constrain the seat to gate-passable shapes, or leave it unconstrained and let the
  gate reject proposals before trial 2?
