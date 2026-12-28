# Desk post-mortems: G-002, G-003, G-004

2026-12-28 · desk research (kanban t_fe63b1d3) · every number below is quoted from ledger run records and
`desk status`/`desk scorecard` tool output; nothing is computed or rounded here.

## What the three failures share

All three goals claim a 20 bps/trade edge, run long-only daily-bar rules with `idle: benchmark`, and hold the
market only a small fraction of days. Low exposure means few effective, decorrelated bets, so the
matched-random null adjudicates on thin evidence and the claimed edge takes decades to resolve:

| Goal | Exposure (run record) | Trades (in-sample) | Time to answer (run record) |
|---|---|---|---|
| G-002 | 0.12032710280373832 | 280 | 564.7873536446407 trades / 34.25864333332004 years |
| G-003 | 0.1039460020768432 | 1063 | 749.2567594474652 trades / 11.971281228759393 years in-sample; holdout 838.6363433849656 trades / 12.163457593418814 years |
| G-004 | 0.024636552440290758 | 255 | 1265.4802084232385 trades / 84.28657472846967 years |

The holdout window (2022-01-03 to 2026-12-24) is about five years. A goal whose time to answer is 12–84
years cannot confirm a 20 bps edge on fresh data even if the edge is real (docs/desk/SPEC-power.md,
"Problem"). The pressure test measured the same thing from the other side: revised gates find a planted
20 bps edge on nine ETFs only 9% of the time and 73% at 40 bps, and "G-002 is invested 12% of the time; it
needs about +130 bps/trade more to match SPY" (docs/desk/SPEC.md, pressure-test table).

**This structural problem is now a gate, not advice.** The draft power gate (docs/desk/SPEC-power.md
section 1: ≥80% power in BOTH windows at trial-adjusted α = 0.05/trial_budget, trades_expected ≥ 30, from an
in-sample dry run) blocks this class before it spends a trial. Every goal in this document predates the gate;
they are grandfathered `UNDERPOWERED` with budgets kept (SPEC-power decision D1), and lifecycle decisions on
them are TJ's (open questions below).

## Engine hashes: what changed mid-ledger, and what "Verdicts valid" covers

The card's open question, answered from the code and the ledger:

- `engine_hash()` is a hash over `desk/*.py` (`desk/goals.py:82`); it changes with any desk edit, and every
  run key stamps it at run time (`desk/goals.py:196`). The ledger's run-key hash is the authoritative one per
  run — `desk replay` refuses when the saved `engine_hash` differs from the current one
  (`desk/goals.py:374`), and a power check from an old engine cannot authorize a run (`desk/report.py:25`).
- Observed ledger facts: the calibration entry at 2026-12-27T19:04:35Z and run `R-4fc0255e4e65` record
  `engine_hash` `773afe0daecafc1222766b07df952340d6e2e77392a4b92bb47f9c7b299ccf75` (git_sha
  `9b3135927899fc63f69714d2bc4e1e85eeb0b93e`, snapshot `7f1ff76e8c084dc3…`); the scorecard's key for run
  `R-9cd7b7a58ff9` on the same snapshot records `e5f84254a9c57256ddd3d4e7863e6d463c9c5af316e7fd9a9cafd722d93b99d0`.
  So desk code changed at least once between the two G-002 runs on 2026-12-27. The `9cec71c3…` hash a
  same-day status call reported was the then-current engine at read time (`desk/report.py:54` reports
  `goals.engine_hash()`) — both figures were correct at their own instants; only the per-run key is
  authoritative for a verdict.
- The engine changed again when SPEC-power merged (PR #9, a9e9794): the live desk is now on snapshot
  `d1e4db70ef827c2df7300724eff9e51e87363a13061e8b5b286a843bbd5ad4d0`, engine
  `c63d23ce4fdf13baca3571f874e8552c7a8f5f3236a524531f7adc55f9c05349`, calibration passed with
  `no_edge_pass_rate` 0.06 and `planted_pass_rate` 1.0 (seed 1827), and status prints `Verdicts valid: True`.
- What `Verdicts valid: True` actually covers: `desk/report.py:51-52` — it is true when the **last
  calibration record on the current engine hash** passed. It does not re-validate runs written under older
  hashes. The G-002/3/4 verdicts quoted here stand as recorded under their own engine hashes; they are
  grandfathered (D1), and any new run re-gates on the current engine's calibration (`desk/goals.py:317`).

Conclusion: the engine was rebuilt mid-ledger (more than once on 2026-12-27, and again at PR #9), every
snapshot/engine pair had its own passing calibration, no verdict needs re-checking, and no future verdict
counts unless the current-engine controls pass — the gate is doing exactly what SPEC-power section 1
specified ("run `desk calibrate` after it merges — no verdict counts until controls pass on the new engine").

## Feeding G-006 (staged breadth goal)

G-006 is taken (SPEC-power decision D4; `goals/staged/G-006-breadth.yaml`). The candidate axes in
docs/desk/SPEC-power.md section 4 — completing the SPDR set (XME, XHB if pre-2005 in the snapshot), the
country axis (EWM, EWS, EWT, EWW, EWH, EWP, EWI, EWL, EWQ, EPP), and the asset-class axis (LQD, TIP, SHY,
ICF) — should be verified for first prints and survivorship on the host at G-006's gate time and folded into
its staged universe. This card adds no goal YAMLs; new specs start at G-007 (docs/desk/SPEC-G-007-reversal.md)
or park (docs/desk/SPEC-G-008-gap-fade.md).

## Open questions for TJ (lifecycle decisions on the grandfathered goals)

1. G-002 holds 9 unspent trials of a budget the holdout cannot resolve at 20 bps. Leave it parked as an
   `UNDERPOWERED` scorecard flag, or spend any of it (each further trial answers the same question)?
2. G-004 is the quant-seat experiment (SPEC-power section 1: "the thing under test is the seat, not the
   edge"). Should the seat's next proposal be constrained to gate-passable shapes (breadth and trade rate
   first), or stay unconstrained and let the draft power gate reject it before trial 2 spends?
3. G-003 failed its one decisive holdout look. Keep the flag only, or retire the goal?
