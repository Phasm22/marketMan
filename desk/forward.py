"""Daily stage advancement, append-only paper fills, and drift checks."""
from concurrent.futures import ProcessPoolExecutor
from contextlib import nullcontext
import json
import multiprocessing

from . import data, goals
from .common import append, lock, state


def fills(payload):
    snapshot = data.load(payload['snapshot_id'])
    output = []
    for trade in payload['trades']:
        for side in ('entry', 'exit'):
            day = trade[f'{side}_date']
            if day is None:
                continue
            factor = 1.
            for ex, ratio in snapshot['symbols'][trade['symbol']]['splits']:
                if ex > day:
                    factor *= ratio
            output.append({'date': day, 'symbol': trade['symbol'], 'side': 'buy' if side == 'entry' else 'sell',
                           'raw_price': trade[f'{side}_raw'], 'split_factor': factor,
                           'strategy_id': payload.get('strategy_id'), 'forward_start': payload.get('forward_start')})
    return sorted(output, key=lambda f: (f['date'], f['symbol'], f['side']))


def check_book(payload):
    """Caller owns the per-goal lock. Check every old fill before appending."""
    path = state()/'books'/f"{payload['goal']}.jsonl"
    old = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
    old = [f for f in old if f.get('strategy_id') == payload.get('strategy_id') and f.get('forward_start') == payload.get('forward_start')]
    new = fills(payload)
    if len(old) > len(new):
        raise ValueError(f"{payload['goal']}: signal drift: past fill disappeared")
    for a, b in zip(old, new):
        if any(a[k] != b[k] for k in ('date', 'symbol', 'side')):
            raise ValueError(f"{payload['goal']}: signal drift: date, symbol or side changed")
        expected = a['raw_price'] * a['split_factor'] / b['split_factor']
        if abs(b['raw_price']/expected - 1) > .001 + 1e-12:
            raise ValueError(f"{payload['goal']}: signal drift: raw fill price moved beyond 10 bps")
    for fill in new[len(old):]:
        append(path, fill)
    return len(new)-len(old)


def _advance(item):
    goal, snapshot_id = item
    transitions, errors, skipped = [], [], []
    try:
        with lock(goal.id):
            for _ in range(3):
                before, status = goals.current(goal)
                if before in ('retired', 'failed', 'passed', 'edge_only') or status == 'failed_trial':
                    break
                if before == 'paper_forward':
                    records = goals.history(goal.id)
                    start = next(r['forward_start'] for r in reversed(records) if r['type'] in ('run', 'reuse'))
                    spec = goals.selected(goal, records)
                    if data.last_date(data.load(snapshot_id), spec.symbols+['SPY']) < start:
                        break
                payload = goals.run_goal(goal, snapshot_id, _locked=True)
                after = payload['next_stage']
                if before != after:
                    transitions.append({'goal': goal.id, 'from': before, 'to': after, 'run': payload['id']})
                if after == before or payload['status'] == 'failed_trial':
                    break
    except goals.PowerGateRejected as exc:
        # Expected for a draft goal that is underpowered: the check is on the ledger, the goal stays in draft, nothing failed.
        skipped.append({'goal': goal.id, 'message': str(exc)})
    except Exception as exc:
        errors.append({'goal': goal.id, 'message': str(exc), 'code': 3 if isinstance(exc, data.DataMissing) else 1})
    return transitions, errors, skipped


def daily(directory=None, jobs=1, snapshot_id=None):
    if jobs not in (1, 2):
        raise ValueError('--jobs must be 1 or 2')
    errors = []
    all_goals = goals.load_all(directory, errors)
    count = len(all_goals) + len(errors)
    symbols, eligible, minute_goals = {'SPY'}, [], []
    for goal in all_goals:
        if goal.bar_freq == 'minute':
            minute_goals.append({'goal': goal.id, 'label': 'minute bars',
                                 'message': 'minute-bar goal: runs in the research lane (desk goal run), not the daily timer'})
            continue
        try:
            symbols.update(goals.selected(goal, goals.history(goal.id)).symbols)
            eligible.append(goal)
        except Exception as exc:
            errors.append({'goal': goal.id, 'message': str(exc), 'code': 1})
    summary = {'snapshot': snapshot_id, 'session': None, 'goals': count, 'transitions': [], 'errors': errors, 'skipped': minute_goals}
    try:
        previous = data.load(data.latest()) if list((state()/'snapshots').glob('*.json.gz')) else None
        snapshot_id = snapshot_id or data.save(data.fetch(symbols))
        snapshot = data.load(snapshot_id)
        summary.update(snapshot=snapshot_id, session=data.last_date(snapshot))
        if not goals.calibrated():  # new engine code: controls first
            goals.calibrate(snapshot_id)
    except Exception as exc:
        errors.append({'goal': None, 'message': str(exc), 'code': 3 if isinstance(exc, data.DataMissing) else 1})
        return summary
    # Siblings run first. Independent goals within a layer can use two processes.
    remaining = {g.id: g for g in eligible}
    with ProcessPoolExecutor(max_workers=jobs, mp_context=multiprocessing.get_context('spawn')) if jobs == 2 else nullcontext() as executor:
        while remaining:
            ready = [g for g in remaining.values() if g.sibling not in remaining]
            if not ready:
                errors.extend({'goal': g.id, 'message': 'cyclic sibling dependency', 'code': 1} for g in remaining.values())
                break
            items = [(g, snapshot_id) for g in ready]
            results = list(executor.map(_advance, items)) if executor else [_advance(i) for i in items]
            for transitions, failures, skips in results:
                summary['transitions'].extend(transitions)
                summary['skipped'].extend(skips)
                errors.extend(failures)
            for goal in ready:
                del remaining[goal.id]
    if previous and data.last_date(snapshot) <= data.last_date(previous):
        import sys
        print('no new session', file=sys.stderr)
    return summary

