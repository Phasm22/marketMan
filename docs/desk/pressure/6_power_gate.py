"""Pressure test 6, 2026-12-27: the draft power gate, measured on synthetic snapshots with planted edges.

Unlike its siblings this imports the desk. For each case and trial it
  1. builds a synthetic snapshot (2005-01-03..2026-12-24) whose trades earn a planted gross edge of 0, 20 or 40 bps
     at two frequencies: sparse (2 symbols, ~10 trades a year, G-002-like) and dense (9 symbols, ~80 a year,
     rotation-like). Entries are volume spikes on a fixed calendar, so the rule `volume > 1000000` trades exactly
     there and holds a fixed number of days; per-trade sd is ~120 bps by construction, but the gate is not told so;
  2. runs the goal's draft gate through the shared code (goals._power_check: in-sample dry run, closed trades,
     trade_excess sd, evaluate.power_gate) at claimed edge = planted edge, trial budget 10, the desk's windows;
  3. measures what the gate reasons about on the holdout: runs the engine over the holdout, takes the per-trade excess
     (evaluate.trade_excess) and applies the one-sided z-test at the holdout alpha, 0.05 / 10.
It prints measured gate pass rates and measured holdout rejection rates (power; at planted 0 the false-positive rate)
next to the gate's predicted power, and asserts the verdicts from the measurements. The rejection rate is the power of
that per-trade normal-model test only. It does not calibrate the matched-random total-return verdict that adjudicates
real runs (SPEC-power.md, "The math the gate uses").

    python docs/desk/pressure/6_power_gate.py [--trials N]     # default 30; each trial builds and saves a 22-year snapshot, so allow minutes
"""
import argparse
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
os.environ.setdefault('DESK_STATE', tempfile.mkdtemp(prefix='desk-pressure-'))  # ledger and snapshots stay out of the repo
from statistics import NormalDist

import numpy as np
import pandas as pd

from desk import data, engine, evaluate, goals, strategy

BUDGET, SD_BPS, COST = 10, 120., 5
WINDOWS = {'in_sample': ['2005-01-03', '2021-12-31'], 'holdout': ['2022-01-03', '2026-12-24']}
DATES = pd.bdate_range(WINDOWS['in_sample'][0], WINDOWS['holdout'][1]).strftime('%Y-%m-%d').tolist()
# name: (symbols, days between a symbol's entries, days held)  ->  trades a year = symbols * 252 / period
FREQUENCIES = {'sparse': (2, 50, 5), 'dense': (9, 28, 3)}
EDGES = (0, 20, 40)


def bars(u, v, volume):
    log_open = np.r_[0., np.cumsum(u + v)[:-1]]
    opens = 100 * np.exp(log_open)
    closes = opens * np.exp(u)
    return {'bars': [[d, round(float(o), 4), round(float(max(o, c)) * 1.001, 4), round(float(min(o, c)) * .999, 4), round(float(c), 4), int(x)]
                     for d, o, c, x in zip(DATES, opens, closes, volume)], 'dividends': [], 'splits': []}


def snapshot_for(count, period, hold, edge_bps, rng):
    """Entries the day after each volume spike; the planted gross edge is spread over the held days. A trade's excess is
    measured against every same-length window, which includes the planted days, so the planting is grossed up by 1/(1 - hold/period)."""
    T, sd = len(DATES), SD_BPS / 1e4 / np.sqrt(hold)
    planted = edge_bps / 1e4 / (1 - hold / period)
    symbols = {}
    for j in range(count):
        u, v = rng.normal(0, .8*sd, T), rng.normal(0, .6*sd, T)
        volume = np.full(T, 100_000)
        spikes = np.arange(2 + (3*j) % period, T - hold - 2, period)
        volume[spikes] = 5_000_000
        for s in spikes:
            u[s+1:s+1+hold] += planted / hold
        symbols[f'S{j+1}'] = bars(u, v, volume)
    symbols['SPY'] = bars(rng.normal(0, .0006, T), rng.normal(0, .0004, T), np.full(T, 1_000_000))
    symbols['^IRX'] = {'bars': [[d, 3., 3., 3., 3., 0] for d in DATES], 'dividends': [], 'splits': []}
    spec = strategy.Strategy.model_validate({'name': f'planted {edge_bps}', 'universe': [{'symbol': f'S{j+1}', 'reason': 'synthetic'} for j in range(count)],
                                             'indicators': {}, 'entry': 'volume > 1000000', 'exits': {'max_days': hold}})
    return {'symbols': symbols}, spec


def trial(freq, edge, seed):
    count, period, hold = FREQUENCIES[freq]
    snapshot, spec = snapshot_for(count, period, hold, edge, np.random.default_rng(seed))
    identity = data.save(snapshot)
    goal = goals.Goal.model_validate({'id': f'G-{freq}-{edge}', 'title': 'pressure', 'hypothesis': 'planted', 'strategy': 'unused.yaml',
                                      'claimed_edge_bps': edge, 'idle': 'cash', 'cost_bps': COST, 'trial_budget': BUDGET, 'windows': WINDOWS})
    check = goals._power_check(goal, spec, identity)  # the gate's own path, ledger record included
    panel = data.panel(snapshot, spec.symbols, *WINDOWS['holdout'])
    excess = evaluate.trade_excess(panel, engine.run(panel, spec, COST, 'cash').trades)
    z = excess.mean() / (excess.std(ddof=0) / np.sqrt(len(excess))) if len(excess) > 1 and excess.std(ddof=0) > 0 else 0.
    return {'passed': check['passed'], 'reason': check['reason'], 'closed': check['trades_closed'], 'expected_ho': check['windows']['holdout']['trades_expected'],
            'needed': check['windows']['holdout']['trades_needed'], 'sd_bps': check['windows']['in_sample']['sd_bps'],
            'ho_trades': len(excess), 'ho_mean_bps': float(excess.mean()) * 1e4 if len(excess) else None,
            'reject': bool(z > NormalDist().inv_cdf(1 - .05 / BUDGET))}


def mean(rows, key):
    values = [r[key] for r in rows if r[key] is not None]
    return float(np.mean(values)) if values else None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--trials', type=int, default=30)
    n = parser.parse_args().trials
    print(f'budget {BUDGET}, holdout alpha {.05 / BUDGET}, {n} trials per case, planted gross edge = claimed edge')
    print(f'{"case":11}{"gate pass":>10}{"closed IS":>10}{"exp HO":>8}{"needed":>8}{"sd bps":>8}{"HO mean":>9}{"HO power":>10}{"+-2se":>7}{"predicted":>10}')
    results = {}
    for freq in FREQUENCIES:
        for edge in EDGES:
            rows = [trial(freq, edge, 1000*i + 7*edge + len(freq)) for i in range(n)]
            rate = float(np.mean([r['passed'] for r in rows]))
            power = float(np.mean([r['reject'] for r in rows]))
            se = float(np.sqrt(power * (1 - power) / n))
            sd, expected = mean(rows, 'sd_bps'), mean(rows, 'expected_ho')
            predicted = evaluate.power_at(expected, sd, edge, .05 / BUDGET) if edge > 0 and expected else None
            results[freq, edge] = {'rate': rate, 'power': power, 'se': se, 'rows': rows}
            fmt = lambda v, f: '-' if v is None else format(v, f)
            print(f'{freq + " " + str(edge):11}{rate:>10.2f}{fmt(mean(rows, "closed"), ".0f"):>10}{fmt(expected, ".0f"):>8}{fmt(mean(rows, "needed"), ".0f"):>8}'
                  f'{fmt(sd, ".0f"):>8}{fmt(mean(rows, "ho_mean_bps"), ".1f"):>9}{power:>10.3f}{2*se:>7.3f}{fmt(predicted, ".3f"):>10}')
    # Verdicts, from the measurements above.
    for freq in FREQUENCIES:  # the 0 bps control claims 0 and fails on that alone, whatever the data say
        assert results[freq, 0]['rate'] == 0 and all('positive' in r['reason'] for r in results[freq, 0]['rows']), freq
    for edge in (20, 40):  # sparse goals fail even with the edge planted: it is frequency that is missing
        assert results['sparse', edge]['rate'] == 0, edge
    assert results['dense', 40]['rate'] == 1 and results['dense', 40]['power'] >= .95
    dense20 = results['dense', 20]  # the honest borderline: reported as measured, pass rate included
    print(f'dense 20 bps borderline: gate pass rate {dense20["rate"]:.2f}, measured holdout power {dense20["power"]:.3f} +- {2*dense20["se"]:.3f}')
    assert dense20['power'] - 2*dense20['se'] <= .90 and dense20['power'] + 2*dense20['se'] >= .70  # [0.70, 0.90] up to sampling error


if __name__ == '__main__':
    main()
