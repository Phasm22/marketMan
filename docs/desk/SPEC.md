# Paper trading desk: spec

2026-12-27 · TJ + Claude Code · repo `Phasm22/marketMan` (base `dev`) · built by Codex through the coder loop, board `marketman-code`

## What this is

A paper-only desk whose job is to find out, with evidence, whether a swing strategy beats what TJ already does
(index funds) after costs. Failing is an outcome the desk is built to record: a goal that fails cleanly, with
a traceable reason, has done its job.

No live broker, no real orders, no brokerage keys. A live stage is out of scope and would be TJ's decision alone.

## Design rule: flatten the reasoning, keep the desk modeled

The 11-05 decision said MarketMan seats are paper-desk specialists and news context, not a trade signal. This
spec reads "flatten agent reasoning" as follows (the original note wasn't found on palindrome, so correct this
if it meant something else):

- **Every seat has one narrow job and a typed output.** No seat reasons end to end. An LLM's open reasoning is
  compiled ahead of time into a strategy spec (YAML, schema-validated). The engine executes it.
- **The path from data to trade is pure code.** Given the same snapshot, strategy hash and git sha, a run gives
  byte-identical results. `desk replay <run_id>` proves it, and CI checks it.
- **The desk is a model, not a chat.** Strategies, goals, runs and verdicts are data. Anything an agent says
  about performance has to point at a run id.

## The target: what a goal has to beat

Win rate is reported but never decides anything. A random entry on SPY wins about 65% of 10-day holds, and a
take-profit/no-stop rule can win 77% on RKLB while losing money per trade (measured 2026-12-27, 10y daily bars).
A goal passes only if it clears all of its bars, after costs, on the same window and with the same capital:

| Bar | Question it answers | Default criterion |
|---|---|---|
| **Buy and hold** (SPY total return, proxy for FXAIX/VOO) | Is this better than what TJ already does? | Sharpe ≥ benchmark Sharpe **and** CAGR ≥ benchmark CAGR minus the goal's allowed give-up (default 0) |
| **Exposure-matched hold** | Did it win only by holding cash in a crash? | beats benchmark scaled to the strategy's average exposure, plus cash yield on the rest |
| **Matched random null** | Is it skill, or just the base rate? | total return above the 95th percentile of 1,000 random-entry clones (same symbols, same number of trades, same holding-period distribution, seeded) |
| **Drawdown** | Can TJ actually hold it? | max drawdown ≤ benchmark max drawdown × the goal's ratio (default 1.0) |
| **Overfit guard** | Will it survive data it hasn't seen? | holdout Sharpe ≥ 50% of in-sample Sharpe, and the bar rises with every trial (below) |
| **Sibling goal** (optional) | Does an added feature (news, a filter) earn its place? | beats the same strategy without the feature, on every bar above |

Costs default to 5 bps of slippage per side, plus a next-open fill (signals on today's close, fill at tomorrow's
open). A goal can make them stricter, never looser.

**Trial adjustment.** Each new strategy version under a goal is one trial. The required null percentile is
`1 - 0.05 / trials` (trial 1: 95th, trial 5: 99th, trial 20: 99.75th), so iterating a hundred tweaks in-sample
can't manufacture a pass. The trial count is in every verdict.

**Holdout burn.** Each strategy hash gets one holdout evaluation. A goal gets at most 3 holdout evaluations in
total. After that it passes or fails on what it has.

## Objects

| Object | Where | Identity | Contents |
|---|---|---|---|
| **Snapshot** | data `~/.local/state/desk/snapshots/`, manifest in git `snapshots/*.json` | sha256 of the normalized bars | symbols, date range, source, adjusted daily OHLCV |
| **Strategy** | `strategies/*.yaml` | `S-<sha8>` of the canonical YAML | universe, indicators (fixed library), entry expression, exits (target, stop, ATR trail, time stop, signal exit), sizing, limits |
| **Goal** | `goals/G-NNN-slug.yaml` | `G-NNN` | hypothesis (one sentence), strategy refs, universe, bars to beat (table above, overridable), costs, windows (in-sample, holdout, forward start), trial budget, stage, status |
| **Run** | append-only `~/.local/state/desk/ledger.jsonl`, plus `runs/<run_id>.json` committed by the daily job | `R-<ulid>` | goal, stage, strategy hash, snapshot hash, git sha, seed, every metric, every baseline metric, verdict per bar, trial number |
| **Paper book** | `~/.local/state/desk/books/<goal>.jsonl` | per goal | fills, positions and cash for the forward stage. Goals never share a book |

## Goal lifecycle (several goals run at once, each on its own)

```
draft ──▶ in_sample ──▶ holdout ──▶ paper_forward (≥ 60 trading days) ──▶ passed
   │           │            │               │
   └───────────┴────────────┴───────────────┴──▶ failed (reason = the bar(s) it missed, with run ids)
                                                 retired (TJ stopped it)
```

- Every transition is a run with a verdict. Stages only move forward; a new strategy version re-enters at `in_sample`
  as the next trial.
- Runs are idempotent, keyed by (goal, stage, strategy hash, snapshot hash, git sha), so re-running returns the
  cached run.
- Concurrency: one process per goal, one file lock per goal, at most 2 at once (shared box). Goals never read
  each other's state, except that a sibling bar reads the sibling goal's latest run.
- The daily timer runs after the US close. It snapshots the day's bars, advances every `paper_forward` goal,
  writes the scorecard, and pushes only on a stage change (passed, failed). It runs in `background.slice`.

## Seats and model placement

| Seat | Job | Model | Why · rejected alternative |
|---|---|---|---|
| Clerk | fetch daily bars, normalize, hash, snapshot | none | deterministic · rejected: Alpaca market data (needs an account and keys for no gain on daily bars) |
| Quant | propose the next strategy version for a goal from its ledger | cloud, outside the trade path: TJ, Claude Code or Codex via a card, output must validate against the DSL schema | open reasoning belongs in the cloud · rejected: local model (not narrow, no golden set) and an in-loop auto-quant (overfits; phase 2, under the trial budget) |
| Backtester | run a strategy on a snapshot | none | must replay exactly |
| Risk | position and exposure limits, cost model, per-goal kill switch at 1.5× the benchmark drawdown in forward | none | rules, not judgment |
| Trader | turn signals into paper fills at the next open | none | rejected: Alpaca paper in v1 (extra hop and keys; optional adapter later behind the same interface) |
| Scorekeeper | verdicts, ledger, scorecard JSON + markdown | none | |
| Analyst (marketMan news) | headline → per-symbol, per-day sentiment feature in {-1, 0, 1, unsure} | local `qwen2.5:14b` under `LOCAL-TASK-CONTRACT.md` (golden set + eval before use) | narrow, high-volume, repeatable · rejected: cloud (cost per headline) and using it as a signal (11-05 decision). It is a feature that has to win a sibling goal |
| Reviewer | weekly prose over the scorecard: iterate, kill or keep | Hermes (cloud), read-only over runs | prose is cloud work · it cites run ids, never its own numbers |

## Seed goals

- **G-000 negative control.** Random entries on SPY. It must **fail** the null bar. If it passes, the evaluator is broken. Runs in CI.
- **G-001 positive control.** Buy and hold SPY. It must **tie** the benchmark (excess within ±0.1%/yr). Runs in CI.
- **G-002 first swing goal.** RSI(2) mean reversion on SPY and QQQ: buy when RSI(2) < 10 and the close is above SMA(200), exit when the close is above SMA(5) or after 10 days. This is a well-known public rule, used as the first honest test of the bars. TJ replaces or adds his own rules as G-003+.
- **G-010 news sibling** (phase 2). G-002 plus a news filter. It has to beat G-002.

## Surfaces

- CLI: `desk goal new|run|iterate|retire`, `desk status`, `desk replay <run_id>`, `desk scorecard --json|--md`.
- Scorecard view on Palindrome views, published by the daily job: one row per goal with stage, trials, each bar
  passed or missed, and run ids.
- Hermes (phase 2): a read-only `desk.status` capability, so "how are my goals" reads the ledger and not the chat's memory.

## Build plan (each card is one PR to `dev`, built by Codex)

Owner-side first (the gate refuses `.github/**`, `deploy/**`, `pyproject.toml`): Claude Code moves the old code to
`legacy/` and adds `desk/` with a pyproject, a pytest CI and this spec.

1. **Clerk + snapshots.** Yahoo chart adapter (unofficial endpoint, personal use, polite pacing) with a Stooq fallback; normalized bars; hash; manifest; fixture snapshot for tests.
2. **DSL + engine.** Strategy schema, indicator library, daily engine, next-open fills, costs, limits; determinism test (same inputs give the same bytes).
3. **Baselines + metrics.** Buy and hold, exposure-matched, matched random null (seeded), CAGR, Sharpe, max drawdown, expectancy, win rate and payoff (informational).
4. **Goals + ledger + verdicts.** Goal schema, trial adjustment, holdout burn, append-only ledger, run ids; G-000 and G-001 controls in CI.
5. **Runner + paper forward.** Idempotent runs, per-goal locks, parallelism cap, paper books, kill switch, `desk status`.
6. **Scorecard.** JSON + markdown output for the view; `desk replay`.

After 6: Claude Code adds `deploy/` (daily service + timer, owner-side), registers it in `apply-priorities`, deploys, and runs G-000, G-001 and G-002 through the real path.
Phase 2: news analyst under the local contract, G-010, Hermes `desk.status`, auto-quant under the trial budget.

## Done means

G-000 fails, G-001 ties and G-002 gets a verdict, all from the live timer on palindrome. The scorecard view
shows every bar with run ids, and `desk replay` reproduces a run exactly.
