# SPEC G-007: cross-sectional short-term reversal on liquid ETFs

Status: draft, 2026-12-28 (card t_fe63b1d3) · persona: mean reversion · persona spend cap: this cycle's
advancing proposal · NOT enabled — nothing runs until the draft power gate passes and TJ enables the goal.

## Proposal (one line)

Rank liquid ETFs by the past week's return, always hold the five biggest losers (bottom-N cross-sectional
rotation, weekly rebalance, equal sleeves, long-only). The hypothesis: weekly-reversal breadth produces
enough closed trades for the null to adjudicate. Whether that trade rate materializes is what the gate
measures (closed-trade counts and dispersion, desk/goals.py:264-292); whether the trades are decorrelated
is an assumption the gate does not test (SPEC-power:37-43 — it warns simultaneous rotation exits can
violate independence, and that a wider candidate list does not itself raise trade counts;
desk/engine.py:35-51 keeps a position open while a symbol stays selected).

## Why this shape (failure modes avoided)

- **G-002 (edge below costs, thin claim):** claims 40 bps/trade net — the working number TJ accepted for
  G-005 (SPEC-power section 3) — instead of 20. Net expectancy after 5 bps/side is the
  risk; see the pre-trial expectancy check below, which this spec adds because the gate alone does not test
  it. No parameter gets tuned to rescue a shortfall.
- **G-003 (in-sample-only fit):** the rule has no tuned parameter. lookback 5 and rebalance_days 5 are fixed
  pre-registration. The five-session horizon is a draft parameter chosen for weekly-reversal breadth — a
  literature-derived constant is not claimed. As a proposed addition to the gate path (this spec's proposal:
  the G-005 precedent in SPEC-power section 3 places the momentum literature as motivation for trying the
  rotation, not as support for the 40 bps magnitude, which is TJ's accepted working number): published
  pre-2022 evidence for the reversal effect is to be supplied and verified at gate time; none is cited as
  established here. 40 bps stays the desk working
  number (the G-005 working-number discussion TJ accepted, SPEC-power section 3), and the enforceable tests
  are the gate and the expectancy check. The strategy is registered once and the first trial runs on it
  unchanged.
- **G-004 (exposure too thin, few effective bets):** the failure mode here is declared honestly: the
  rotation engine gives every universe symbol its own sleeve and leaves unselected sleeves idle
  (desk/engine.py:35-51,99-131), so holding the bottom 5 of 24 means measured strategy exposure of about
  5/24 of book-level days, with the remainder parked in SPY by `idle: benchmark` — roughly 8× G-004's
  0.024636552440290758, but far from full. What this spec actually changes for the null is the trade rate:
  weekly churn of a 24-symbol universe raises the closed-trade count the power model takes as input. The
  gate's dry run computes closed-trade counts and dispersion (desk/goals.py:264-292); it does not measure
  exposure or effective sample size, and the matched-random verdict stays the authority — the power
  estimate is the uncalibrated screen (SPEC-power:37-43). Exposure stays a declared assumption below, not
  a gate output.

## Goal config (goal_config-shaped, mirrors goals/G-005-momentum.yaml)

```yaml
id: G-007
title: Cross-sectional short-term reversal on liquid ETFs
hypothesis: >
  Liquid ETFs ranked worst by the past week's return rebound over the following week often enough
  to beat matched random timing after 5 bps/side costs and to be worth leaving SPY.
strategy: strategies/G-007-reversal.yaml
claimed_edge_bps: 40
idle: benchmark
cost_bps: 5
windows:
  in_sample: [2005-01-03, 2021-12-31]
  holdout: [2022-01-03, 2026-12-24]
trial_budget: 10
```

## Strategy draft (needs one small engine addition, separate card)

```yaml
name: Weekly cross-sectional reversal, bottom 5 of 24
universe:          # the 24-symbol set from strategies/G-005-momentum.yaml as symbol/reason/hindsight
  - SPY            # objects (bare tickers here are shorthand); hindsight flags copied from G-005
  - QQQ
  # ... (full list identical to G-005's)
rotation:
  lookback: 5
  top: 5
  rebalance_days: 5
  direction: bottom   # NEW: rank ascending, hold the `top` lowest trailing returns
```

Engine note: `desk/engine.py` `rotation_picks` ranks by `(-returns[symbol], symbol)` — descending only. A
`direction: bottom` field is the smallest change (rank by `(returns[symbol], symbol)` ascending); v1 ignores
`floor` for bottom-N (stated explicitly so validation is unambiguous), and the engine card expands the bare
tickers above to G-005's symbol/reason/hindsight objects. Per SPEC-power section 1: the engine addition is
its own card, `desk calibrate` re-runs and must pass on the new engine hash before the goal's
power check counts. Consequences of any desk edit (desk/goals.py:82-87, 369-375): the engine hash changes,
so runs made before the change can no longer replay — calibrate-on-new-hash is the path, not replay.

## Declared fields (persona-pipeline amendment 2)

- expected exposure: about 5/24 of book-level days holding strategy positions (assumption from the sleeve
  arithmetic above; time parked in SPY by `idle: benchmark` is not strategy exposure). The gate's dry run
  does not measure exposure — it computes closed-trade counts and dispersion (desk/goals.py:264-292); the
  sleeve arithmetic above is the declaration.
- expected trades/year: hypothesis, on the order of a couple hundred closed trades (weekly churn of the
  bottom-5 set across 24 ETFs), to be verified by the dry run — a wider universe does not itself raise the
  count (SPEC-power:203-206). For scale, the gate's fixture formula at σ = 120 bps needs roughly a
  hundred trades per window at a 40 bps claim (desk/evaluate.py:96-103); TJ's card records G-005's gate as
  2,218 trades needed vs 167 expected in holdout. Full-precision G-005 power_check values (sigma_bps
  551.1136564971215, 2217.497307107937 trades needed) are appendix-sourced and were not re-verified in
  review — see the README's provenance note. The dry run produces the real numbers; this card does not
  compute them.
- bar family: daily.
- claimed_edge_bps: 40 (desk working number, G-005 precedent).

## Gate path before a trial is spent

1. Engine card for `direction: bottom` merges; `desk calibrate` passes on the new engine hash.
2. Universe verification on the host before the dry run (SPEC-power:148-154 leaves it there): first prints
   and survivorship for the 24 symbols, and confirmation that the symbols' common history covers the
   declared windows — desk/data.py intersects symbol histories, so a shorter common window silently
   shrinks the trial below what this config declares.
3. In-sample dry run of strategies/G-007-reversal.yaml feeds the draft power gate: ≥80% power in BOTH
   windows at α = 0.05/10, trades_expected ≥ 30 (SPEC-power section 1). Expected outcome: the turnover drag
   and the dispersion both push against it — the gate decides, not this spec. Caveat (SPEC-power section 1):
   the power model assumes independent trades and is uncalibrated against the matched-random verdict;
   overlapping weekly-reversal trades make the estimate optimistic — passing the gate is necessary, not
   sufficient.
4. **Pre-trial expectancy check (this spec's addition, needs TJ's approval):** the current gate tests trade
   counts at the claimed edge (desk/evaluate.py:115-139) and does not test measured net expectancy against
   the claim — a dry run can pass with net expectancy below 40 bps. Before enabling the goal, require the
   dry run's measured net expectancy (after 5 bps/side) to be at or above the claim in-sample. If it isn't,
   the spec dies here and nothing is spent.
5. TJ enables the goal; only then does trial 1 spend.

## Open questions for TJ

1. Approve the `direction: bottom` engine addition as its own card (smallest change; calibrate after).
2. Adopt the pre-trial expectancy check in step 4 as a desk rule for this goal (and possibly generally)?
3. Approve the shape for G-007's goal draft, or redirect this persona's proposal into G-006's breadth doc.
