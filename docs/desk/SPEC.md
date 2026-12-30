# Paper trading desk: spec

2026-12-27 · TJ + Claude Code · repo `Phasm22/marketMan` (base `dev`) · engine built by Codex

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
- **The path from data to trade is pure code.** Given the same snapshot, strategy hash and engine hash, a run gives
  byte-identical results. `desk replay <run_id>` proves it, and CI checks it.
- **The desk is a model, not a chat.** Strategies, goals, runs and verdicts are data. Anything an agent says
  about performance has to point at a run id.

## The target: what a goal has to beat

Win rate is reported but never decides anything. A random entry on SPY wins about 65% of 10-day holds, and a
take-profit/no-stop rule can win 77% on RKLB while losing money per trade (measured 2026-12-27, 10y daily bars).

A goal answers two separate questions, both after costs, on the same window and with the same capital:

**1. Is there an edge?** Measured with idle money in cash, so only the trades count.

| Gate | Stage | Criterion |
|---|---|---|
| **Matched random null** | in_sample | total return above the `1 - 0.05 / trial_budget` percentile of random-entry clones (same symbols, trade count and holding periods, seeded). Budget 10 means the 99.5th |
| **Fresh data** | holdout | above the 95th percentile of the same null, rebuilt inside the holdout window |
| **Still behaving** | paper_forward | ≥ 60 trading days **and** ≥ 30 closed trades, mean trade excess no worse than the one-sided 5% limit of its in-sample distribution, no kill switch, no signal drift |

**2. Is it worth leaving the index for?** Measured on the holdout with the goal's `idle` setting.

| Bar | Criterion |
|---|---|
| **Sharpe** | ≥ SPY total return (proxy for FXAIX/VOO) |
| **CAGR** | ≥ SPY minus the goal's allowed give-up (default 0) |
| **Drawdown** | ≤ SPY's max drawdown × the goal's ratio (default 1.1) |
| **Sibling** (optional) | beats the same strategy without the added feature, on every gate and bar |

`idle: benchmark` (default) parks unused money in SPY, which is what TJ's money does anyway. `idle: cash` earns the
actual 13-week T-bill rate (`^IRX`, in the snapshot), never a constant.

Final states: `passed` (both), `edge_only` (1 but not 2), `failed` (not 1). The exposure-matched hold, win rate and
payoff are reported, never decide.

**Costs.** 5 bps per side by default, stricter allowed, looser not. Parking idle money in SPY pays costs on that leg too.

**Trials.** A goal declares its `trial_budget` up front and every trial is judged at `0.05 / trial_budget`. The null uses
at least `20 × trial_budget / 0.05` clones, so the tail is resolved. When the budget is spent, the goal is done.

**Holdout burn.** One holdout evaluation per strategy, at most 3 per goal. The scorecard also shows desk-wide holdout
looks and expected lucky in-sample passes (the sum of `0.05 / trial_budget` over all trials), because goals share the same history.

**Time to answer.** Every goal shows how many trades and years it needs to detect its claimed edge (95% confidence, 80%
power). A goal that needs 20 years says so before it starts.
The per-window power gate that enforces this at draft is specified in [SPEC-power.md](SPEC-power.md).

**Universe honesty.** Symbols carry a one-line reason they were chosen. Single stocks picked today are flagged `hindsight`:
question 2 is then reported and can't pass, because random timing on NVDA/AAPL/MSFT beats SPY's CAGR 99% of the time.

## Pressure test, 2026-12-27

The first version of these bars was prototyped on real data and attacked with strategies whose true edge was planted.
G-002's holdout (2022 on) was not looked at. Code: `docs/desk/pressure/`.

| Finding | Measured | Change |
|---|---|---|
| Nothing could pass | 0 of 400 strategies passed in-sample, holdout and a 60-day forward, even with 80 bps/trade planted | Two questions, forward tests behavior, not proof |
| CAGR bar measured exposure | G-002 is invested 12% of the time; it needs about +130 bps/trade more to match SPY | Idle money parks in SPY |
| 60-day forward was noise | full bars passed 1.5% with no edge and 12% with 80 bps | Forward gate is "consistent with its backtest", with a trade minimum |
| Trial rule leaked | `1 - 0.05/trials` gives 17% false in-sample passes after 20 trials and 23% after 100 | Fixed budget, held at 5% |
| Concurrent goals leak | 20 no-edge goals, one trial each: 64% chance one clears the in-sample null | Holdout must also pass; luck is counted desk-wide |
| Sharpe-halving guard | SPY fails it against itself in 26% of windows | Null rebuilt inside the holdout |
| Kill switch hair trigger | SPY with 10 bps/day of noise is killed 25% of the time, median day 2 | 5% floor |
| Snapshot hash unstable | Yahoo's adjusted close differed on 25% of SPY rows between two fetches minutes apart, and every dividend rewrites all history | Hash raw bars + dividends + splits, adjust ourselves (matches Yahoo to 0.01 bp) |
| Constant 4% cash | adds 3%/yr to a mostly-cash strategy in 2014-2021 | Actual T-bill rate |
| Git sha in the run key | the daily job's own commits would invalidate every cached run and block replay | Key on a hash of the engine code |
| Stooq fallback | now behind a JavaScript bot check | Dropped. Yahoo refuses a fake browser name (429) and serves `marketMan-desk/0.1`: 40 of 40 back-to-back requests. A refused run exits 3 and retries up to three times that evening |
| Tiingo as a second source | vendors agree to 0.01% over the last year but differ by up to 5% on old prints (XLE, XLK opens up to 9%); XLF's 2016 XLRE spin-off is a split at Yahoo, a dividend at Tiingo | Fallback only, spliced: when Yahoo refuses after its retries, keep the last snapshot's Yahoo history and append only newer Tiingo days, refusing a seam that differs by more than 0.5%. ^IRX reuses the last snapshot's rate. The snapshot records `sources`. No new day from either source still exits 3 for the evening retry. Key: `~/.config/desk/tiingo.env` |
| Missed evenings | a run that skipped ten sessions ends with the same book and numbers as one that saw every day | None needed: every fetch carries full history |
| Controls proved little | one seeded random strategy is one draw; buy and hold has no valid clones | Controls test pass **rates** |

End to end, revised gates (question 1 and 2 together, nine ETFs, 400 strategies per row):

| Planted edge per trade | First version passes | Revised: edge found | Revised: beats the index |
|---|---|---|---|
| 0 bps | 0% | 0.3% | 0% |
| 10 bps | 0% | 0.5% | 0% |
| 20 bps | 0% | 9% | 5% |
| 40 bps | 0% | 73% | 72% |
| 80 bps | 0% | 94% | 94% |

Breadth is what makes a goal answerable: at 40 bps, SPY+QQQ alone finds the edge 17% of the time, nine ETFs 73%.

## Objects

| Object | Where | Identity | Contents |
|---|---|---|---|
| **Snapshot** | `~/.local/state/desk/snapshots/` | sha256 of raw daily bars + dividends + splits | symbols, range, source, OHLCV, events, T-bill rate. Only finished sessions |
| **Strategy** | `strategies/*.yaml` | `S-<sha8>` of the canonical YAML | indicators (fixed library), entry expression, exits (signal, target, stop, ATR trail, time). All signals on the close, all fills at the next open, equal sleeve per symbol |
| **Goal** | `goals/G-NNN-slug.yaml` | `G-NNN` | hypothesis, strategy, universe + reason, claimed edge, idle, costs, windows, trial budget |
| **Run** | append-only `~/.local/state/desk/ledger.jsonl` | `R-<sha12>` of its key | goal, stage, trial, strategy, snapshot and engine hashes, seed, metrics, baselines, verdicts; git sha and time as notes outside the compared payload |
| **Paper book** | `~/.local/state/desk/books/<goal>.jsonl` | per goal | append-only fills as seen on the day |

Run records stay on palindrome. The repo is public and the daily job never pushes to it.

## Goal lifecycle (several goals run at once, each on its own)

```
draft ──▶ in_sample ──▶ holdout ──▶ paper_forward ──▶ passed | edge_only
              │            │               │
              └────────────┴───────────────┴──▶ failed (the gate it missed, with run ids) · retired (TJ stopped it)
```

- Every transition is a run with a verdict. A new strategy version re-enters at `in_sample` as the next trial.
- Runs are idempotent, keyed by (goal, stage, strategy, snapshot, engine hash).
- Holdout and forward use the strategy frozen at that point.
- One file lock per goal, at most 2 at once. Goals never read each other's books.
- **Signal drift:** each day the frozen strategy is re-run from its forward start. A past fill that changes date, symbol or
  side, or moves more than 10 bps after splits, is an error: the data was revised or the engine peeked.
- **Kill switch:** forward drawdown above the larger of 5% and 1.5× SPY's over the same days.
- The daily timer runs after the US close in `background.slice` and notifies only on a stage change or an error.

## Seats and model placement

| Seat | Job | Model | Why · rejected alternative |
|---|---|---|---|
| Clerk | fetch daily bars, normalize, hash, snapshot | none | deterministic · rejected: Alpaca market data (needs an account and keys for no gain on daily bars) |
| Quant | propose the next strategy version for a goal from its ledger | cloud, outside the trade path. By hand (TJ, Claude Code, Codex) for most goals; for goals listed in `quant/config.yaml`, the quant seat: `claude -p` on Opus, no tools, one proposal per weekday evening, in-sample results only | open reasoning belongs in the cloud · rejected: local model (not narrow, no golden set), OpenRouter GLM (weaker at this, same cost class), and running it inside the engine (it lives in `quant/`, outside the engine hash) |
| Backtester | run a strategy on a snapshot | none | must replay exactly |
| Risk | position and exposure limits, cost model, per-goal kill switch in forward | none | rules, not judgment |
| Trader | turn signals into paper fills at the next open | none | rejected: Alpaca paper in v1 (extra hop and keys; optional adapter later behind the same interface) |
| Scorekeeper | verdicts, ledger, scorecard JSON + markdown | none | |
| Analyst (marketMan news) | headline → per-symbol, per-day sentiment feature in {-1, 0, 1, unsure} | local `qwen2.5:14b` under `LOCAL-TASK-CONTRACT.md` (golden set + eval before use) | narrow, high-volume, repeatable · rejected: cloud (cost per headline) and using it as a signal (11-05 decision). It is a feature that has to win a sibling goal |
| Reviewer | weekly prose over the scorecard: iterate, kill or keep | Hermes (cloud), read-only over runs | prose is cloud work · it cites run ids, never its own numbers |

## Seed goals

- **Controls** (`desk calibrate`, in CI and at every deploy). No-edge strategies must clear the 95th-percentile null 2-8% of
  the time, strategies with 80 bps/trade planted at least 80%, and buy and hold must tie SPY within 0.1%/yr. If one breaks, no verdict counts.
- **G-002 first swing goal.** RSI(2) mean reversion on SPY and QQQ: buy when RSI(2) < 10 and the close is above SMA(200),
  exit when the close is above SMA(5) or after 10 days.
- **G-003 the same rule with breadth.** G-002's rule on nine ETFs, because two symbols can't answer in a useful time.
- **G-004 auto-quant** (2026-12-27). The quant seat iterates on the nine ETFs with a budget of 10. See below.
- **G-009 trend pullback** (TJ, 2026-12-29). Buy pullbacks to the 20-50 day zone inside an uptrend, 3 ATR trailing exit,
  on 38 ETFs because nine cannot answer it. Claims 60 bps a trade: not derived from published evidence, it is the
  smallest edge the holdout can resolve at this rule's trade rate, so the claim under test is "at least 60 bps".
  Every run records the trending-vs-sideways regime measurement (`evaluate.regime`), which never decides; a
  regime-filtered sibling only makes sense if that measurement shows a gap.
- **G-010 news sibling** (phase 2). The better of the two plus a news filter. It has to beat its sibling.

## Surfaces

- CLI: `desk goal run|iterate|retire`, `desk daily`, `desk calibrate`, `desk status`, `desk replay <run_id>`, `desk scorecard --json|--md`.
- Scorecard view on Palindrome views, published by the daily job: one row per goal with stage, trials, each bar
  passed or missed, and run ids.
- Hermes (phase 2): a read-only `desk.status` capability, so "how are my goals" reads the ledger and not the chat's memory.

## Build

Codex wrote the engine from this spec; Claude Code reviewed it and checked it against the independent pressure-test
prototype. `deploy/` holds the user service and timer.

Phase 2: news analyst under the local contract, G-010. Done: Hermes `desk.status` (read-only capability), the quant seat.

## Quant seat (`quant/`)

TJ asked whether the agents can improve themselves. The seat that proposes can; the seats that judge cannot.

- `desk-quant.timer` runs weekdays at 17:17 New York, after the daily run. Each run is one step for G-004: propose
  a version, validate it (schema, allowed universe, no hindsight symbols, not a repeat), `desk goal iterate`, run
  in-sample, and if it clears, run the holdout straight away. One push per trial, with the run id.
- The brief holds the goal, the allowed universe, and every earlier in-sample trial with its numbers and the
  rationale given for it. Holdout runs only say "failed (numbers withheld)"; forward runs never appear.
- Three refused proposals in a run, or a model or transport failure, exit 1. When the goal finishes (budget or
  three holdout looks spent, or it reaches paper forward), the seat sends one message and disables its timer.
- Trail: proposals and rationales in `~/.local/state/desk/quant/G-004/`, one telemetry line per call in
  `quant/calls.jsonl` there, and the full strategy in every ledger run. `desk-quant brief G-004` prints what the
  model would see next. Trial 1 is committed as `strategies/G-004-trial-01.yaml`.
- Known limit: the model's training data covers 2022-2026, the holdout window. The prompt tells it to argue from
  what was known in 2021, but nothing can enforce that, so for G-004 a holdout pass is weaker evidence than for a
  hand-written goal, and paper forward is the real test.

## First verdicts, 2026-12-27

Live service, snapshot `7f1ff76e8c08`, controls passed (6.5% of no-edge strategies cleared, 100% of planted 80 bps found).

| Goal | Stage | Beats random timing | Needed | Result | Run |
|---|---|---|---|---|---|
| G-002, SPY + QQQ | in-sample | 90.9th percentile | 99.5th | trial 1 of 10 missed | `R-4fc0255e4e65` |
| G-003, nine ETFs | in-sample | 99.7th | 99.5th | cleared | `R-aa37fa2e6c34` |
| G-003, nine ETFs | holdout | 86.8th | 95th | **failed** | `R-f05004b7ae05` |

G-003 won 63% of its holdout trades and still trailed SPY, 8.7% to 10.8% a year.

## Done means

The controls hold, and G-002 and G-003 have verdicts from the live service on palindrome. The scorecard view shows every
gate with run ids, and `desk replay` reproduces a run exactly.
