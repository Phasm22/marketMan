# G-004 post-mortem: auto-quant seat, nine ETFs

2026-12-28 · run record `R-39f64e472d9f` (in-sample) · every number is quoted from `desk status` /
`desk scorecard --json` tool output of 2026-12-28 (excerpts in the card brief's Facts appendix; full-precision
values were read by the desk agent from those outputs and were NOT re-verified in review — see the README's
provenance note); the strategy and seat behavior below are cited to the checked-in files.

## What ran

Goal `G-004` (goals/G-004-auto-quant.yaml): the quant-seat experiment — a seat-proposed multi-ETF rule
judged against matched random timing after costs (the thing under test is the seat, not the edge;
docs/desk/SPEC-power.md section 1). Strategy `strategies/G-004-trial-01.yaml` (normalizes to S-c41e4609
under desk/strategy.py): nine ETFs (SPY, QQQ, IWM, TLT, GLD, EFA, XLE, XLF, XLK), entries
`rsi2 < 5 and r3 < -0.03 and close > sma200`, exits `close > sma5`, capped at 7 sessions, claimed_edge_bps
20, cost_bps 5, idle benchmark, trial_budget 10, same windows.

## The verdict

In-sample only; no holdout look was spent.

| Bar | Value | Required | Passed | Decides |
|---|---|---|---|---|
| matched_random_null | 0.98825 | 0.995 | False | True |
| sharpe | 0.559718838222116 | 0.5544369582382855 | True | False |
| cagr | 0.1058032681305523 | 0.10496907645523201 | True | False |
| drawdown | 0.2753899442955744 | 0.6070838605955501 | True | False |
| universe_honesty | — | — | True | False |

Status: `failed_trial` (stage `in_sample`), 1/10 trials spent, holdout intact. exposure
0.024636552440290758, 255 trades, expectancy_bps 36.67236214192852, win_rate 0.5058823529411764, payoff
1.7557032697763842, time_to_answer 1265.4802084232385 trades / 84.28657472846967 years,
exposure_matched_hold 0.320060975598774.

## Why the null missed

1. **The seed saw a cross-goal result, but no G-004 result to optimize against.** The seed proposal
   (docs/desk/SPEC.md identifies trial 1 as the committed seed) was written before the goal had any ledger
   record — quant/seat.py permits seeding only before records exist — and it was informed by G-002's
   recorded outcome: quant/seat.py:76-84 supplies the matched-random threshold, and quant/seat.py:82 with
   strategies/G-004-trial-01.yaml:1-7 cites G-002's 90.7% null as the reason for widening the universe and
   tightening the trigger. What it did not have is any prior G-004 trial result to optimize against. Its
   next proposals are different: quant/seat.py:57-85 builds their brief from previous in-sample results — gates
   and bars included, holdout numbers withheld — so those proposals will optimize against in-sample metrics
   they can see. Passing sharpe 0.559718838222116 vs 0.5544369582382855 and cagr 0.1058032681305523 vs
   0.10496907645523201 by margins that thin is the metric profile the in-sample bars reward.
2. **The evidence base is the thinnest of the three goals.** exposure 0.024636552440290758 and 255 trades
   mean the excess-return distribution is a handful of concentrated bets; time_to_answer
   1265.4802084232385 trades / 84.28657472846967 years against a five-year holdout (docs/desk/SPEC-power.md
   "Problem"). A 0.98825 vs 0.995 result on 4000 clones is consistent with noise at this trade count.
3. **The per-trade economics were the best of the three goals and still not enough.** expectancy_bps
   36.67236214192852 with payoff 1.7557032697763842 (fewer, larger wins) — a real metric profile, but at
   2.46% exposure the matched-random null did not certify it at the 99.5th percentile.

## What the ledger trades show

The 255 trades are concentrated bets (exposure 0.024636552440290758): win_rate 0.5058823529411764 barely
above coin-flip, carried by payoff 1.7557032697763842. A record shaped like that is one where larger wins
carry the book, so the matched-random percentile rests on a thin base of effective answers — a reading of
the run record, not an independent proof.

## Salvageable or dead

- **The goal verdict stands; the experiment survives.** SPEC-power section 1: "it is the quant-seat
  experiment — the thing under test is the seat, not the edge. Retiring it kills the only automation
  experiment the desk has." Trial 2 of 10 remains.
- **Nothing in the current pipeline will gate the seat's next proposal.** desk/goals.py:333-334 skips the
  draft power gate for grandfathered goals with prior runs, and quant/seat.py:243-248 runs the seat's next
  iteration without a separate power check. A G-004 trial 2 would spend without a gate unless TJ decides
  otherwise — that is the open question below, not an enforced protection.
- The seat's shape is the problem: thin exposure, 20 bps claim, few trades — the exact class the draft power
  gate rejects at draft time. The next seat proposal should be written to pass the gate (breadth, trade
  rate, a claim its power check supports — see docs/desk/SPEC-G-007-reversal.md for the shape).
- Open question for TJ: constrain the seat to gate-passable shapes and require its next proposal through the
  draft power gate before trial 2, or leave the pipeline as-is (which will spend trial 2 ungated)?
