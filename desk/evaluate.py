"""Performance statistics, the common-shift null, its simulated power, and the controls."""
import numpy as np
import pandas as pd

from . import engine


def metrics(equity, rf, trades=(), held=None, per_year=252):
    """Bar-level statistics; `per_year` (bars a year) annualizes CAGR and Sharpe only: 252 daily, 252 x 390 minute."""
    values = np.asarray(equity, float)
    if not len(values) or np.any(values <= 0) or not np.all(np.isfinite(values)):
        raise ValueError('equity must be finite and positive')
    daily = values / np.r_[1., values[:-1]] - 1
    excess = daily - np.asarray(rf)
    std = excess.std(ddof=0)
    closed = np.array([t['net_return'] for t in trades if t['exit_date'] is not None])
    wins, losses = closed[closed > 0], closed[closed < 0]
    return {'total': float(values[-1] - 1), 'cagr': float(values[-1] ** (per_year / len(values)) - 1),
            'sharpe': float(excess.mean() / std * np.sqrt(per_year)) if std > 1e-15 else 0.,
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


MIN_SHIFT = 63  # sessions: a schedule moved by less keeps much of a signal's timing, so the null leaves those shifts out
MIN_TRADES = 30
POWER = .8
POWER_SIMS, POWER_DRAWS = 300, 1000
EDGES_BPS = (5, 10, 15, 20, 30, 40, 60, 90, 130, 200, 300, 500, 1000)
CHUNK = 128  # shifts evaluated at once; bounds memory at about CHUNK x trades x 8 bytes per temporary


class Book:
    """A trade list as arrays over one panel, for the common-shift null.

    Trade i is in fund `fund[i]` from the open of session `a[i]` to the open of session `end[i]` (end == T: still open,
    marked at the last close, which sits at index T of the log-price rows). A trade's excess is its log return net of
    costs minus the reference over the same sessions, which the goal declares from what it claims (`against`):

    cash: the T-bill return. Tests timing inside each fund, market timing included. For claims about when to hold.
    peers: the other funds' mean log move. The swing the funds share cancels, so only picking one fund over the others
        is tested; it is blind to timing they share (a market-wide dip buy cancels to zero). For claims about which fund.

    `cost` is the engine's own net-minus-gross, so a shifted trade pays exactly what the traded one paid.

    Positions are bars; `m` bars make a session (1 daily, 390 on the minute grid). Callers shift and window in whole
    sessions (multiples of m), so a shifted minute trade keeps its time of day and wraps at a session boundary.
    `prices` is `Book.prices(panel)`, for callers that build many books on one panel (the controls)."""

    @staticmethod
    def prices(panel):
        index = {d: i for i, d in enumerate(panel.dates)}
        names = list(panel.frames)
        L = np.array([np.log(np.r_[df.loc[panel.dates].open.to_numpy(), df.loc[panel.dates].close.iloc[-1]]) for df in panel.frames.values()])
        return index, names, L, L.sum(axis=0), np.r_[0., np.cumsum(np.log1p(panel.rf.loc[panel.dates].to_numpy()))]

    def __init__(self, panel, trades, against='cash', prices=None):
        index, names, self.L, self.S, self.R = prices or self.prices(panel)
        self.T, self.n = len(panel.dates), len(names)
        self.m = getattr(panel, 'bars_per_session', 1)
        if self.T % self.m:
            raise ValueError(f'{self.T} bars do not make whole sessions of {self.m}')
        self.fund = np.array([names.index(t['symbol']) for t in trades], dtype=int)
        self.a = np.array([index[t['entry_date']] for t in trades], dtype=int)
        self.end = np.array([self.T if t['exit_date'] is None else index[t['exit_date']] for t in trades], dtype=int)
        self.net = np.array([np.log1p(t['net_return']) for t in trades], dtype=float)  # as booked, a planted edge included
        self.cost = self.net - np.array([np.log1p(t['gross_return']) for t in trades], dtype=float)
        if against not in ('cash', 'peers'):
            raise ValueError(f'unknown reference {against!r}')
        if against == 'peers' and self.n < 2:
            raise ValueError('a book measured against peers needs at least two funds')
        self.statistic = against

    def _reference(self, f, x, y, lo=0):
        if self.statistic == 'peers':
            own = self.L[f, lo+y] - self.L[f, lo+x]
            return (self.S[lo+y] - self.S[lo+x] - own) / (self.n - 1)
        return self.R[lo+y] - self.R[lo+x]

    def observed(self):
        """Each trade's excess as traded (from the booked returns)."""
        return self.net - self._reference(self.fund, self.a, self.end)

    def shifted(self, lo, hi, shifts):
        """Mean trade excess of the trades lying inside sessions [lo, hi), the whole schedule moved by each shift
        (a trade pushed past the window's end wraps to its start). Shift 0 reproduces the traded book from prices.
        Returns (means, trades in the window); the means are NaN when the window holds no trade."""
        inside = (self.a >= lo) & (self.end <= hi)
        shifts = np.asarray(shifts, dtype=int)
        if not inside.any():
            return np.full(len(shifts), np.nan), 0
        W = hi - lo
        f, a, n, cost = self.fund[inside], self.a[inside] - lo, self.end[inside] - self.a[inside], self.cost[inside]
        move = lambda x, y: self.L[f, lo+y] - self.L[f, lo+x]
        out = np.empty(len(shifts))
        for i in range(0, len(shifts), CHUNK):
            s = (a[None, :] + shifts[i:i+CHUNK, None]) % W
            e = s + n
            e1 = np.minimum(e, W)
            wrap = e > W
            e2 = np.where(wrap, e - W, 0)
            r = move(s, e1) - self._reference(f, s, e1, lo) + cost
            r += np.where(wrap, move(0, e2) - self._reference(f, 0, e2, lo), 0.)
            out[i:i+CHUNK] = r.mean(axis=1)
        return out, int(inside.sum())


def null(panel, result, count=None, seed=0, cost_bps=5, against='cash', prices=None):
    """The common-shift null. Move the whole schedule by one offset, every fund together, so trades that bunched on the
    same days stay bunched and only their alignment with the signal is lost; the percentile is the share of shifts the
    traded book's mean trade excess beats. Every shift of at least MIN_SHIFT sessions either way is used; `count`, when
    smaller, samples that many with `seed` (the controls do). `cost_bps` is unused: costs come from the booked trades.
    `against` is the goal's declared reference (see `Book`).

    Replaces the matched null of 2026-12-27..30, which placed each fund's trades independently: synchronized signal-free
    schedules passed its 99.5% bar 11-17% of the time instead of 0.5%."""
    if not result.trades:
        return {'percentile': None, 'reason': 'zero trades', 'count': 0}
    book = Book(panel, result.trades, against, prices)
    sessions = book.T // book.m
    shifts = np.arange(MIN_SHIFT, sessions - MIN_SHIFT + 1)
    if len(shifts) < 20:
        return {'percentile': None, 'reason': f'window too short to shift ({sessions} sessions)', 'count': 0}
    if count and count < len(shifts):
        shifts = np.sort(np.random.default_rng(seed).choice(shifts, count, replace=False))
    values, _ = book.shifted(0, book.T, shifts * book.m)
    observed = float(book.observed().mean())
    return {'percentile': float(np.mean(values < observed)), 'reason': None, 'count': int(len(shifts)), 'method': 'common_shift',
            'min_shift': MIN_SHIFT, 'statistic': book.statistic, 'observed_bps': observed * 1e4, 'null_median_bps': float(np.median(values)) * 1e4}


def trade_excess(panel, trades, against='cash'):
    """Closed trades' excess, as `Book` defines it: log return net of costs minus the declared reference over the same sessions."""
    closed = [t for t in trades if t['exit_date'] is not None]
    return Book(panel, closed, against).observed() if closed else np.zeros(0)


def power(panel, trades, edge_bps, trial_budget, holdout_sessions, seed, sims=POWER_SIMS, draws=POWER_DRAWS, against='cash'):
    """The gate's own power on this schedule, by simulation through the gate itself. Each draw moves the schedule to a
    random offset, plants `edge` bps a trade, and asks whether it beats shifts of itself; with no planted edge the same
    draws give the gate's false-pass rate on this schedule. Bunched trades are bunched in every draw, so their real
    information, not their count, sets the answer.

    in_sample: the whole window at 1 - 0.05/trial_budget. holdout: windows as long as the holdout, drawn inside the
    in-sample window (holdout prices are never read), at 95%. Each window reports its trades (holdout: the in-sample rate
    times its length), power at the claimed edge, the smallest edge on EDGES_BPS found 80% of the time (None: not even
    the largest), and the false-pass rate; it is ok with power >= 80% and at least MIN_TRADES trades.

    Windows, offsets and `holdout_sessions` count sessions at either frequency; positions inside are bars (x m)."""
    book, rng = Book(panel, trades, against), np.random.default_rng(seed)
    T, m, edges = book.T // book.m, book.m, np.array([0., *EDGES_BPS, edge_bps])
    windows = {}
    for name, length, bar in (('in_sample', T, 1 - .05/trial_budget), ('holdout', min(holdout_sessions, T), .95)):
        expected = float(len(trades)) if name == 'in_sample' else float(len(trades) * holdout_sessions / T) if T else 0.
        hits = np.zeros(len(edges))
        pool = np.arange(MIN_SHIFT, length - MIN_SHIFT + 1)
        if len(trades) and len(pool) >= 20:
            for _ in range(sims):
                lo = 0 if length == T else int(rng.integers(0, T - length + 1))
                k0 = int(rng.integers(0, length))
                base, inside = book.shifted(lo*m, (lo + length)*m, [k0*m])
                if not inside:
                    continue
                values, _ = book.shifted(lo*m, (lo + length)*m, (k0 + rng.choice(pool, draws)) % length * m)
                share = np.searchsorted(np.sort(values), base[0] + np.log1p(edges / 1e4), side='left') / draws
                hits += share > bar
        rates = hits / sims
        smallest = next((float(e) for e, p in zip(EDGES_BPS, rates[1:-1]) if p >= POWER), None)
        # The gate polices itself: on this schedule it may pass by luck no more often than its bar allows, plus noise.
        allowed = (1 - bar) + 3*np.sqrt(bar*(1 - bar)/sims)
        windows[name] = {'alpha': 1 - bar, 'trades': expected, 'power': float(rates[-1]), 'smallest_edge_bps': smallest,
                         'false_pass': float(rates[0]), 'false_pass_allowed': float(allowed),
                         'ok': bool(rates[-1] >= POWER and expected >= MIN_TRADES and rates[0] <= allowed)}
    reasons = []
    for name, w in windows.items():
        if w['trades'] < MIN_TRADES:
            reasons.append(f"{name}: {w['trades']:.1f} trades expected, minimum {MIN_TRADES}")
        elif w['false_pass'] > w['false_pass_allowed']:
            reasons.append(f"{name}: the gate passes this schedule by luck {w['false_pass']:.1%} of the time, allows {w['false_pass_allowed']:.1%}")
        elif w['power'] < POWER:
            found = 'none up to 1000 bps' if w['smallest_edge_bps'] is None else f"{w['smallest_edge_bps']:.0f} bps"
            reasons.append(f"{name}: finds a {edge_bps:g} bps edge {w['power']:.0%} of the time, needs {POWER:.0%}; smallest edge it finds: {found}")
    passed = all(w['ok'] for w in windows.values())
    return {'passed': passed, 'reason': None if passed else '; '.join(reasons), 'windows': windows,
            'method': 'simulated_common_shift', 'sims': sims, 'draws': draws, 'min_shift': MIN_SHIFT, 'statistic': against}


def rejected_power(edge_bps, trial_budget, reason):
    """A power result that was never computed (nonpositive edge, nothing to trade)."""
    window = lambda bar: {'alpha': 1 - bar, 'trades': None, 'power': None, 'smallest_edge_bps': None, 'false_pass': None,
                          'false_pass_allowed': None, 'ok': False}
    return {'passed': False, 'reason': reason, 'windows': {'in_sample': window(1 - .05/trial_budget), 'holdout': window(.95)},
            'method': 'simulated_common_shift', 'sims': 0, 'draws': 0, 'min_shift': MIN_SHIFT}


REGIME = {'lookback': 63, 'atr': 14, 'threshold': 8.}  # fixed before any goal used it (TJ's trending-vs-sideways question)


def regime(panel, trades, seed, shuffles=2000, against='cash'):
    """Informational, never decides: does a trade's result depend on how strongly its symbol was trending?

    Score at the signal close (the session before the fill) = ret(63) / (atr(14) / close): the 3-month move in daily
    ranges. A random walk's 3-month move is about sqrt(63) ~ 8 daily ranges, so >= 8 is "trending", below is "sideways".
    Reports both groups' mean trade excess, the rank correlation of score with excess, and a two-sided permutation
    p-value (scores shuffled across trades, seeded). Trades on the same days are not independent; the p-value is
    descriptive, like win rate."""
    from .strategy import Indicator, indicator
    closed = [t for t in trades if t['exit_date'] is not None]
    excess = trade_excess(panel, closed, against)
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
    rf, per_year = panel.rf.loc[panel.dates], panel.per_year
    stats = metrics(result.equity, rf, result.trades, result.held, per_year)
    baseline = metrics(engine.benchmark(panel), rf, per_year=per_year)
    excess = trade_excess(panel, cash.trades, goal.measured_against)
    sd = float(excess.std(ddof=0)) if len(excess) else None
    if stage != 'paper_forward':
        matched = null(panel, cash, None, seed, goal.cost_bps, goal.measured_against)
        threshold = 1 - (.05/goal.trial_budget if stage == 'in_sample' else .05)
        gates = [row('random_timing', matched['percentile'], threshold,
                     matched['percentile'] is not None and matched['percentile'] > threshold)]
    else:
        matched = None
        ref = reference or {}
        limit = ((ref.get('excess_mean') or 0) - 1.645 * (ref.get('excess_sd') or 0) / np.sqrt(max(1, len(excess))))
        kill = stats['max_drawdown'] > max(.05, 1.5*baseline['max_drawdown'])
        gates = [row('sessions', panel.sessions, 60, panel.sessions >= 60),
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
    matched_hold = metrics(engine.benchmark(panel)*exposure + np.cumprod(1+rf.to_numpy())*(1-exposure), rf, per_year=per_year)
    bars += [row('win_rate', stats['win_rate'], None, True, False), row('payoff', stats['payoff'], None, True, False),
             row('exposure_matched_hold', matched_hold['total'], None, True, False)]
    indices = np.unique(np.linspace(0, len(panel.dates)-1, min(200, len(panel.dates)), dtype=int))
    spy = engine.benchmark(panel)
    return {'metrics': stats, 'benchmark': baseline, 'cash_metrics': metrics(cash.equity, rf, cash.trades, cash.held, per_year), 'exposure_matched_hold': matched_hold,
            'null': matched, 'gates': gates, 'bars': bars, 'regime': regime(panel, cash.trades, seed, against=goal.measured_against),
            'excess_mean': float(excess.mean()) if len(excess) else None, 'excess_sd': sd,
            'trades': result.trades, 'sessions': panel.sessions,
            'equity': [{'date': panel.dates[i], 'strategy': float(result.equity.iloc[i]), 'spy': float(spy.iloc[i])} for i in indices]}


CONTROLS = {  # per bar frequency: signal-free trades a fund makes per session, bars each trade holds, planted edge a trade
    'daily': {'per_session': 8.4/252, 'hold': 4, 'planted': .008},
    'minute': {'per_session': 1., 'hold': 60, 'planted': .001},
}


def calibrate(panel, seed=1827):
    """Signal-free schedules through the null used in verdicts (400 sampled shifts each), at the 95% bar.

    Independent: every fund on its own random calendar. Synchronized: every fund on one shared random calendar, each
    trade kept by each fund with probability 0.7, the bunching that fooled the old matched null. Planted: independent
    calendars plus 80 bps a trade, which the gate must find. Signal-free ones must pass 2-8% of the time. Every control
    runs under both references a goal can declare (cash, and peers when the panel has two funds or more); the top-level
    rates are the worst of them.

    Minute panels (bars_per_session > 1) run the same three controls on minute positions with session-aligned shifts:
    about one trade a session per fund, held an hour, planted edge 10 bps a trade (CONTROLS); each calendar's fills are
    moved to the fund's next printed slot, as the engine fills, and the result says freq 'minute'."""
    rng = np.random.default_rng(seed)
    T, rates = len(panel.dates), []
    m = getattr(panel, 'bars_per_session', 1)
    freq = 'daily' if m == 1 else 'minute'
    control = CONTROLS[freq]
    nexts = {symbol: engine.tradable_from(panel, symbol) for symbol in panel.frames} if m > 1 else {}

    def calendar():
        if m == 1:
            n = int(rng.poisson(8.4*T/252))
        else:
            n = int(rng.poisson(control['per_session'] * T / m))
        if n*(control['hold']+1)-1 > T:
            raise ValueError('calibration panel too short or dense')
        a, b = placements([control['hold']]*n, T, 1, rng)
        return [(int(x), int(y) if y < T else None) for x, y in zip(a[0], b[0])]

    def tradable(symbol, trades):
        """Each fill moved to the fund's next printed slot; a trade that collapses or meets the previous one is dropped."""
        if nexts.get(symbol) is None:
            return trades
        out, last = [], -1
        for a, b in trades:
            a = int(nexts[symbol][a])
            b = None if b is None or nexts[symbol][b] >= T else int(nexts[symbol][b])
            if a >= T or a <= last or (b is not None and b <= a):
                continue
            out.append((a, b))
            last = T if b is None else b
        return out

    independent = lambda: {symbol: tradable(symbol, calendar()) for symbol in panel.frames}

    def synchronized():
        shared = calendar()
        return {symbol: tradable(symbol, [t for t in shared if rng.random() < .7]) for symbol in panel.frames}

    prices = Book.prices(panel)
    references = ('cash', 'peers') if len(panel.frames) > 1 else ('cash',)
    by_reference = {}
    for against in references:
        rates = []
        for make, alpha, count in ((independent, 0., 400), (synchronized, 0., 400), (independent, control['planted'], 200)):
            passes = []
            for _ in range(count):
                result = engine.simulate(panel, make(), 5, 'cash', alpha)
                matched = null(panel, result, 400, int(rng.integers(2**32)), 5, against, prices)
                passes.append(matched['percentile'] is not None and matched['percentile'] > .95)
            rates.append(float(np.mean(passes)))
        by_reference[against] = {'no_edge_pass_rate': rates[0], 'synchronized_no_edge_pass_rate': rates[1], 'planted_pass_rate': rates[2],
                                 'passed': .02 <= rates[0] <= .08 and .02 <= rates[1] <= .08 and rates[2] >= .8}
    off = lambda key: max((r[key] for r in by_reference.values()), key=lambda x: abs(x - .05))  # worst = farthest from 5%
    rates = [off('no_edge_pass_rate'), off('synchronized_no_edge_pass_rate'), min(r['planted_pass_rate'] for r in by_reference.values())]
    spy = panel.spy.loc[panel.dates]
    from .data import Panel
    spy_panel = Panel({'SPY': panel.spy}, panel.spy, panel.rf, panel.dates, panel.per_year, m)
    buy_hold = engine.simulate(spy_panel, {'SPY': [(0, None)]}, cost_bps=0)
    bh_cagr = metrics(buy_hold.equity, panel.rf.loc[panel.dates], per_year=panel.per_year)['cagr']
    benchmark_cagr = metrics(engine.benchmark(panel), panel.rf.loc[panel.dates], per_year=panel.per_year)['cagr']
    difference = abs(float(bh_cagr)-benchmark_cagr)
    passed = all(r['passed'] for r in by_reference.values()) and difference <= .001
    out = {'passed': passed, 'no_edge_pass_rate': rates[0], 'synchronized_no_edge_pass_rate': rates[1], 'planted_pass_rate': rates[2],
           'by_reference': by_reference, 'buy_hold_cagr_difference': difference, 'seed': seed}
    if m > 1:
        out.update(freq=freq, controls=control, sessions=T // m)
    return out
