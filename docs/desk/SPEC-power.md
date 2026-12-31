# Paper trading desk: statistical power

> **Superseded 2026-12-30.** The formula below assumed independent trades; bunched trades made it optimistic by
> 1.5-7x, and it described a different test from the gate that decided. The desk now simulates power through the gate
> itself on every trial: see "Power, on every trial" in [SPEC.md](SPEC.md) and the
> [post-mortem](postmortems/2026-12-30-matched-null.md). Kept as the record of what ran from 2026-12-27 to 12-30.

2026-12-27 · TJ + Hermes · repo `Phasm22/marketMan` (base `dev`) · companion to `docs/desk/SPEC.md`, which it does not amend

## Problem

All three live goals claim a 20 bps/trade edge. The pressure test (`docs/desk/pressure/`, results table in
`SPEC.md`) shows the revised gates catch a planted 20 bps edge on nine ETFs only 9% of the time, and 73% at
40 bps. Time to answer, as measured by the live runs, is ~34 years for G-002 and ~12 for G-003. The holdout
window (2022-01-03 to 2026-12-24) is about five years, so G-003 and G-004 cannot confirm a 20 bps edge on
fresh data even if it is real. Nothing in `goals.run_goal` stops an underpowered goal from starting; the only
precondition is a passing `desk calibrate`.

Breadth is the lever the pressure test already identified: at 40 bps, SPY+QQQ alone finds the edge 17% of the
time, nine ETFs 73%. Power comes from the claimed edge, the number of decorrelated trades, and the window
length — never from easier bars.

## The math the gate uses

The desk already ships the right formula; `evaluate.time_to_answer` computes
`n = ((1.645 + 0.842) · σ / μ)²` — the trade count a one-sided 5% test needs for 80% power at per-trade edge
μ and per-trade excess standard deviation σ. The gate generalizes it over α:

| Window | α (trial-adjusted) | z(1−α) | Trades needed |
|---|---|---|---|
| in_sample | 0.05 / trial_budget | z(1 − 0.05/trial_budget); 2.576 at budget 10 | ((z_IS + 0.842)·σ/μ)² |
| holdout | 0.05 / trial_budget | z(1 − 0.05/trial_budget); 2.576 at budget 10 | ((z_HO + 0.842)·σ/μ)² (same count as in_sample) |

σ and the trade frequency come from the strategy's own trade excess distribution (`evaluate.trade_excess` on the
cash-mode book — the same convention `assess()` uses); **μ is the goal's claimed edge per trade** — the gate
never substitutes the dry run's measured mean for it. With the current windows (17 in-sample years vs ~5
holdout years), the holdout is the binding constraint for every budget-10 goal: both windows require the
same trade count, and in-sample spans 3.4× as many years. A goal whose time to answer is Y years has holdout power well under 80%
whenever Y > 5; the 34- and 12-year measurements are disqualifying on their face, and the gate exists to say
so before the goal spends anything.

**What the number is.** An estimate under the normal model: a one-sided test on the mean of per-trade excess
returns, using raw closed-trade counts and the marginal (per-trade) dispersion of the dry run. It assumes the
trades are independent, which overlapping or simultaneous holdings (a rotation can close several positions on
the same open) violate, so the count can be optimistic. It is not a calibration of the matched-random
total-return percentile that adjudicates actual runs; that is a different test, and no claim is made here that a
goal passing this gate has 80% power under the desk's verdict. Calibrating the estimate against the real verdict,
rotation included, is open work (`docs/desk/pressure/6_power_gate.py` measures only the per-trade test).

## 1. Power gate at draft

**Rule.** A goal with no ledger history (stage `draft`) may not run `in_sample` until a power check computed
from its own declared inputs passes in **both** windows. The gate is a precondition, not a new lifecycle
stage — the draft → in_sample transition is unchanged.

**Estimating the inputs (from an in-sample dry run, never a guess).**

- Dry-run the strategy over the in-sample window exactly as `assess()` does: `engine.run(panel(IS), spec,
  goal.cost_bps, 'cash')`, closed trades only, σ = std(ddof=0) of `trade_excess`.
- `trades_expected(IS)` = closed trades in the dry run. `trades_expected(holdout)` = the dry-run rate
  (closed trades × 252 / in-sample sessions) × (holdout sessions / 252) — the annualized rate times the
  holdout's length in years, not its raw session count. Holdout prices are not read at draft time —
  holdout sessions are counted from the snapshot's session calendar (its trading-date index) restricted to
  the declared holdout dates, prices untouched. (Holding periods and trade counts are exactly
  what the matched null already treats as usable inputs, so this leaks nothing a verdict could use.)
- If the dry run has fewer than 30 closed trades in-sample, or the projected holdout count falls below 30,
  the gate fails with those numbers on the record. A rotation goal that wants to trade monthly must not pass
  on 12 trades in 17 years.

**Pass condition.** For W in {in_sample, holdout}: `trades_expected(W) ≥ 30` and `trades_needed(W) ≤
trades_expected(W)`, at the goal's claimed edge (μ) and trial budget, using the trial-adjusted
α = 0.05/trial_budget in BOTH windows (the brief's requirement; `SPEC.md`'s existing holdout verdict
threshold is untouched). A nonpositive claimed edge (μ ≤ 0) is rejected before any computation — it can
never pass, so the 0 bps control fails on the edge alone, with nulls for the uncomputed fields and the
rejection reason in the record. (A degenerate dry run — e.g. identical excesses,
σ = 0 — computes zero needed trades; the ≥30 floor is part of the condition, not a separate filter.)

**Record.** Append a `power_check` ledger record: goal, strategy id, snapshot id, engine hash, per-window
{alpha, trades_expected, sd_bps, trades_needed, years, ok}, and `passed`. The `power_check` record must be invisible
to `goals.current()`, `selected()`, `validate_fixed()` and replay — today `current()` would KeyError on one
(`retire` and other existing record types keep their current visibility). A recorded pass qualifies only for
a run with the same goal, snapshot id and engine hash as the check; any change re-gates.
`desk goal run` on a draft goal without a passing power_check exits nonzero with the recorded numbers. Every
power check is append-only: a goal that failed may come back with a wider universe or a different strategy,
but each attempt is on the record, and `claimed_edge_bps` may not be raised to make a failing gate pass
(new check, same edge, or it stays in draft).

**Grandfathering G-002/3/4.** They are marked `grandfathered: true` (new optional Goal field, default false,
not in `validate_fixed`'s frozen list — old replays validate unchanged). One informational power_check is
recorded for each at adoption on the host (post-merge; the PR ships the mechanism and its tests, not the live
records) so the scorecard has their numbers. They keep their already-declared budgets.

- G-002: trial 1 of 10 missed in-sample (90.9th vs 99.5th, `R-4fc0255e4e65`); the remaining budget may be
  spent, but the scorecard flags that its holdout cannot resolve 20 bps.
- G-003: holdout already failed cleanly (`R-f05004b7ae05`). A recorded failure is the desk working as
  designed; the flag marks what the failure was always going to be.
- G-004: it is the quant-seat experiment — the thing under test is the seat, not the edge. Retiring it kills
  the only automation experiment the desk has, for a reason the flag conveys just as well.

Rejected alternatives: retiring all three (discards the seat experiment and budgets granted in good faith
before the flaw was known, and hides that underpowered goals exist); re-windowing them so power fits (that
is loosening a bar — forbidden); a one-off script outside the ledger (no trace, no replay).

## 2. Scorecard

`desk scorecard` gains, per goal: claimed edge (bps), measured trade-excess σ (bps), trades needed vs
expected and years per window, the per-window pass, and a flag:

- `UNDERPOWERED` — grandfathered, or its latest power_check failed.
- The existing `time_to_answer` line stays (it is the holdout-α view); the per-window columns replace it as
  the deciding numbers.

A goal with no power_check in the ledger shows null power fields in JSON and "unavailable" in Markdown,
flagged by the rule above. Read-only over the ledger, like the rest of `report.py`; the power_check record
is the source, not a recomputation.

## 3. G-005 — cross-sectional ETF momentum rotation

**Hypothesis.** Liquid ETFs ranked by trailing return keep winning over the following weeks; rotating an
equal-sleeve book into the top N captures enough of that premium to beat matched random timing after costs
and to be worth leaving SPY.

**Engine addition (the smallest one that expresses rotation).** `schedule()` is per-symbol today: an entry
expression can only see its own frame, and the indicator library has no cross-sectional operation. The
smallest addition is one optional `Strategy` field:

```yaml
rotation: {lookback: 126, top: 3, rebalance_days: 5, floor: 0.0}
```

- At each rebalance close (first session and every `rebalance_days` sessions after), rank the universe by
  trailing `ret(lookback)` computed causally as of that close (reuse `indicator()`); hold the top `top`
  symbols with trailing return > `floor`; symbols below the floor are skipped and their sleeve idles (parks
  per the goal's `idle`). A symbol without `lookback` sessions of trailing history at a rebalance is
  excluded from that ranking and its sleeve stays idle — the first rebalance of a short-history symbol is
  ineligible, not an error. Ties break by symbol ascending. Deterministic, no lookahead: ranking uses data
  through the rebalance close only; fills at the next open, held to the next rebalance's open.
- When `rotation` is present, `entry`/`exits` must be omitted (schema change: optional under that condition;
  `max_days`, stops and trails are meaningless for a rotation book). Universe must have more than `top`
  symbols.
- Everything downstream works unchanged: the null places the rotation's actual trade durations at random
  dates (`placements()`), `trade_excess` and the cost model are per-trade, `idle: benchmark` parking applies
  to skipped sleeves exactly as to a mean-reversion book.
- This lands inside the engine hash automatically (`engine_hash()` hashes all of `desk/*.py`): **run
  `desk calibrate` after it merges — no verdict counts until controls pass on the new engine.** The quant
  seat stays outside the hash (`quant/` is not globbed; do not move it).

Tests: rank determinism and tie-break; a no-lookahead test (perturb the day after a rebalance close, assert
the decisions made at the original rebalance close are unchanged — a later rebalance's lookback may
legitimately see the perturbed session); replay byte-identical on a synthetic snapshot with rotation; null and clone
placement on a rotation schedule; schema validation (entry/exits rejected alongside rotation, `top` bounds).

**Universe (every symbol `hindsight: false`; verify each first print in the snapshot at gate time — a symbol
starting after 2005 truncates the common panel for everyone, since `panel()` intersects dates).**

*Deferred verification.* The first-print column below, the exclusion dates after it, and the survivorship
discussion in section 4 are unverified: the repo holds no snapshot to check them against. They are to be checked
on the host against a real snapshot at adoption (`strategies/G-005-momentum.yaml` says the same), and are
recorded here as the spec's working figures, not as established facts.

| Symbol | Reason | First print |
|---|---|---|
| SPY, QQQ, IWM | US large, large-growth, small-cap breadth | 1993 / 1999 / 2000 |
| XLE, XLF, XLK, XLV, XLI, XLY, XLP, XLB | the eight 1998 SPDR sectors; sector rotation is the classic momentum cross-section | 1998 |
| XLU | utilities, the ninth sector (defensive leg of the rotation) | Dec 2004 — verify |
| TLT, IEF | long and intermediate Treasuries: the bond leg | 2002 |
| GLD | gold: the commodity/safe-haven leg | Nov 2004 — verify |
| EFA, EEM | developed and emerging ex-US equity | 2001 / 2003 |
| EWJ, EWZ, EWG, EWU, EWA | single-country sleeves with distinct cycles | 1996 / 2000 / 1996 / 1996 / 1996 |
| VNQ, IYR | US REITs: the real-estate leg | Sep 2004 / Jun 2000 — verify |

That is 24 symbols. Excluded on purpose: XLC (2018), DBC/USO (2006), SLV (2006), HYG (2007), UUP (2007) —
late starts would either shorten every window or need a survivorship note for little added breadth (the
exclusion dates are among the figures awaiting verification).

**Claimed edge: a working number, motivated by pre-2022 literature.** Momentum premia were documented before
the holdout: Jegadeesh & Titman (1993) on 6–12 month formation portfolios; Moskowitz, Ooi & Pedersen (2012, JFE)
on time-series momentum across asset classes; Faber (2007) on relative strength in GTAA; Antonacci (2014) on
dual momentum, which the `floor` encodes. They motivate trying the rotation; they do not derive this
strategy's net per-trade edge, and no such derivation is offered. Published estimates are gross, pre-decay and
at other holding periods. **40 bps/trade net is a working number** (open question 2 for TJ). The gate turns
it into a trade-count requirement: by the implemented formula (`evaluate.power_trades`, budget 10, so z = 2.576)
at 40 bps with σ of 300–500 bps per trade it needs about 657–1,825 trades, i.e. about 131–365 closed trades a
year over a five-year holdout. A top-3 rotation holds at most three positions, so it may not produce that
rate; the dry run decides, and if it cannot, G-005 does not run — that is the gate doing its job, and it is
reported, not tuned around. Rejected alternatives: expressing momentum per-symbol
(`ret(126) > 0 and close > sma200`) with no engine change (a trend filter, not the rotation the published
evidence describes); a rank indicator inside the expression language (cross-sectional state cannot live in a
per-symbol expression without inventing a lag/argmax operator — larger, not smaller); the 12-1 month skip
(unchangeable truth: the fixed library has no skip operator; plain 126-day lookback is the honest available
proxy).

## 4. Breadth

Grow the universe along three axes, via new strategy/goal YAMLs only (no engine change):

| Axis | Candidates | Note |
|---|---|---|
| Sectors | complete the SPDR set (done in G-005), add XME, XHB if pre-2005 in the snapshot | verify first prints |
| Countries | EWM, EWS, EWT, EWW, EWH, EWP, EWI, EWL, EWQ, EPP | most date to 1996; verify |
| Asset classes | LQD, TIP, SHY, ICF, IYR, IEF | verify; SLV/DBC/USO/HYG/UUP start 2006–2007 — excluded, or the panel start moves |

**Survivorship (unquantified risk).** The universe is drawn from funds listed today, so any ETF closed before
2026 is absent. Which kinds of funds closed, how many, and how much bias their absence adds are not established
here; they are risks to be measured on the host at adoption, not assumed small. Any symbol whose history starts
after 2005 either truncates the panel or gets an explicit note in its `reason`.

**What breadth buys.** Not a formula. Trades needed depends on σ, the claimed edge and the trial budget, and the
gate remeasures σ. Trades per year depends on the rule. A per-symbol rule adds trades as symbols are added; a
top-N rotation holds at most `top` positions, so widening its candidate list does not by itself raise the trade
count — it can change how often the top-N membership turns over, and only the gate's dry run measures that. The
earlier rule of thumb (2–3× the trades from nine to ~25 ETFs, a 4–6 year answer) was unsupported and is
withdrawn. Whether any universe rescues a 20 bps claim on a five-year holdout, or the claim has to be larger, is
read from the gate's own numbers on the scorecard, not assumed.

## Constraints (unchanged)

- No gate, bar, cost model, trial budget or holdout limit is loosened. The power gate adds a precondition;
  it changes no existing threshold.
- Out of scope, with reasons: options (no historical chains, no pricing in the engine), shorting, leverage,
  intraday bars, live brokers and brokerage keys.
- `desk calibrate` controls must still pass (and must be re-run after the rotation merge — engine hash
  changes); `desk replay` must stay byte-identical, including on rotation schedules.
- The quant seat stays outside the engine hash.
- Costs stay 5 bps/side default, stricter allowed, looser not.

## Notes against the code (code wins; recorded here so the spec doesn't contradict the engine)

1. `evaluate.time_to_answer` hardcodes the holdout α (1.645+0.842). `SPEC.md`'s "95% confidence, 80% power"
   is therefore the holdout view only; the gate needs the α-parameterized version above (in-sample z=2.576
   at budget 10). Keep the displayed `time_to_answer` as-is; add the per-window gate numbers.
2. `goals.current()` reads `records[-1]['next_stage']` unconditionally — a `power_check` as the last ledger
   record would raise KeyError. The gate work must make the `power_check` record transparent to state
   derivation (`retire` and other existing record types keep their current visibility).
3. `SPEC.md` says the null uses "at least 20 × trial_budget / 0.05" clones; `assess()` uses
   `max(400, 400·trial_budget)` = 4,000 at budget 10 — agrees, no change.
4. The holdout look limit (3) and the frozen-fields list in `validate_fixed` are as specified. Adding
   `grandfathered` and `rotation` fields does not touch the frozen list.
5. The brief's measured years (~34 G-002, ~12 G-003) come from the live runs' `time_to_answer`; this spec
   does not re-derive σ — the gate recomputes per window from its own dry run.

## Tests and pressure test

- Unit tests: gate math in both windows at α = 0.05/trial_budget and at the pass/fail boundary; zero-trade
  and <30-trade dry runs;
  grandfathered goals skip the gate and appear flagged; a draft goal cannot run without a passing check;
  `claimed_edge_bps` unchanged between a failed and passing check; scorecard fields; rotation schema and
  determinism tests (section 3).
- Pressure script `docs/desk/pressure/6_power_gate.py` (throwaway style, like its siblings): synthetic
  snapshots with planted edges (0 / 20 / 40 bps) at two trade frequencies — sparse (~10/yr, G-002-like) and
  dense (~80/yr, rotation-like). Expected: the gate rejects sparse goals even when 40 bps is planted
  (frequency, not edge, is what's missing) and admits dense goals planted at 40 bps; 20 bps dense is the
  honest borderline case and its measured power is reported, not massaged. It must call the same gate code
  the engine uses. Every case uses synthetic σ = 120 bps per trade, trial budget 10, and the existing in-sample
  (2005-01-03..2021-12-31) and holdout (2022-01-03..2026-12-24) windows, and states its planted claimed edge
  (the 0 bps control claims 0 and must fail on edge alone), so each expected verdict is computable from the
  stated inputs. The
  20 bps dense case is the honest borderline: its test asserts measured holdout power in [0.70, 0.90] and
  reports the exact value.

## Build list

Each item is a natural standalone PR when run separately; an implementation card may bundle items into one
PR if the diff stays within the gate caps.

1. `desk/evaluate.py`: α-parameterized power function (z per window, σ, μ → trades needed, years) + tests.
2. `desk/goals.py`: `power_check` record type, draft-gate enforcement in `run_goal`/`iterate`,
   `power_check` records transparent in `current()`/`selected()`/`validate_fixed()`, `grandfathered` Goal field,
   informational checks for G-002/3/4 + tests.
3. `desk/report.py`: scorecard columns and the `UNDERPOWERED` flag (JSON and markdown) + tests.
4. `desk/strategy.py` + `desk/engine.py`: `rotation` schema, cross-sectional top-N scheduling, entry/exits
   optionality, determinism and no-lookahead tests; then `desk calibrate` on the new engine hash.
5. `strategies/G-005-momentum.yaml` + `goals/G-005-momentum.yaml` with the universe table above, claimed
   edge and its citations; its power_check is recorded at gate time on the host (the PR's tests verify the
   gate path on synthetic data) — G-005 runs only if it passes.
6. Breadth candidates staged as a doc + YAML PR — §4 above is the staged document (first prints and
   survivorship notes marked "verify at gate time on the host") — no goals enabled without their own power
   checks.
7. `docs/desk/pressure/6_power_gate.py` + README update.
8. `docs/desk/SPEC.md`: one line under Time to answer pointing here. Nothing else.

## Open questions for TJ

1. Grandfathering: G-002/3/4 keep their budgets, flagged `UNDERPOWERED` on the scorecard — confirm, or
   retire G-003 (its holdout already failed) and keep the other two?
2. G-005 claimed edge: is 40 bps/trade net the working number you want in the goal YAML, given the
   derivation has to cite the pre-2022 papers?
3. Rotation shape: weekly rebalance / 126-day lookback / top 3 of ~25 — or do you want monthly (fewer,
   fatter trades; the gate will likely reject it)?
4. Breadth: new universe goes into a *new* goal (G-006) rather than widening G-003 mid-flight — agree?
5. The holdout trade-frequency estimate is the in-sample rate scaled by sessions (no holdout prices read at
   draft). Acceptable, or do you want the holdout count measured from a holdout dry run (trade schedules
   only) and accept that peek?

