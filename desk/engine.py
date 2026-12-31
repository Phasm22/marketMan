"""Close decisions, next-open fills, and independent equal-weight sleeves."""
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .strategy import Indicator, indicator, signals, trailing_return


@dataclass
class Result:
    equity: pd.Series
    trades: list
    held: np.ndarray
    sleeve_equity: np.ndarray


def rotation_picks(panel, strategy):
    """Symbols held after each rebalance close, by window index (decisions use data through that close only).

    Rebalances fall on the first session and every `rebalance_days` sessions after. Eligible symbols have a finite
    trailing `ret(lookback)` above `floor`; they rank by return descending, ties by symbol ascending, and the top
    `top` are held. A symbol without `lookback` sessions of history is simply absent from that ranking."""
    rule = strategy.rotation
    locations = {s: df.index.get_indexer(panel.dates) for s, df in panel.frames.items()}
    returns = {s: trailing_return(df, rule.lookback) for s, df in panel.frames.items()}
    picks = {}
    for t in range(0, len(panel.dates), rule.rebalance_days):
        ranked = sorted((-returns[s][locations[s][t]], s) for s in panel.frames
                        if np.isfinite(returns[s][locations[s][t]]) and returns[s][locations[s][t]] > rule.floor)
        picks[t] = [s for _, s in ranked[:rule.top]]
    return picks


def tradable_from(panel, symbol):
    """Per window position, the first position at or after it the symbol can fill on (T when none). Daily bars are all
    tradable; a minute slot without an IEX print is not (minute.grid), so a fill waits for the next printed slot."""
    df = panel.frames[symbol]
    T = len(panel.dates)
    if 'tradable' not in df:
        return None
    ok = df['tradable'].to_numpy()[df.index.get_indexer(panel.dates)] > 0
    out = np.full(T + 1, T)
    for t in range(T - 1, -1, -1):
        out[t] = t if ok[t] else out[t + 1]
    return out


def rotation_schedule(panel, strategy):
    """Fill each decision at the next open; a symbol still picked at the next rebalance keeps its trade."""
    T, picks = len(panel.dates), rotation_picks(panel, strategy)
    schedules = {s: [] for s in panel.frames}
    nexts = {s: tradable_from(panel, s) for s in panel.frames}
    opened = {}
    for t, chosen in picks.items():
        fill = t + 1
        if fill >= T:
            break
        for symbol in panel.frames:
            at = fill if nexts[symbol] is None else int(nexts[symbol][fill])
            if at >= T:
                continue
            if symbol in opened and symbol not in chosen:
                entered = opened.pop(symbol)
                if at > entered:  # else dropped before any slot printed: the entry never filled
                    schedules[symbol].append((entered, at))
            elif symbol not in opened and symbol in chosen:
                if schedules[symbol] and schedules[symbol][-1][1] >= at:
                    opened[symbol] = schedules[symbol].pop()[0]  # its exit had not filled yet: the trade simply continues
                else:
                    opened[symbol] = at
    for symbol, a in opened.items():
        schedules[symbol].append((a, None))
    return schedules


def schedule(panel, strategy):
    """Indices refer to the window; history is available only to indicators."""
    if strategy.rotation is not None:
        return rotation_schedule(panel, strategy)
    schedules = {}
    for symbol, df in panel.frames.items():
        entry, exit_signal = signals(df, strategy)
        locations = df.index.get_indexer(panel.dates)
        atr = indicator(df, Indicator(fn='atr', args=[14])).to_numpy()
        opens, closes = df.open.to_numpy(), df.close.to_numpy()
        # Minute slots without a print are never filled on: a decided entry or exit waits for the next printed slot.
        tradable = df['tradable'].to_numpy() > 0 if 'tradable' in df else None
        trades, active, pending, peak, wanted = [], None, False, 0., False
        for t, i in enumerate(locations):
            ok = tradable is None or tradable[i]
            if active is not None and pending:
                if not ok:
                    continue
                trades.append((active, t))
                active, pending = None, False
                continue  # The exit's close may signal tomorrow's entry.
            if active is None:
                wanted = wanted or (i != 0 and bool(entry[i - 1]))
                if not wanted or not ok:
                    continue
                wanted = False
                active = t
                peak = opens[i]
            close = closes[i]
            price = opens[locations[active]]
            peak = max(peak, close)
            exits = strategy.exits
            pending = bool(exit_signal[i]
                           or (exits.target is not None and close >= price * (1 + exits.target))
                           or (exits.stop is not None and close <= price * (1 - exits.stop))
                           or (exits.atr_trail is not None and close <= peak - exits.atr_trail * atr[i])
                           or (exits.max_days is not None and t - active + 1 >= exits.max_days))
        if active is not None:
            trades.append((active, None))
        schedules[symbol] = trades
    return schedules


def simulate(panel, schedules, cost_bps=5, idle='cash', alpha=0.):
    if idle not in ('cash', 'benchmark') or not 0 <= cost_bps < 10000 or alpha <= -1:
        raise ValueError('invalid idle mode, cost or alpha')
    dates, T = panel.dates, len(panel.dates)
    c = 1 - cost_bps / 10000
    sides = 2 if idle == 'benchmark' else 1
    spy = panel.spy.loc[dates]
    spy_prev = spy.close.shift().to_numpy(copy=True)
    spy_prev[0] = spy.open.iloc[0]  # Initial parking is free, at the first open.
    parking = (spy.close.to_numpy() / spy_prev if idle == 'benchmark' else 1 + panel.rf.loc[dates].to_numpy())
    equities, held_rows, trades = [], [], []
    for symbol, df in panel.frames.items():
        df = df.loc[dates]
        opens, closes, raw_opens = df.open.to_numpy(), df.close.to_numpy(), df.raw_open.to_numpy()
        previous_closes = np.r_[opens[0], closes[:-1]]
        factors = parking.copy()
        held = np.zeros(T, dtype=bool)
        previous_exit = -1
        for a, b in schedules.get(symbol, []):
            end = T if b is None else b
            if a <= previous_exit or a < 0 or end <= a or end > T or (b is not None and b >= T):
                raise ValueError('invalid or overlapping trade schedule')
            previous_exit = T if b is None else b
            held[a:end] = True
            growth = (1 + alpha) ** (1 / (end - a))
            factors[a:end] = (closes[a:end] / previous_closes[a:end]) * growth
            factors[a] = closes[a] / opens[a] * c ** sides * growth
            if idle == 'benchmark':
                factors[a] *= spy.open.iloc[a] / spy_prev[a]
            if b is not None:
                factors[b] = opens[b] / closes[b-1] * c ** sides
                factors[b] *= (spy.close.iloc[b] / spy.open.iloc[b] if idle == 'benchmark' else parking[b])
            fill = closes[-1] if b is None else opens[b]
            gross = fill / opens[a] * (1 + alpha) - 1
            trades.append({'symbol': symbol, 'entry_date': dates[a], 'exit_date': None if b is None else dates[b],
                           'entry_raw': float(raw_opens[a]), 'entry_adjusted': float(opens[a]),
                           'exit_raw': None if b is None else float(raw_opens[b]),
                           'exit_adjusted': None if b is None else float(fill), 'days': end-a,
                           'gross_return': float(gross), 'net_return': float((1 + gross) * c ** (sides * (1 if b is None else 2)) - 1)})
        equities.append(np.cumprod(factors))
        held_rows.append(held)
    equities = np.array(equities)
    return Result(pd.Series(equities.mean(axis=0), index=dates), sorted(trades, key=lambda t: (t['entry_date'], t['symbol'])), np.array(held_rows), equities)


def run(panel, strategy, cost_bps=5, idle='cash', alpha=0.):
    return simulate(panel, schedule(panel, strategy), cost_bps, idle, alpha)


def benchmark(panel):
    close = panel.spy.loc[panel.dates].close
    return close / panel.spy.loc[panel.dates].open.iloc[0]
