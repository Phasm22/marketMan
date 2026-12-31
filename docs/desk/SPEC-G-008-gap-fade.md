# SPEC G-008: opening-gap fade on SPY/QQQ (minute-bar family, PARKED)

Status: draft, 2026-12-28 (card t_fe63b1d3) · persona: mean reversion · persona spend cap: PARKED this cycle
(only one proposal per persona advances per cycle; G-007 advances) · additionally blocked on the minute-bar
engine card t_487b7138, which is not built. Nothing here is enabled or spends anything.

## Proposal (one line)

When a liquid ETF opens with an outsized overnight gap, fade it intraday with a fixed pre-registered
stop/target and a hard same-day close exit — the trade that daily bars cannot express, staged for the
minute-bar engine.

## Why minute bars, and why it parks

The declared bar family follows TJ's persona-pipeline amendments (the comment quoted in the brief). The
card's comment thread also notes, unverified here, that the planned minute-bar engine card t_487b7138
"changes trade rates 10–25×" and that daily-bar assumptions would understate this rule's trade rate; the
repo supports only that the current daily engine cannot express same-day fills (desk/engine.py:54-85). A same-day entry and exit is not
expressible in the current daily-bar engine (`desk/engine.py` schedules enter/exit at session boundaries;
the proposed rule itself adds exit precision only, not entries). So this spec is written now, parked until
that engine lands and calibrates; its power check happens under that engine after calibrate — never on
daily bars.

## Staged rule (all parameters fixed pre-registration, no tuning)

- Universe: SPY and QQQ — the two symbols the desk's daily goals already trade. Open item (below):
  minute-bar history for both back to 2005 must exist and be verified; nothing here assumes it is already
  checked, and no liquidity ranking is claimed.
- Signal: at the open, `abs(open / prior_close − 1) ≥ k` — the threshold is on absolute gap size; a
  signed-gap variant would trigger differently and is not what this spec registers. k is the 75th percentile
  of the trailing 252-day gap distribution (fixed rule; k is a statistic of history, not a fitted parameter).
- Entry: fills at the close of the first minute bar after the open, in the direction that closes the gap.
- Exits: stop at twice the range of that first completed bar (the stop is only knowable after the bar
  closes and becomes active from the second bar); target at 50% gap retrace; hard exit at the session
  close. One position per symbol per day; no re-entry after a stop.
- claimed_edge_bps: 40 (working number, TJ-approved for G-005 — SPEC-power section 3). As a proposed
  addition to the gate path (this spec's proposal, not an existing desk rule or a G-005 precedent —
  SPEC-power section 3's literature motivates G-005 without deriving its per-trade edge): published pre-2022
  evidence for an overnight/intraday expected-return distinction is to be supplied and verified at gate
  time; none is cited as established here, and no citation pins the magnitude of
  this exact fade. The enforceable test is the gate plus the pre-trial expectancy check under the
  minute-bar engine (net expectancy after 5 bps/side at or above the claim), the same addition SPEC-G-007
  proposes.

## Goal config (goal_config-shaped, for when it un-parks)

```yaml
id: G-008
title: Opening-gap fade on SPY and QQQ (minute-bar family)
hypothesis: >
  Outsized overnight gaps in SPY and QQQ partially close intraday often enough to beat matched
  random timing after 5 bps/side costs and to be worth leaving SPY.
strategy: strategies/G-008-gap-fade.yaml   # minute-bar strategy YAML; shape set by t_487b7138
claimed_edge_bps: 40
idle: benchmark
cost_bps: 5
windows:
  in_sample: [2005-01-03, 2021-12-31]
  holdout: [2022-01-03, 2026-12-24]
trial_budget: 10
```

## Declared fields (persona-pipeline amendment 2)

- expected exposure: low per day (intraday-only, minutes-to-hours); the failure mode is declared, not
  hidden — the mitigation is trade count, and the gate verifies it under the minute-bar engine.
- expected trades/year: assumption, roughly 100–150 trigger days across two symbols (a gap above a 75th
  percentile threshold triggers about a quarter of sessions per symbol); minute-bar exit management adds
  nothing to trigger count, only to exit precision. The dry run measures; this card does not compute.
- bar family: minute.
- claimed_edge_bps: 40, with the citation above; the working-number wording TJ accepted for 40 bps applies.

## Failure modes avoided

- **G-002 (edge below costs):** 40 bps claim with the pre-trial net-expectancy check under the actual bar
  engine.
- **G-003 (in-sample-only fit):** threshold, stop, target and exit are fixed pre-registration; one strategy
  registered once; no in-sample search.
- **G-004 (exposure too thin / few effective bets):** at the declared trigger rate the closed-trade count
  the power model takes as input is plausible despite low daily exposure — the gate tests closed-trade
  counts and dispersion (desk/goals.py:264-292), not exposure or effective sample size, and the
  matched-random verdict stays the authority. The dry run must confirm ≥80% power in both windows and
  trades_expected ≥ 30 before a trial, or the spec stays parked. (Same caveat as SPEC-G-007: the power
  model assumes independent trades and is uncalibrated against the matched-random verdict.)

## Un-park checklist

1. Minute-bar engine card t_487b7138 builds, merges, `desk calibrate` passes on its engine hash.
2. Verify on the host: minute-bar history for SPY and QQQ covering the in-sample window exists in the
   snapshot (first prints and survivorship for the minute-bar series are unverified today).
3. Side support and edge cases, decided at the engine card: fading a downward gap is a long entry, fading an
   upward gap needs a short — desk/engine.py:107-127 implements long returns only and SPEC-power:211-216
   excludes shorting from the current desk scope, so the engine card either adds short-side support or the
   rule is restricted to long-only fades (upward-gap fades cannot run until then). The entry rule also needs
   a defined skip when the first completed bar has already reached the 50% target. Both decisions determine
   which fills count toward the gate, so they precede the dry run.
4. Dry-run power gate passes in both windows at α = 0.05/10, and the pre-trial net-expectancy check passes.
5. TJ un-parks and enables the goal; only then does trial 1 spend.
