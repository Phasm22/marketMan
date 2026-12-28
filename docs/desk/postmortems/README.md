# Desk post-mortems: G-002, G-003, G-004

2026-12-28 · desk research (kanban t_fe63b1d3). Numbers appear at the precision TJ's card carried — those
the reviewer verified against TJ's words and the repo — plus full-precision values the desk agent read from
`desk status` / `desk scorecard --json` output and the host ledger on 2026-12-28 (excerpts in the card
brief's Facts appendix). The reviewer's materials could not include those outputs, so the full-precision
values were NOT independently re-verified in review; they are flagged for TJ's spot-check against the same
outputs on the host. Percentile readings and the rounded time-to-answer phrasing below are derived from
those records and labeled as such.

## What the three failures share

All three goals claim a 20 bps/trade edge, run long-only daily-bar rules with `idle: benchmark`, and hold
strategy positions on only a small fraction of days (exposure is the fraction of sleeve-sessions in strategy
positions, desk/evaluate.py:21; idle sleeves sit in SPY, desk/engine.py:94-112). The recorded
matched-random nulls adjudicate each strategy's terminal total return against 4,000 schedules preserving
its own trade counts and durations (desk/evaluate.py:27-68) — a percentile verdict, not an independence
estimate. Separately, the recorded time-to-answer figures (564.8 to 1,265.5 trades; 11.97 to 84.29
equivalent years across the in-sample records, and 12.16 on G-003's holdout look) are several times the
five-year holdout for every goal here — a model-based warning, not a measured claim (SPEC-power:37-43
states the power model behind those figures is uncalibrated against the verdict null):

| Goal | Exposure (run record) | Trades (in-sample) | Time to answer (run record) |
|---|---|---|---|
| G-002 | 0.12032710280373832 | 280 | 564.7873536446407 trades / 34.25864333332004 years |
| G-003 | 0.1039460020768432 | 1063 | 749.2567594474652 trades / 11.971281228759393 years in-sample; holdout 838.6363433849656 trades / 12.163457593418814 years |
| G-004 | 0.024636552440290758 | 255 | 1265.4802084232385 trades / 84.28657472846967 years |

The holdout window (2022-01-03 to 2026-12-24) is about five years; every time-to-answer above is several
times that. A goal whose model-based time-to-answer is 12–84 equivalent years cannot be expected to confirm
a 20 bps edge on fresh data within that holdout — the model's implication, not a proof (docs/desk/SPEC-power.md,
"Problem", records about 34 years for G-002 and 84 for G-004, and its section 1 explicitly leaves the
grandfathered budgets available). The pressure test measured the same thing from the other side: revised
gates find a planted 20 bps edge on nine ETFs only 9% of the time and 73% at 40 bps, and "G-002 is invested
12% of the time; it needs about +130 bps/trade more to match SPY" (docs/desk/SPEC.md, pressure-test table).

**This structural problem is now a gate, not advice.** The draft power gate (docs/desk/SPEC-power.md
section 1: ≥80% power in BOTH windows at trial-adjusted α = 0.05/trial_budget, trades_expected ≥ 30, from an
in-sample dry run) blocks this class before it spends a trial — with the caveat SPEC-power section 1 itself
states: the power model assumes independent trades, is uncalibrated against the matched-random verdict, and
is therefore necessary, not sufficient. Every goal in this document predates the gate; they are grandfathered
`UNDERPOWERED` with budgets kept (SPEC-power decision D1), and lifecycle decisions on them are TJ's (open
questions below).

## Engine hashes: what changed mid-ledger, and what "Verdicts valid" covers

The card's open question, answered from the code and the recorded outputs (historical particulars —
timestamps, per-run hash assignments, post-merge snapshot/engine ids, calibration rates — come from the
ledger and status reads excerpted in the facts appendix, which the reviewer's materials exclude; see the
provenance note above):

- `engine_hash()` is a hash over `desk/*.py` and the NumPy/pandas versions in use (desk/goals.py:82-87); it
  changes with any desk edit or library change, and every run key stamps it at run time (desk/goals.py:196).
  The ledger's run-key hash is the authoritative one per run — `desk replay` refuses when the saved
  `engine_hash` differs from the current one (desk/goals.py:369-375), and a power check from an old engine
  cannot authorize a run (desk/report.py:25).
- The 2026-12-28 reads reported: the calibration entry at 2026-12-27T19:04:35Z and run `R-4fc0255e4e65` record
  `engine_hash` `773afe0daecafc1222766b07df952340d6e2e77392a4b92bb47f9c7b299ccf75` (git_sha
  `9b3135927899fc63f69714d2bc4e1e85eeb0b93e`, snapshot `7f1ff76e8c084dc3…`); the scorecard's run key for
  `R-9cd7b7a58ff9` on the same snapshot records `e5f84254a9c57256ddd3d4e7863e6d463c9c5af316e7fd9a9cafd722d93b99d0`
  (both from the 2026-12-28 tool output; excerpts in the brief's Facts appendix, and like all
  full-precision figures there, not independently re-read by the reviewer). The hash changed between the
  two G-002 runs' records; because `engine_hash()` covers desk source AND the NumPy/pandas versions
  (desk/goals.py:82-87), the record shows the environment changed, not which input changed. The `9cec71c3…`
  hash a same-day status call reported was the then-current engine at read time (desk/report.py:54 reports
  `goals.engine_hash()`) — each figure was correct at its own instant; only the per-run key is
  authoritative for a verdict.
- After SPEC-power merged (PR #9, a9e9794), the live desk recalibrated on the new engine and passed: desk
  status (2026-12-28) shows snapshot `d1e4db70ef827c2df7300724eff9e51e87363a13061e8b5b286a843bbd5ad4d0`,
  engine `c63d23ce4fdf13baca3571f874e8552c7a8f5f3236a524531f7adc55f9c05349`, calibration passed with
  `no_edge_pass_rate` 0.06 and `planted_pass_rate` 1.0 (seed 1827), and prints `Verdicts valid: True`.
- What `Verdicts valid: True` covers: desk/report.py:50-54 — it is true when the last calibration record on
  the current engine hash passed. It does not re-validate runs written under older hashes, and it does not
  require a matching snapshot (desk/goals.py:317-319 checks by engine hash). The G-002/3/4 verdicts stand as
  recorded under their own engine hashes; whether any deserves a re-check under the current engine is a TJ
  decision (they are grandfathered UNDERPOWERED with budgets kept, and any new run re-gates on the current
  engine's calibration).

Conclusion, from what the 2026-12-28 reads reported (each item is a report of a read, verifiable only by
re-reading the same outputs on the host — the ledger is stored externally, desk/goals.py:90-98): the
run-key hash reported for the two G-002 runs differs, and the hash covers desk source and library versions
(desk/goals.py:82-87), so a changed digest alone cannot identify what changed — or even that the desk code
changed. The reads reported a passing calibration before PR #9 and a passing recalibration after it, and
they reported no counted verdict without a passing calibration; desk/report.py:50-54 checks only the latest
calibration for the current hash, so nothing here re-validates or re-dates historical verdicts. Whether
G-002/3/4's verdicts deserve a re-check under the current engine is the open question for TJ above (they
are grandfathered UNDERPOWERED with budgets kept, and any new run re-gates on the current engine's
calibration).

## Feeding G-006 (staged breadth goal)

G-006 is taken (SPEC-power section 4; `goals/staged/G-006-breadth.yaml` — the country and asset-class
names are in `strategies/G-006-breadth.yaml`, which the staged goal references). The candidate axes in docs/desk/SPEC-power.md section 4 — completing the
SPDR set (XME, XHB if pre-2005 in the snapshot), the country axis (EWM, EWS, EWT, EWW, EWH, EWP, EWI, EWL,
EWQ, EPP), and the asset-class axis (LQD, TIP, SHY, ICF) — need first-print and survivorship verification on
the host at G-006's gate time (SPEC-power section 4 leaves that to the host). This card adds no goal YAMLs;
new specs start at G-007 (docs/desk/SPEC-G-007-reversal.md) or park (docs/desk/SPEC-G-008-gap-fade.md).

## Open questions for TJ (lifecycle decisions on the grandfathered goals)

1. G-002 holds 9 unspent trials of a budget the holdout cannot resolve at 20 bps. Leave it parked as an
   `UNDERPOWERED` scorecard flag, or spend any of it (each further trial answers the same question)?
2. G-004 is the quant-seat experiment (SPEC-power section 1: "the thing under test is the seat, not the
   edge"). The current pipeline will spend its trial 2 ungated (desk/goals.py:333-334 skips the draft gate
   for grandfathered goals with prior runs; quant/seat.py:243-248 adds no check). Should the seat's next
   proposal be constrained to gate-passable shapes and pushed through the draft power gate first, or left
   as-is?
3. G-003 failed its one decisive holdout look. Keep the flag only, or retire the goal?
