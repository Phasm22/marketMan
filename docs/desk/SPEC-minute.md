# Minute bars: spec

Kanban `t_487b7138`. Built from the card's BRIEF as amended 2026-12-30 for the common-shift gate (`SPEC.md`, "Common-shift
null" and "Power on every trial"). Where this file and the code disagree, the code and its tests are the record; fix
whichever is wrong.

## Why

Daily-bar goals see edges of about 60-130 bps a trade against cash under the common-shift gate, so no open goal can
answer its claim. Intraday holds see a few bps a trade with the same 80% power (the amendment's feasibility run). This
lane gives the desk minute panels that run through the same engine, the same gates and the same constants. The real
backfill and any minute goal are later, separate work.

## Data: what it is

- Source `tiingo-iex-1min`: Tiingo's `/iex/<ticker>/prices?resampleFreq=1min&columns=open,high,low,close,volume`.
  These are **IEX-venue prints, not the consolidated tape**: IEX is a few percent of volume, so a minute can carry no
  print when the tape traded, and volume is IEX volume only. The source field says so, and so does every snapshot.
- Coverage starts about 2017 (Tiingo says August 2017; TJ measured 390 SPY bars on 2017-03-01 and none in 2016). G-008's
  pre-2017 gap history cannot come from here; its open item stays open.
- Corporate actions come from the Tiingo **daily** endpoint at seal time (the intraday endpoint has none), through the
  same `data.tiingo` / `normalize_tiingo` path daily snapshots use. `^IRX` (the risk-free leg) comes from the latest
  daily snapshot and is copied into the manifest under `irx`.

## Store

Under `state()` (`DESK_STATE`, default `~/.local/state/desk`; never in the repo, no `*.parquet` in git):

```
minute/shards/<aa>/<digest>.parquet   one (symbol, day) of raw IEX prints
minute/working.json                   backfill progress (mutable, resumable)
snapshots/minute/<identity>.json.gz   sealed manifest, canonical gzip JSON
latest_minute                         pointer to the newest sealed manifest (next to latest_snapshot)
```

- A shard holds one regular session of one symbol: `ts` (`YYYY-MM-DDTHH:MM`, New York exchange minute, 09:30-15:59,
  unique, ascending), `open/high/low/close` float64, `volume` int64. Only minutes that printed are stored.
- Shard identity = `digest(rows)`, `rows = [[ts, o, h, l, c, v], ...]`: the canonical-JSON sha256 daily snapshots use.
  **File bytes never enter a hash**, so identity does not depend on the pyarrow version. A shard is written once.
- Manifest: `{'freq': 'minute', 'source': 'tiingo-iex-1min', 'calendar': [date, ...], 'irx': <daily ^IRX entry>,
  'symbols': {sym: {'days': {date: shard_digest}, 'dividends': [[date, amount]], 'splits': [[date, ratio]]}}}`.
  Identity = `digest(manifest)`. `calendar` is the window's trading days (unique, ascending); `save` refuses a manifest
  without it or a shard day outside it. A trading day on which a symbol printed nothing is in `calendar` and absent
  from that symbol's `days`.
  `freq` absent means daily, so every existing snapshot and identity is untouched; `data.load` dispatches on layout.
- Size: about 13 KB a shard (measured on synthetic 390-minute days). 24 symbols × ~2,350 sessions (Aug 2017 to now) is
  about 56k shards and ~750 MB. Panels decode shards into float64 numpy directly; nothing materializes the store.

## Backfill (`desk minute backfill`)

- `desk minute backfill --symbols SPY QQQ ... --start 2017-08-01 --end 2026-12-31 [--pace 90] [--chunk-days 5]
  [--max-requests N]`. Reads `TIINGO_API_KEY` from the environment (host-side `~/.config/desk/tiingo.env`); no key is in
  the repo or the tests, which use fake sessions.
- **The key travels in the `Authorization: Token` header**, never the URL, and a refusal's message is `HTTP <status>`
  or the exception type with the key redacted, raised without its cause, so no traceback or log line can carry it.
- The calendar is the latest daily snapshot's SPY trading days in the window (an empty calendar refuses). Each request
  asks for `--chunk-days` consecutive pending days of one symbol. A response that stops early is not trusted past its
  last returned day: days before it are stored (or marked empty if the response skipped them), and the last returned
  day is kept only when it is proven whole: its last print is 15:59, or it was the only day asked for. Otherwise it is
  re-asked, and a request that stored nothing new is followed by a one-day request for that day (the choice is saved
  with the progress, so a `--max-requests 1` timer makes the same retry), so a real early close (a 13:00 half-day) is
  accepted from a request for it alone and a multi-day response cut short never is. A one-day response is at most 390
  rows; a row cap that small would cut every day, which the bars-per-day check (open item 3) catches.
- **Pacing:** `PACE_SECONDS = 90` between requests: 40 an hour and at most 960 a day, under the free tier's ~50/hour
  and ~1,000/day. The last request's time is saved with the progress, so the spacing holds across runs too: a timer
  that reruns the backfill every few minutes cannot burst. The 24-symbol, ~9.4-year backfill is ~11,300 requests at 5 days each: about 12 days of wall clock.
- **Resumable:** progress is written atomically after every request, so an interrupt, a 429 or any refusal leaves valid
  state and the next run continues. A refusal exits 3 (`DataMissing`) with progress saved.
- **Seal:** when nothing is pending for the requested symbols, a requested symbol with no prints at all in the window
  refuses (`no IEX prints for X ...; nothing sealed`, exit 3). Otherwise one daily-endpoint request per symbol fetches
  corporate actions, each checkpointed in the progress (a pause or refusal mid-seal keeps the ones fetched; new days
  for a symbol discard its checkpoint), and the manifest is sealed and pointed to by `latest_minute`. The manifest holds
  exactly the symbols asked for. Exit codes: 0 sealed; 4 paused by `--max-requests` with work pending (prints the
  pending symbol-days, or "corporate actions"); 3 refused, no key, or a symbol without prints.
- `desk minute show [id]` and `desk minute verify [id]` (re-decode every shard and check its digest; non-zero on any
  mismatch).

## Panels: the fixed grid

- Every session of the calendar is **390 slots**, 09:30-15:59, whatever printed. A slot with no IEX print (a thin
  minute, 13:00-15:59 on a half-day, or a whole trading day without prints) carries the last close forward with open =
  high = low = close and volume 0, and is **flagged untradable** (`tradable` column 0).
- **A fill needs a print in the fund and in SPY that minute.** `tradable` is the fund's print and SPY's print together,
  for every fund in the panel, so no fill, exit or benchmark parking ever prices against a forward-filled SPY.
- **History starts when every symbol has printed.** The panel drops whole leading sessions until the session that holds
  the last symbol's first print, so nothing before a symbol's first print is ever filled backward from a later price.
- **History ends at the calendar's end.** A sealed backfill covers every calendar day of every symbol (printed or
  confirmed empty), so a symbol that printed nothing on the last days gets flagged sessions there, and `last_date` is
  the calendar's last day. Whether a symbol prints later never changes an earlier window's sessions, so the full
  manifest and a manifest cut for a power check agree bar for bar (tested).
- **Half-days** keep 390 slots: the afternoon is flagged and flat. That keeps every session the same length, which is
  what lets the null shift by whole sessions (below). A shifted trade that sits over flagged slots earns their flat move.
  Tested (`test_the_grid_is_390_slots_and_flags_minutes_without_a_print`).
- **Splits:** shards store raw prints; the panel divides prices by the product of later splits (volume times it) when it
  builds the grid, from the manifest's `splits`. Dividends then go through the same `data.adjust` as-of adjustment daily
  frames use (ex-date semantics carry over to timestamps).
- **rf:** daily `^IRX` close / 100 / 252 / 390, forward-filled by day onto every slot of that session.
- Windows compare the timestamp's date part with ISO dates, so the end day's bars are included.
- The `Panel` carries `per_year` (252 daily, 252 × 390 = 98,280 minute) and `bars_per_session` (1 or 390);
  `panel.sessions` is bars / bars_per_session.

## Engine

- No DSL change. `schedule` reads numpy arrays extracted before its loop (same float ops, same order as before).
- **The engine never fills on a flagged slot.** A signal on or before an untradable slot fills at the next tradable one;
  an exit that lands on one waits for the next tradable slot; a rotation re-entry that snaps back onto the previous exit
  continues that trade, and a rotation entry that never got a tradable slot before its exit is dropped. A daily panel has
  no `tradable` column and the old code path runs unchanged. Tested (`test_the_engine_never_fills_on_a_flagged_slot`).
- `Exits.max_days`, `Rotation.rebalance_days` and trade `days` count **panel positions**: at minute frequency, minute
  bars, not sessions. A minute goal writes `max_days: 60` for an hour's hold.
- Regime filters run on whatever the panel's bars are; at minute frequency an SMA length counts minutes.

## Gates at minute frequency

Every constant is unchanged and tested: `MIN_SHIFT = 63` (sessions), `MIN_TRADES = 30`, `POWER = .8`, in-sample bar
`1 - 0.05/trial_budget`, holdout bar `.95`, cost default 5 bps with `ge=5`, trial budget `le=20`. A minute run's gate rows
carry the same names and thresholds as a daily run's (`test_gate_constants_are_unchanged_and_minute_gate_rows_match_daily`).

- **Session-aligned shifts.** `Book` learns `m = bars_per_session` and refuses a panel whose length is not whole
  sessions. The shift pool is every offset of at least 63 sessions either way, in whole sessions (`shift × m` bars), so a
  shifted trade keeps its time of day: open and close effects stay with the schedule and only alignment with the signal
  is lost. Wrapping happens at session boundaries. Shift zero still reproduces the booked trades from prices exactly, at
  both frequencies and under both references (tested).
- **Power counts sessions.** `evaluate.power`'s windows are measured in sessions: the in-sample window and holdout-length
  subwindows starting on session boundaries inside it. `holdout_sessions` counts trading days of the holdout calendar.
  Expected holdout trades = in-sample trades × holdout sessions / in-sample sessions. The minute power-check record adds
  `bar_freq: minute` to its key; daily records are unchanged. Tested.
- **252 × 390 is for metrics only** (Sharpe, CAGR exponent, from `panel.per_year`); half-days are ignored in that
  approximation. Nothing in the gate annualizes.
- **`measured_against`** carries over: cash for timing claims, peers for which-fund claims; both tested at minute
  frequency.

## Controls (`desk calibrate --minute`)

- Same three controls (independent no-edge, synchronized no-edge, planted) under both references, on a minute panel,
  with entries on tradable minute positions and session-aligned shifts. Control shapes for minute: about one trade per
  session per fund, 60-minute holds, a planted 10 bps edge (`evaluate.CONTROLS`). The daily controls are unchanged.
- Calibration records gain `freq`, `controls` and `sessions` for minute; a daily record's shape is unchanged (`freq`
  absent means daily). `desk status` and the scorecard count daily calibrations only.
- `run_goal` refuses a minute goal unless a passing minute calibration exists on the engine hash ("minute controls
  have not passed on this engine; run `desk calibrate --minute`"). The daily message is unchanged.
- On a synthetic 300-session, 3-fund panel (fat tails, a market factor, thin minutes, a half-day): cash no-edge 5.75%,
  synchronized 4.5%, planted 100%; peers 4.25%, 7.5%, 100%. About 41 s; in CI. The seed is fixed, so CI is
  deterministic; peers' synchronized rate sits near the 8% bound, which the live calibration must re-check.
- The live minute calibration runs after the real backfill (out of scope here).

## Goals

- `bar_freq: Literal['daily', 'minute'] = 'daily'`. `config()` drops the key when daily, so daily config hashes, run
  keys, run ids and replay are byte-identical. For a minute goal it is present and frozen by `validate_fixed`.
- A goal runs only on a snapshot of its own frequency (`data.latest_for`); mixing refuses with a named error.
- `forward.daily` (the evening timer) skips minute goals with a recorded reason: minute goals run in the research lane
  (`desk goal run`), not the 14:47 daily job.

## Deviations from the brief (deliberate)

1. **Raw prints in shards, split adjustment at panel build.** The brief put the split adjustment at fetch time. Corporate
   actions are only known at seal (they come from the daily endpoint), and a split announced after a shard is written
   would make stored shards stale. Raw shards stay valid forever; the manifest's `splits` decide the adjustment.
2. **Shard digests are verified on every decode** (panel, grid, `minute verify`), not all at load. Load checks the
   manifest hash and that every shard file exists; decoding 56k shards to load a manifest would cost minutes for nothing.
3. **The manifest carries `irx`**, so a minute snapshot is self-contained and its rf does not depend on which daily
   snapshot is latest at run time.
4. **A backfill seals only the symbols requested**, not every symbol in the working progress.
5. **`desk minute backfill` exits 4 when paused** by `--max-requests` with work pending, so a timer never reads a pause
   as success.

## Open items (for the first real backfill)

1. **Seam check:** compare each day's last IEX close with the daily snapshot's adjusted close. If Tiingo already serves
   split-adjusted intraday prices, the panel-time split adjustment double-adjusts and must be removed.
2. **390 bars and the bar label:** confirm Tiingo labels a minute by its start (09:30 is the first bar, 15:59 the last).
   A 16:00 bar would fall outside the grid and be dropped by `normalize`.
3. **Bars per day:** the paging rule never accepts a truncated day, but a day IEX served thin is stored as served;
   check the bars-per-day distribution after the backfill.
4. **Request caps:** confirm a 5-day, 1,950-row response is not truncated by Tiingo; if it is, lower `--chunk-days`.
5. **Timing:** measure a 10-year / 24-symbol panel build, a minute run and `desk calibrate --minute` on the real data
   (CI asserts correctness only). The minute calibration's cost is dominated by `simulate`'s pandas indexing.
6. **Live minute calibration** on the real panel before any minute goal runs.
