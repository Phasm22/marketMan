"""Performance statistics and matched random-entry controls."""
from statistics import NormalDist

import numpy as np
import pandas as pd

from . import engine


def metrics(equity, rf, trades=(), held=None):
    values = np.asarray(equity, float)
    if not len(values) or np.any(values <= 0) or not np.all(np.isfinite(values)):
        raise ValueError('equity must be finite and positive')
    daily = values / np.r_[1., values[:-1]] - 1
    excess = daily - np.asarray(rf)
    std = excess.std(ddof=0)
    closed = np.array([t['net_return'] for t in trades if t['exit_date'] is not None])
    wins, losses = closed[closed > 0], closed[closed < 0]
    return {'total': float(values[-1] - 1), 'cagr': float(values[-1] ** (252 / len(values)) - 1),
            'sharpe': float(excess.mean() / std * np.sqrt(252)) if std > 1e-15 else 0.,
            'max_drawdown': float(np.max(1 - np.r_[1., values] / np.maximum.accumulate(np.r_[1., values]))),
            'exposure': float(np.mean(held)) if held is not None else 1., 'trades': len(closed),
            'win_rate': float(np.mean(closed > 0)) if len(closed) else None,
            'payoff': float(wins.mean() / -losses.mean()) if len(wins) and len(losses) else None,
            'expectancy_bps': float(closed.mean() * 10000) if len(closed) else None}


def placements(lengths, T, count, rng):
    """Permute durations, then split spare days with sorted uniform cuts."""
    lengths = np.asarray(lengths, dtype=int)
    k = len(lengths)
    free = T - int(lengths.sum()) - max(0, k-1)
    if free < 0 or np.any(lengths <= 0):
        raise ValueError('holding lengths too dense to place with one flat day')
    order = np.argsort(rng.random((count, k)), axis=1)
    spans = lengths[order]
    cuts = np.sort(rng.integers(0, free+1, size=(count, k)), axis=1)
    starts = cuts + np.cumsum(spans, axis=1) - spans + np.arange(k)
    return starts, starts + spans


def _clone_totals(panel, lengths, count, rng, cost_bps):
    T, totals = len(panel.dates), np.zeros(count)
    rf_log = np.r_[0., np.cumsum(np.log1p(panel.rf.loc[panel.dates].to_numpy()))]
    cost_log = np.log1p(-cost_bps / 10000)
    for symbol, df in panel.frames.items():
        spans = lengths.get(symbol, [])
        base = rf_log[-1]
        if not spans:
            totals += np.exp(base)
            continue
        prices = df.loc[panel.dates]
        opens = np.r_[prices.open.to_numpy(), prices.close.iloc[-1]]
        logs = np.log(opens)
        for lo in range(0, count, 256):
            a, b = placements(spans, T, min(256, count-lo), rng)
            contribution = logs[b] - logs[a] + cost_log * (1 + (b < T)) - (rf_log[b] - rf_log[a])
            totals[lo:lo+len(a)] += np.exp(base + contribution.sum(axis=1))
    return totals / len(panel.frames) - 1


def null(panel, result, count=4000, seed=0, cost_bps=5):
    lengths = {s: [t['days'] for t in result.trades if t['symbol'] == s] for s in panel.frames}
    if not result.trades:
        return {'percentile': None, 'reason': 'zero trades', 'count': 0}
    if any(sum(ls) + max(0, len(ls)-1) > len(panel.dates) for ls in lengths.values()):
        return {'percentile': None, 'reason': 'holding lengths too dense to place', 'count': 0}
    returns = _clone_totals(panel, lengths, count, np.random.default_rng(seed), cost_bps)
    return {'percentile': float(np.mean(returns < result.equity.iloc[-1]-1)), 'reason': None, 'count': count}


def trade_excess(panel, trades):
    output, means = [], {}
    for trade in trades:
        if trade['exit_date'] is None:
            continue
        symbol, days = trade['symbol'], trade['days']
        key = symbol, days
        if key not in means:
            opens = panel.frames[symbol].loc[panel.dates].open.to_numpy()
            means[key] = float(np.mean(opens[days:] / opens[:-days] - 1))
        output.append(trade['gross_return'] - means[key])
    return np.asarray(output)


def time_to_answer(sd_excess, claimed_edge_bps, trades_per_year):
    if claimed_edge_bps <= 0 or trades_per_year <= 0 or sd_excess is None:
        return {'trades': None, 'years': None}
    n = ((1.645 + .842) * sd_excess / (claimed_edge_bps/10000)) ** 2
    return {'trades': float(n), 'years': float(n/trades_per_year)}


POWER_Z = .842  # z for 80% power, as in time_to_answer
MIN_TRADES = 30


def power_trades(sd_bps, edge_bps, alpha):
    """Trades a one-sided test at `alpha` needs for 80% power: ((z(1-alpha) + .842) * sd / edge) ** 2.

    `time_to_answer` hardcodes the holdout alpha; this is the same formula with alpha as a parameter.
    None when the inputs cannot produce a number (no sd, nonpositive edge)."""
    if sd_bps is None or edge_bps is None or edge_bps <= 0:
        return None
    return float(((NormalDist().inv_cdf(1 - alpha) + POWER_Z) * sd_bps / edge_bps) ** 2)


def power_at(trades, sd_bps, edge_bps, alpha):
    """Power of that one-sided test when `trades` trades are available: Phi(sqrt(n) * edge / sd - z(1-alpha))."""
    if sd_bps is None or edge_bps is None or edge_bps <= 0 or trades <= 0:
        return 0.
    if sd_bps == 0:
        return 1.
    return float(NormalDist().cdf(np.sqrt(trades) * edge_bps / sd_bps - NormalDist().inv_cdf(1 - alpha)))


def power_gate(edge_bps, trial_budget, sd_bps, closed, in_sessions, holdout_sessions, minimum=MIN_TRADES):
    """The draft power gate, from a dry run's numbers. Used verbatim by goals.power_check and the pressure script.

    `closed` closed trades over `in_sessions` in-sample sessions; the holdout expectation is that annualized rate times
    the holdout's length in years. Both windows use alpha = 0.05 / trial_budget at the goal's claimed edge."""
    alpha = .05 / trial_budget
    names = ('in_sample', 'holdout')
    if edge_bps <= 0:  # rejected before any computation; it can never pass
        return {'passed': False, 'reason': f'claimed edge must be positive (got {edge_bps} bps)',
                'windows': {w: {'alpha': alpha, 'trades_expected': None, 'sd_bps': None, 'trades_needed': None, 'years': None, 'ok': False} for w in names}}
    rate = closed * 252 / in_sessions if in_sessions else 0.
    expected = {'in_sample': float(closed), 'holdout': float(rate * (holdout_sessions / 252))}
    windows, reasons = {}, []
    needed = power_trades(sd_bps, edge_bps, alpha)
    for w in names:
        ok = expected[w] >= minimum and needed is not None and needed <= expected[w]
        windows[w] = {'alpha': alpha, 'trades_expected': expected[w], 'sd_bps': sd_bps, 'trades_needed': needed,
                      'years': float(needed / rate) if needed is not None and rate > 0 else None, 'ok': bool(ok)}
        if expected[w] < minimum:
            reasons.append(f'{w}: {expected[w]:.1f} trades expected, minimum {minimum}')
        elif needed is None:
            reasons.append(f'{w}: no closed trades to measure sd')
        elif needed > expected[w]:
            reasons.append(f'{w}: needs {needed:.1f} trades at {edge_bps} bps, expects {expected[w]:.1f}')
    passed = all(v['ok'] for v in windows.values())
    return {'passed': passed, 'reason': None if passed else '; '.join(reasons), 'windows': windows}


REGIME = {'lookback': 63, 'atr': 14, 'threshold': 8.}  # fixed before any goal used it (TJ's trending-vs-sideways question)


def regime(panel, trades, seed, shuffles=2000):
    """Informational, never decides: does a trade's result depend on how strongly its symbol was trending?

    Score at the signal close (the session before the fill) = ret(63) / (atr(14) / close): the 3-month move in daily
    ranges. A random walk's 3-month move is about sqrt(63) ~ 8 daily ranges, so >= 8 is "trending", below is "sideways".
    Reports both groups' mean trade excess, the rank correlation of score with excess, and a two-sided permutation
    p-value (scores shuffled across trades, seeded). Trades on the same days are not independent; the p-value is
    descriptive, like win rate."""
    from .strategy import Indicator, indicator
    closed = [t for t in trades if t['exit_date'] is not None]
    excess = trade_excess(panel, closed)
    cache, scores = {}, []
    for trade in closed:
        symbol = trade['symbol']
        if symbol not in cache:
            df = panel.frames[symbol]
            atr = indicator(df, Indicator(fn='atr', args=[REGIME['atr']]))
            cache[symbol] = (df.close / df.close.shift(REGIME['lookback']) - 1) / (atr / df.close)
        series = cache[symbol]
        position = series.index.get_loc(trade['entry_date'])
        scores.append(float(series.iloc[position - 1]) if position > 0 else float('nan'))
    scores = np.asarray(scores)
    keep = np.isfinite(scores)
    scores, excess = scores[keep], excess[keep]
    group = lambda mask: {'trades': int(mask.sum()), 'mean_bps': float(excess[mask].mean() * 1e4) if mask.any() else None}
    trending, sideways = group(scores >= REGIME['threshold']), group(scores < REGIME['threshold'])
    out = {**REGIME, 'trades': int(len(scores)), 'trending': trending, 'sideways': sideways,
           'difference_bps': None, 'rank_correlation': None, 'p_value': None, 'shuffles': shuffles, 'decides': False}
    if trending['mean_bps'] is not None and sideways['mean_bps'] is not None:
        out['difference_bps'] = trending['mean_bps'] - sideways['mean_bps']
    if len(scores) >= 30 and np.ptp(scores) > 0 and np.ptp(excess) > 0:
        rank = lambda x: (pd.Series(x).rank().to_numpy() - (len(x) + 1) / 2)
        a, b = rank(scores), rank(excess)
        a, b = a / np.linalg.norm(a), b / np.linalg.norm(b)
        observed = float(a @ b)
        rng = np.random.default_rng(seed)
        shuffled = np.array([a[rng.permutation(len(a))] @ b for _ in range(shuffles)])
        out['rank_correlation'] = observed
        out['p_value'] = float((1 + np.sum(np.abs(shuffled) >= abs(observed))) / (shuffles + 1))
    return out


def row(name, value, required, passed, decides=True):
    return {'name': name, 'value': value, 'required': required, 'passed': bool(passed), 'decides': decides}


def assess(panel, strategy, goal, stage, seed, reference=None, sibling=None):
    cash = engine.run(panel, strategy, goal.cost_bps, 'cash')
    result = cash if goal.idle == 'cash' else engine.run(panel, strategy, goal.cost_bps, goal.idle)
    rf = panel.rf.loc[panel.dates]
    stats = metrics(result.equity, rf, result.trades, result.held)
    baseline = metrics(engine.benchmark(panel), rf)
    excess = trade_excess(panel, cash.trades)
    sd = float(excess.std(ddof=0)) if len(excess) else None
    answer = time_to_answer(sd, goal.claimed_edge_bps, len(excess)*252/len(panel.dates))
    if stage != 'paper_forward':
        matched = null(panel, cash, max(400, 400*goal.trial_budget), seed, goal.cost_bps)
        threshold = 1 - (.05/goal.trial_budget if stage == 'in_sample' else .05)
        gates = [row('matched_random_null', matched['percentile'], threshold,
                     matched['percentile'] is not None and matched['percentile'] > threshold)]
    else:
        matched = None
        ref = reference or {}
        limit = ((ref.get('excess_mean') or 0) - 1.645 * (ref.get('excess_sd') or 0) / np.sqrt(max(1, len(excess))))
        kill = stats['max_drawdown'] > max(.05, 1.5*baseline['max_drawdown'])
        gates = [row('sessions', len(panel.dates), 60, len(panel.dates) >= 60),
                 row('closed_trades', len(excess), 30, len(excess) >= 30),
                 row('mean_trade_excess', float(excess.mean()) if len(excess) else None, float(limit), len(excess) > 0 and excess.mean() >= limit),
                 row('kill_switch', kill, False, not kill), row('signal_drift', False, False, True)]
    bars = [row('sharpe', stats['sharpe'], baseline['sharpe'], stats['sharpe'] >= baseline['sharpe']),
            row('cagr', stats['cagr'], baseline['cagr']-goal.giveup, stats['cagr'] >= baseline['cagr']-goal.giveup),
            row('drawdown', stats['max_drawdown'], baseline['max_drawdown']*goal.dd_ratio, stats['max_drawdown'] <= baseline['max_drawdown']*goal.dd_ratio),
            row('universe_honesty', not any(s.hindsight for s in strategy.universe), True, not any(s.hindsight for s in strategy.universe))]
    if goal.sibling:
        other = {r['name']: r for r in (sibling or {}).get('gates', []) + (sibling or {}).get('bars', [])}
        checks = []
        for r in gates + bars:
            peer = other.get(r['name'])
            if peer is None or peer['value'] is None or r['value'] is None:
                checks.append(False)
            elif r['name'] == 'drawdown':
                checks.append(r['value'] <= peer['value'])
            else:
                checks.append(r['passed'] and r['value'] >= peer['value'])
        bars.append(row('sibling', all(checks), True, all(checks)))
    if stage != 'holdout':
        for bar in bars:
            bar['decides'] = False
    exposure = stats['exposure']
    matched_hold = metrics(engine.benchmark(panel)*exposure + np.cumprod(1+rf.to_numpy())*(1-exposure), rf)
    bars += [row('win_rate', stats['win_rate'], None, True, False), row('payoff', stats['payoff'], None, True, False),
             row('exposure_matched_hold', matched_hold['total'], None, True, False)]
    indices = np.unique(np.linspace(0, len(panel.dates)-1, min(200, len(panel.dates)), dtype=int))
    spy = engine.benchmark(panel)
    return {'metrics': stats, 'benchmark': baseline, 'cash_metrics': metrics(cash.equity, rf, cash.trades, cash.held), 'exposure_matched_hold': matched_hold,
            'null': matched, 'gates': gates, 'bars': bars, 'time_to_answer': answer, 'regime': regime(panel, cash.trades, seed),
            'excess_mean': float(excess.mean()) if len(excess) else None, 'excess_sd': sd,
            'trades': result.trades, 'sessions': len(panel.dates),
            'equity': [{'date': panel.dates[i], 'strategy': float(result.equity.iloc[i]), 'spy': float(spy.iloc[i])} for i in indices]}


def calibrate(panel, seed=1827):
    """Independent random schedules versus the same matched null used in verdicts."""
    rng = np.random.default_rng(seed)
    T, rates = len(panel.dates), []
    for alpha, count in ((0., 400), (.008, 200)):
        passes = []
        for _ in range(count):
            schedules = {}
            for symbol in panel.frames:
                n = int(rng.poisson(8.4*T/252))
                if n*5-1 > T:
                    raise ValueError('calibration panel too short or dense')
                a, b = placements([4]*n, T, 1, rng)
                schedules[symbol] = [(int(x), int(y) if y < T else None) for x, y in zip(a[0], b[0])]
            result = engine.simulate(panel, schedules, 5, 'cash', alpha)
            matched = null(panel, result, 400, int(rng.integers(2**32)), 5)
            passes.append(matched['percentile'] is not None and matched['percentile'] > .95)
        rates.append(float(np.mean(passes)))
    spy = panel.spy.loc[panel.dates]
    from .data import Panel
    spy_panel = Panel({'SPY': panel.spy}, panel.spy, panel.rf, panel.dates)
    buy_hold = engine.simulate(spy_panel, {'SPY': [(0, None)]}, cost_bps=0)
    bh_cagr = metrics(buy_hold.equity, panel.rf.loc[panel.dates])['cagr']
    benchmark_cagr = metrics(engine.benchmark(panel), panel.rf.loc[panel.dates])['cagr']
    difference = abs(float(bh_cagr)-benchmark_cagr)
    passed = .02 <= rates[0] <= .08 and rates[1] >= .8 and difference <= .001
    return {'passed': passed, 'no_edge_pass_rate': rates[0], 'planted_pass_rate': rates[1], 'buy_hold_cagr_difference': difference, 'seed': seed}
