"""Pressure test 6, 2026-12-27: the draft power gate against planted edges at two trade frequencies.

Unlike its siblings this imports the engine: it calls desk.evaluate.power_gate, the same function
goals.power_check runs at draft. Every case uses sd = 120 bps per trade, trial budget 10, and the desk's
windows (in-sample 2005-01-03..2021-12-31, holdout 2022-01-03..2026-12-24). The planted edge is the goal's
claimed edge, which is what the gate uses (it never reads a measured mean), so each verdict follows from the inputs.
Sessions come from a US-federal-holiday weekday calendar, a close stand-in for the exchange calendar.

    python docs/desk/pressure/6_power_gate.py
"""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
import pandas as pd
from pandas.tseries.holiday import USFederalHolidayCalendar
from pandas.tseries.offsets import CustomBusinessDay

from desk import evaluate

SD, BUDGET = 120., 10
DAYS = CustomBusinessDay(calendar=USFederalHolidayCalendar())
IN_SESSIONS = len(pd.date_range('2005-01-03', '2021-12-31', freq=DAYS))
HOLDOUT_SESSIONS = len(pd.date_range('2022-01-03', '2026-12-24', freq=DAYS))
FREQUENCIES = {'sparse': 10, 'dense': 80}  # closed trades per year
EDGES = (0, 20, 40)


def case(per_year, edge):
    closed = round(per_year * IN_SESSIONS / 252)
    gate = evaluate.power_gate(edge, BUDGET, SD, closed, IN_SESSIONS, HOLDOUT_SESSIONS)
    expected = gate['windows']['holdout']['trades_expected']
    power = evaluate.power_at(expected, SD, edge, .05 / BUDGET) if edge > 0 else None
    return closed, gate, power


def main():
    print(f'sd {SD} bps, budget {BUDGET}, in-sample sessions {IN_SESSIONS}, holdout sessions {HOLDOUT_SESSIONS}')
    print(f'{"freq":7}{"edge":>5}{"closed":>8}{"exp IS":>8}{"exp HO":>8}{"needed":>8}{"years":>7}{"pass":>6}{"HO power":>10}')
    results = {}
    for name, per_year in FREQUENCIES.items():
        for edge in EDGES:
            closed, gate, power = case(per_year, edge)
            results[name, edge] = gate, power
            w = gate['windows']
            fmt = lambda v, f: '-' if v is None else format(v, f)
            print(f'{name:7}{edge:>5}{closed:>8}{fmt(w["in_sample"]["trades_expected"], ".1f"):>8}{fmt(w["holdout"]["trades_expected"], ".1f"):>8}'
                  f'{fmt(w["holdout"]["trades_needed"], ".1f"):>8}{fmt(w["holdout"]["years"], ".1f"):>7}{str(gate["passed"]):>6}{fmt(power, ".3f"):>10}')
    for name in FREQUENCIES:  # the 0 bps control fails on the edge alone
        gate, _ = results[name, 0]
        assert not gate['passed'] and 'positive' in gate['reason'], name
    for edge in (20, 40):  # sparse goals fail even with the edge planted: frequency is what is missing
        assert not results['sparse', edge][0]['passed'], edge
    sparse40 = results['sparse', 40][0]['windows']
    assert sparse40['in_sample']['ok'] and not sparse40['holdout']['ok']
    assert results['dense', 40][0]['passed']
    gate, power = results['dense', 20]  # the honest borderline: reported, not massaged
    print(f'dense 20 bps borderline: passes={gate["passed"]}, holdout power={power:.4f}')
    assert .70 <= power <= .90, power


if __name__ == '__main__':
    main()
