"""Read-only scorecards over the ledger."""
from . import data, goals
from .common import state


def power(check):
    """The current power_check record as scorecard fields; all null (never recomputed) when the goal has none.

    smallest_edge_bps is the larger of the two windows' (None when either finds nothing up to the largest edge tried)."""
    keys = ('trades', 'power', 'smallest_edge_bps', 'false_pass', 'ok')
    windows = (check or {}).get('windows') or {}
    smallest = [(windows.get(w) or {}).get('smallest_edge_bps') for w in ('in_sample', 'holdout')]
    return {'check': check['id'] if check else None, 'passed': check['passed'] if check else None,
            'informational': check['informational'] if check else None, 'reason': check['reason'] if check else None,
            'smallest_edge_bps': max(smallest) if check and None not in smallest else None,
            'windows': {w: {k: (windows.get(w) or {}).get(k) for k in keys} for w in ('in_sample', 'holdout')}}


def current_check(goal, records):
    """The latest recorded check for what the goal would run NOW: its selected strategy, windows, edge, budget and engine.

    Another strategy's (or another window's) pass or failure is not this goal's; with no matching record it is None.
    Snapshots differ night to night, so the newest matching record on any snapshot stands for the goal."""
    try:
        spec = goals.selected(goal, records)
    except Exception:  # a strategy file that cannot load has no current check
        return None
    windows, engine = goals.config(goal)['windows'], goals.engine_hash()  # an old engine's check cannot authorize a run
    return next((r for r in reversed(records)
                 if r['type'] == 'power_check' and r['strategy_id'] == spec.id and r.get('goal_windows') == windows
                 and r['claimed_edge_bps'] == goal.claimed_edge_bps and r['trial_budget'] == goal.trial_budget
                 and r.get('engine_hash') == engine), None)


def scorecard(directory=None):
    all_records = [r['payload'] for r in goals.ledger()]
    cards = []
    for goal in goals.load_all(directory):
        records = [r for r in all_records if r.get('goal') == goal.id]
        stage, status = goals.current(goal, records)
        runs = {stage: next((r for r in reversed(records) if r['type'] == 'run' and r['stage'] == stage), None)
                for stage in ('in_sample', 'holdout', 'paper_forward')}
        latest = next((r for r in reversed(records) if r['type'] == 'run'), {})
        check = current_check(goal, records)
        cards.append({'id': goal.id, 'title': goal.title, 'hypothesis': goal.hypothesis, 'stage': stage, 'status': status,
                      'trials': {'used': len(goals.trials(records)), 'budget': goal.trial_budget},
                      'holdout_looks': len(goals.holdouts(records)), 'runs': runs,
                      'claimed_edge_bps': goal.claimed_edge_bps, 'measured_against': goal.measured_against, 'grandfathered': goal.grandfathered,
                      'power': power(check), 'flags': ['UNDERPOWERED'] if goal.grandfathered or (check and not check['passed']) else [],
                      **({'bar_freq': goal.bar_freq} if goal.bar_freq != 'daily' else {})})
    # Count all recorded goals, including ones no longer in the goals directory.
    trial_pairs = {(r['goal'], r['strategy_id']): r['goal_config']['trial_budget'] for r in all_records if r['type'] == 'run' and r['stage'] == 'in_sample'}
    looks = {(r['goal'], r['strategy_id']) for r in all_records if r['type'] == 'run' and r['stage'] == 'holdout'}
    # Daily controls only: a minute calibration (freq 'minute') covers minute goals, which run outside the daily timer.
    calibrations = [r for r in all_records if r['type'] == 'calibration' and r.get('freq', 'daily') == 'daily']
    current_calibration = next((r for r in reversed(calibrations) if r['engine_hash'] == goals.engine_hash()), None)
    return {'goals': cards, 'verdicts_valid': bool(current_calibration and current_calibration['passed']), 'holdout_looks': len(looks), 'expected_lucky_passes': sum(.05/b for b in trial_pairs.values()),
            'last_calibration': calibrations[-1] if calibrations else None,
            'last_snapshot': data.latest() if list((state()/'snapshots').glob('*.json.gz')) else None, 'engine_hash': goals.engine_hash()}


def markdown(card):
    lines = ['| Goal | Stage | Status | Trials | Holdout looks | Flags |', '|---|---|---|---|---|---|']
    for goal in card['goals']:
        lines.append(f"| {goal['id']} — {goal['title']} | {goal['stage']} | {goal['status']} | {goal['trials']['used']}/{goal['trials']['budget']} | {goal['holdout_looks']} | {' '.join(goal['flags'])} |")
    lines += ['', '| Goal | Edge (bps) | Window | Trades | Power | Smallest edge found (bps) | Lucky passes | Pass |', '|---|---|---|---|---|---|---|---|']
    for goal in card['goals']:
        p = goal['power']
        for window, w in p['windows'].items():
            if p['check'] is None:
                lines.append(f"| {goal['id']} | {goal['claimed_edge_bps']} | {window} | unavailable | unavailable | unavailable | unavailable | unavailable |")
            else:
                lines.append(f"| {goal['id']} | {goal['claimed_edge_bps']} | {window} | {w['trades']} | {w['power']} | {w['smallest_edge_bps']} | {w['false_pass']} | {w['ok']} |")
    for goal in card['goals']:
        for run in goal['runs'].values():
            if run:
                lines.extend(['', f"{goal['id']} {run['stage']} · {run['id']}", '', '| Metric | Strategy | SPY |', '|---|---|---|'])
                for name in ('total', 'cagr', 'sharpe', 'max_drawdown', 'exposure', 'trades', 'win_rate', 'payoff', 'expectancy_bps'):
                    lines.append(f"| {name} | {run['metrics'][name]} | {run['benchmark'][name]} |")
                lines.extend(['', '| Gate/bar | Value | Required | Passed | Decides |', '|---|---|---|---|---|'])
                for row in run['gates']+run['bars']:
                    lines.append(f"| {row['name']} | {row['value']} | {row['required']} | {row['passed']} | {row['decides']} |")
                r = run.get('regime')
                if r:  # informational, never decides; runs before 2026-12-30 have none
                    lines.append(f"Regime (informational): trending {r['trending']['trades']} trades at {r['trending']['mean_bps']} bps, "
                                 f"sideways {r['sideways']['trades']} at {r['sideways']['mean_bps']} bps; rank correlation {r['rank_correlation']}, "
                                 f"p {r['p_value']} ({r['shuffles']} shuffles).")
    lines += ['', f"Desk holdout looks: {card['holdout_looks']}; expected lucky passes: {card['expected_lucky_passes']:.4f}",
              f"Verdicts valid: {card['verdicts_valid']}; last calibration: {card['last_calibration']}",
              f"Snapshot: {card['last_snapshot']}; engine: {card['engine_hash']}"]
    return '\n'.join(lines)
