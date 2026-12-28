# SPEC G-007: cross-sectional short-term reversal on liquid ETFs

Status: draft, 2026-12-28 (card t_fe63b1d3) · persona: mean reversion · persona spend cap: this cycle's
advancing proposal · NOT enabled — nothing runs until the draft power gate passes and TJ enables the goal.

## Proposal (one line)

Rank liquid ETFs by the past week's return, always hold the five biggest losers (bottom-N cross-sectional
rotation, weekly rebalance, equal sleeves, long-only): weekly-reversal breadth produces many decorrelated
trades, near-full exposure, and a claim that survives costs.

## Why this shape (failure modes avoided)

- **G-002 (edge below costs, thin claim):** claims 40 bps/trade net — the working number TJ accepted for
  G-005 (SPEC-power section 1, "40 bps/trade net") — instead of 20. The dry-run gate measures net expectancy
  after 5 bps/side before any trial; if the weekly turnover drag eats the 40 bps, the gate rejects and
  nothing is spent. No parameter gets tuned to rescue it.
- **G-003 (in-sample-only fit):** the rule has no tuned parameter. lookback 5 and rebalance_days 5 are fixed
  pre-registration from the weekly-reversal literature (Jegadeesh 1990, Journal of Finance; Lehmann 1990,
  Journal of Finance, both pre-2022), the strategy is registered once, and the first trial runs on it
  unchanged. One trial budget at stake, not a search.
- **G-004 (exposure too thin, few effective bets):** the book always holds five of ~24 symbols, so expected
  exposure is near-full (vs 0.024636552440290758 for G-004) and weekly churn produces the trade rate the
  null needs. This directly answers the card's exposure/time_to_answer requirement.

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
universe:          # the 24-symbol set from strategies/G-005-momentum.yaml, all hindsight:false,
  - SPY            # all with pre-2005 first prints (verified for G-005; copy, do not re-derive)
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
`floor` for bottom-N (stated explicitly so validation is unambiguous). Per SPEC-power section 1: the engine
addition is its own card, `desk calibrate` re-runs and must pass before the goal's power check counts.
The existing top-N direction is NOT touched; legacy strategies hash and replay unchanged.

## Declared fields (persona-pipeline amendment 2)

- expected exposure: near-full most days (always holds bottom-5 of 24; assumption — the dry run measures).
- expected trades/year: assumption, on the order of a couple hundred closed trades (weekly churn of the
  bottom-5 set across 24 ETFs); the gate's formula at the 120 bps pressure fixture needs roughly a hundred
  trades per window at a 40 bps claim, and this family's realized dispersion is likely larger — G-005's
  measured sigma_bps 551.1136564971215 needed 2217.497307107937 trades. The dry run produces the real
  numbers; this card does not compute them.
- bar family: daily.
- claimed_edge_bps: 40, justified from pre-2022 published weekly-reversal evidence (Jegadeesh 1990; Lehmann
  1990). Published estimates are gross and at other horizons/instruments; 40 is the desk working number, and
  the gate's dry-run net expectancy is the check that matters.

## Gate path before a trial is spent

1. Engine card for `direction: bottom` merges; `desk calibrate` passes on the new engine hash.
2. In-sample dry run of strategies/G-007-reversal.yaml feeds the draft power gate: ≥80% power in BOTH
   windows at α = 0.05/10, trades_expected ≥ 30 (SPEC-power section 1). Expected outcome: the turnover drag
   and the dispersion both push against it — the gate decides, not this spec.
3. TJ enables the goal; only then does trial 1 spend.

## Open questions for TJ

1. Confirm 40 bps/trade net as the working number for weekly reversal.
2. Approve the `direction: bottom` engine addition as its own card (smallest change; calibrate after).
3. Approve the shape for G-007's goal draft, or redirect this persona's proposal into G-006's breadth doc.
