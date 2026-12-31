"""Minute bars (docs/desk/SPEC-minute.md): the content-addressed store, the fixed 390-slot grid, the gates at minute
frequency with session-aligned shifts, the minute controls, and the paced resumable backfill. All data is synthetic."""
from functools import lru_cache, partial
import gzip
import json

import numpy as np
import pandas as pd
import pytest
import requests
import yaml

from desk import cli, data, engine, evaluate, forward, goals, minute, report, strategy
from desk.common import canonical, digest, state
from conftest import synthetic

M = minute.SESSION
FUNDS = ('AAA', 'BBB', 'CCC')


@lru_cache(maxsize=None)
def _rows(sessions, symbols, seed, vol, thin, half_days):
    """Per symbol, per day: [ts, o, h, l, c, v] rows of a factor model on minute closes, with unprinted minutes."""
    rng = np.random.default_rng(seed)
    days = tuple(pd.bdate_range('2021-01-04', periods=sessions).strftime('%Y-%m-%d'))
    market = rng.normal(0, vol*.6, (sessions, M))
    out = {}
    for symbol in symbols:
        r = market + rng.normal(0, vol*.8, (sessions, M))
        gaps = np.zeros((sessions, M))
        gaps[:, 0] = rng.normal(0, vol*5, sessions)
        close = np.log(100) + np.cumsum((r + gaps).ravel())
        opens = np.exp(close - r.ravel()).reshape(sessions, M)
        close = np.exp(close).reshape(sessions, M)
        printed = rng.random((sessions, M)) >= thin
        printed[:, [0, M-1]] = True  # every session opens and closes printed unless a test says otherwise
        for k in half_days:
            printed[k, 210:] = False  # 13:00 close
        per_day = {}
        for k, day in enumerate(days):
            rows = []
            for m in np.flatnonzero(printed[k]):
                o, c = float(opens[k, m]), float(close[k, m])
                stamp = f'{day}T{(minute.OPEN_MINUTE+m)//60:02d}:{(minute.OPEN_MINUTE+m) % 60:02d}'
                rows.append([stamp, round(o, 4), round(max(o, c)*1.0001, 4), round(min(o, c)*.9999, 4), round(c, 4), int(rng.integers(100, 5000))])
            per_day[day] = rows
        out[symbol] = per_day
    return days, out


def build(sessions=160, symbols=(*FUNDS, 'SPY'), seed=11, vol=.0005, thin=.08, half_days=(5,), splits=None, dividends=None,
          late=None, blank=None):
    """Save shards and a sealed manifest in this test's state; returns (identity, days). `splits` {symbol: [[ex, ratio]]}
    stores raw prints (prices times the later splits, volume divided), as IEX reports them before a split. `late`
    {symbol: slot} drops the first day's prints before that slot; `blank` {symbol: [day index]} drops whole days."""
    days, rows = _rows(sessions, tuple(symbols), seed, vol, thin, tuple(half_days))
    manifest = {'freq': 'minute', 'source': minute.SOURCE, 'calendar': list(days),
                'irx': {'bars': [[d, 3., 3., 3., 3., 0] for d in days], 'dividends': [], 'splits': []}, 'symbols': {}}
    for symbol in symbols:
        actions = (splits or {}).get(symbol, [])
        entry = {'days': {}, 'dividends': (dividends or {}).get(symbol, []), 'splits': actions}
        for k, day in enumerate(days):
            factor = float(np.prod([ratio for ex, ratio in actions if day < ex]))
            raw = [[r[0], *[round(v*factor, 4) for v in r[1:5]], int(round(r[5]/factor))] for r in rows[symbol][day]] if factor != 1 else rows[symbol][day]
            if k == 0 and symbol in (late or {}):
                raw = [r for r in raw if minute.slot(r[0]) >= late[symbol]]
            if raw and k not in (blank or {}).get(symbol, ()):
                entry['days'][day] = minute.save_shard(raw)
        manifest['symbols'][symbol] = entry
    return minute.save(manifest), list(days)


def fund_panel(identity, days, funds=FUNDS):
    return data.panel(data.load(identity), list(funds), days[0], days[-1])


def minute_spec(max_days=30, symbols=('AAA',)):
    return strategy.Strategy.model_validate({'name': 'minute fixture', 'universe': [{'symbol': s, 'reason': 'synthetic'} for s in symbols],
                                             'indicators': {}, 'entry': 'close > 0', 'exits': {'max_days': max_days}})


def minute_goal(tmp_path, days, spec, split=150, **changes):
    path = tmp_path/'minute-strategy.yaml'
    path.write_text(yaml.safe_dump(spec.model_dump()))
    return goals.Goal.model_validate({'id': 'G-minute', 'title': 'Minute', 'hypothesis': 'A testable minute claim', 'strategy': str(path),
                                      'claimed_edge_bps': 20, 'idle': 'cash', 'cost_bps': 5, 'trial_budget': 2, 'bar_freq': 'minute',
                                      'windows': {'in_sample': [days[0], days[split-1]], 'holdout': [days[split], days[-1]]}, **changes})


def minute_calibrated():
    goals.record({'type': 'calibration', 'engine_hash': goals.engine_hash(), 'passed': True, 'freq': 'minute'})


# ---- store ---------------------------------------------------------------------------------------------------------

def test_shards_and_manifests_are_content_addressed_and_verified():
    identity, days = build(sessions=8, symbols=('AAA', 'SPY'))
    manifest = data.load(identity)
    assert data.freq(manifest) == 'minute' and minute.load(identity) == manifest and digest(manifest) == identity
    assert minute.latest() == data.latest_for('minute') == identity
    assert build(sessions=8, symbols=('AAA', 'SPY'))[0] == identity  # same rows, same ids, nothing rewritten
    assert not list((state()/'snapshots').glob('*.json.gz'))  # minute manifests never shadow the daily `latest`
    shard = manifest['symbols']['AAA']['days'][days[2]]
    rows = minute.read_shard(shard)
    assert digest(rows) == shard and rows[0][0].startswith(days[2])
    # The identity is the rows' digest, not the file's bytes: re-encoding the same rows changes nothing.
    import pyarrow.parquet as pq
    path = minute._shard_path(shard)
    pq.write_table(pq.read_table(path), path, compression='snappy')
    assert minute.read_shard(shard) == rows and minute.verify(manifest)
    # Different rows under the same name are caught on decode, by verify and by the panel.
    table = pq.read_table(path).to_pydict()
    table['close'][0] += 1.
    import pyarrow as pa
    pq.write_table(pa.table(table), path)
    with pytest.raises(ValueError, match='shard hash mismatch'):
        minute.read_shard(shard)
    with pytest.raises(ValueError, match='shard hash mismatch'):
        minute.verify(manifest)
    with pytest.raises(ValueError, match='shard hash mismatch'):
        data.panel(manifest, ['AAA'], days[0], days[-1])
    path.unlink()
    with pytest.raises(ValueError, match='missing shard'):
        data.load(identity)
    # A manifest edited on disk no longer matches its name.
    mpath = minute._manifest_path(identity)
    edited = json.loads(gzip.decompress(mpath.read_bytes()))
    edited['source'] = 'elsewhere'
    mpath.write_bytes(gzip.compress(canonical(edited)))
    with pytest.raises(ValueError, match='snapshot hash mismatch'):
        data.load(identity)
    with pytest.raises(ValueError, match='one session'):
        minute.save_shard([[f'{days[0]}T09:30', 1., 1., 1., 1., 1], [f'{days[1]}T09:30', 1., 1., 1., 1., 1]])
    with pytest.raises(ValueError, match='regular session'):
        minute.save_shard([[f'{days[0]}T16:00', 1., 1., 1., 1., 1]])
    (state()/'latest_minute').unlink()
    with pytest.raises(data.DataMissing):
        minute.latest()


def test_the_grid_is_390_slots_and_flags_minutes_without_a_print():
    identity, days = build(sessions=12, symbols=('AAA', 'SPY'), thin=.1, half_days=(5,))
    manifest = data.load(identity)
    panel = data.panel(manifest, ['AAA'], days[2], days[-1])
    assert len(panel.dates) == 10*M and panel.sessions == 10 and panel.bars_per_session == M and panel.per_year == 252*M
    assert panel.dates[0] == f'{days[2]}T09:30' and panel.dates[M-1] == f'{days[2]}T15:59'
    df = panel.frames['AAA']
    assert df.index[0] == f'{days[0]}T09:30' and len(df) == 12*M  # history before the window stays for indicators
    printed = {r[0]: r for day in days for r in minute.read_shard(manifest['symbols']['AAA']['days'][day])}
    spy = {r[0] for day in days for r in minute.read_shard(manifest['symbols']['SPY']['days'][day])}
    assert set(df.index[df.tradable == 1]) == set(printed) & spy  # a fill needs a print in the fund and in SPY
    flagged = df[~df.index.isin(list(printed))]
    assert 0 < len(flagged) and (flagged.tradable == 0).all()
    assert (flagged.volume == 0).all() and (flagged.open == flagged.close).all() and (flagged.high == flagged.low).all()
    for stamp in list(printed)[:500:37]:
        assert df.loc[stamp, ['open', 'high', 'low', 'close']].tolist() == printed[stamp][1:5] and df.loc[stamp, 'tradable'] == (stamp in spy)
    # A flagged slot carries the last close forward, across a session boundary too.
    for stamp in flagged.index[:200:7]:
        position = df.index.get_loc(stamp)
        last = df.iloc[:position][df.index[:position].isin(list(printed))]
        if len(last):
            assert df.loc[stamp, 'close'] == last.close.iloc[-1]
    # Half-day: 13:00 onward is on the grid, unprinted, flat at the 12:59 close.
    half = df.loc[f'{days[5]}T13:00':f'{days[5]}T15:59']
    assert len(half) == 180 and (half.tradable == 0).all() and half.close.nunique() == 1
    assert np.allclose(panel.rf.loc[panel.dates], 3/100/252/M)
    with pytest.raises(data.DataMissing):
        data.panel(manifest, ['ZZZ'], days[0], days[-1])


def test_splits_adjust_raw_prints_when_the_panel_is_built():
    plain, days = build(sessions=10, symbols=('AAA', 'SPY'))
    split, _ = build(sessions=10, symbols=('AAA', 'SPY'), splits={'AAA': [[days[4], 2.]]})
    assert split != plain
    a, b = (data.panel(data.load(i), ['AAA'], days[0], days[-1]).frames['AAA'] for i in (plain, split))
    np.testing.assert_allclose(b[['open', 'high', 'low', 'close']], a[['open', 'high', 'low', 'close']], rtol=1e-6)
    assert (b.tradable == a.tradable).all()
    # Days after the split are the same shards in both manifests: a split announced later re-adjusts, never re-fetches.
    after = lambda i: {d: s for d, s in data.load(i)['symbols']['AAA']['days'].items() if d >= days[4]}
    assert after(plain) == after(split)


def test_dividends_adjust_as_of_on_the_minute_grid():
    days = list(_rows(10, ('AAA', 'SPY'), 11, .0005, .08, (5,))[0])
    identity, _ = build(sessions=10, symbols=('AAA', 'SPY'), dividends={'AAA': [[days[6], .5]]})
    df = data.panel(data.load(identity), ['AAA'], days[0], days[-1]).frames['AAA']
    before, on = df.loc[:f'{days[5]}T15:59'], df.loc[f'{days[6]}T09:30':]
    assert (before.close < before.raw_close).all() and (on.close == on.raw_close).all()
    factor = 1 - .5 / before.raw_close.iloc[-1]
    np.testing.assert_allclose(before.close / before.raw_close, factor)


def test_history_starts_after_every_symbol_has_printed():
    """Slots before a symbol's first print could only be filled from a later price; those sessions are dropped."""
    identity, days = build(sessions=6, symbols=('AAA', 'SPY'), late={'AAA': 5})
    panel = data.panel(data.load(identity), ['AAA'], days[0], days[-1])
    df = panel.frames['AAA']
    assert df.index[0] == f'{days[1]}T09:30' and panel.dates[0] == f'{days[1]}T09:30' and panel.sessions == 5
    assert panel.spy.index[0] == df.index[0] and len(panel.rf) == len(df)
    # A first print at 09:30 needs no cut.
    identity, days = build(sessions=6, symbols=('AAA', 'SPY'), seed=12)
    assert data.panel(data.load(identity), ['AAA'], days[0], days[-1]).sessions == 6


def test_a_trading_day_without_prints_stays_a_flagged_session():
    identity, days = build(sessions=8, symbols=('AAA', 'SPY'), blank={'AAA': [3]})
    manifest = data.load(identity)
    assert days[3] not in manifest['symbols']['AAA']['days'] and days[3] in manifest['calendar']
    assert data.sessions(manifest, ['AAA', 'SPY']) == set(days)
    panel = data.panel(manifest, ['AAA'], days[0], days[-1])
    assert panel.sessions == 8
    blank = panel.frames['AAA'].loc[f'{days[3]}T09:30':f'{days[3]}T15:59']
    assert len(blank) == M and (blank.tradable == 0).all() and blank.close.nunique() == 1
    assert blank.close.iloc[0] == panel.frames['AAA'].loc[f'{days[2]}T15:59', 'close']
    # A shard for a day the calendar does not have is refused at seal.
    bad = {**manifest, 'calendar': [d for d in manifest['calendar'] if d != days[4]]}
    with pytest.raises(ValueError, match='not a trading day'):
        minute.save(bad)
    with pytest.raises(ValueError, match='trading calendar'):
        minute.save({k: v for k, v in manifest.items() if k != 'calendar'})


def test_sessions_never_depend_on_whether_a_symbol_prints_later():
    identity, days = build(sessions=8, symbols=('AAA', 'SPY'), blank={'AAA': [3, 7]})
    manifest = data.load(identity)
    assert data.sessions(manifest, ['AAA', 'SPY']) == set(days) and data.last_date(manifest, ['AAA', 'SPY']) == days[-1]
    # The trailing printless day is a flagged session, not the end of the data.
    tail = data.panel(manifest, ['AAA'], days[0], days[-1]).frames['AAA'].loc[f'{days[7]}T09:30':]
    assert len(tail) == M and (tail.tradable == 0).all()
    # A manifest cut at day 4 (power checks) and the full manifest agree on every session up to day 4.
    cut = minute.cut(manifest, {'AAA', 'SPY'}, days[3])
    whole, short = (data.panel(m, ['AAA'], days[0], days[3]) for m in (manifest, cut))
    assert list(whole.dates) == list(short.dates) and whole.sessions == short.sessions == 4
    pd.testing.assert_frame_equal(whole.frames['AAA'].loc[:f'{days[3]}T15:59'], short.frames['AAA'])


def test_a_fill_needs_a_print_in_the_fund_and_in_spy():
    identity, days = build(sessions=6, symbols=('AAA', 'SPY'), thin=.3)
    manifest = data.load(identity)
    panel = data.panel(manifest, ['AAA'], days[0], days[-1])
    printed = lambda s: panel.frames.get(s, panel.spy).index.isin(
        [r[0] for d in days for r in minute.read_shard(manifest['symbols'][s]['days'][d])])
    aaa, spy = printed('AAA'), printed('SPY')
    assert (aaa & ~spy).any()  # AAA printed where SPY did not: not tradable
    assert np.array_equal(panel.frames['AAA'].tradable.to_numpy() == 1, aaa & spy)
    assert np.array_equal(panel.spy.tradable.to_numpy() == 1, spy)
    for idle in ('cash', 'benchmark'):
        for t in engine.run(panel, minute_spec(17), 5, idle).trades:
            assert t['entry_date'] in set(panel.spy.index[spy]) and (t['exit_date'] is None or t['exit_date'] in set(panel.spy.index[spy]))


# ---- engine --------------------------------------------------------------------------------------------------------

def test_the_engine_never_fills_on_a_flagged_slot():
    identity, days = build(sessions=20, thin=.3)
    panel = fund_panel(identity, days)
    for spec in (minute_spec(17, FUNDS), strategy.Strategy.model_validate({
            'name': 'minute rotation', 'universe': [{'symbol': s, 'reason': 'synthetic'} for s in FUNDS],
            'rotation': {'lookback': 30, 'top': 1, 'rebalance_days': 45, 'floor': 0.}})):
        result = engine.run(panel, spec, 5, 'cash')
        assert len(result.trades) > 50
        for t in result.trades:
            df = panel.frames[t['symbol']]
            assert df.loc[t['entry_date'], 'tradable'] == 1
            assert t['exit_date'] is None or df.loc[t['exit_date'], 'tradable'] == 1
        assert engine.run(panel, spec, 5, 'cash').trades == result.trades


# ---- gates ---------------------------------------------------------------------------------------------------------

def _hand(panel, trades, k, against):
    """Mean excess of `trades` moved by k bars with wrap at the window's end, trade by trade."""
    T, names = len(panel.dates), list(panel.frames)
    logs = {s: np.log(np.r_[f.loc[panel.dates].open.to_numpy(), f.loc[panel.dates].close.iloc[-1]]) for s, f in panel.frames.items()}
    cash = np.r_[0., np.cumsum(np.log1p(panel.rf.loc[panel.dates].to_numpy()))]
    index = {d: i for i, d in enumerate(panel.dates)}
    out = []
    for t in trades:
        a, end = index[t['entry_date']], T if t['exit_date'] is None else index[t['exit_date']]
        s, e = (a + k) % T, (a + k) % T + end - a
        pieces = [(s, min(e, T))] + ([(0, e - T)] if e > T else [])
        others = [n for n in names if n != t['symbol']]
        ref = lambda x, y: np.mean([logs[o][y] - logs[o][x] for o in others]) if against == 'peers' else cash[y] - cash[x]
        cost = np.log1p(t['net_return']) - np.log1p(t['gross_return'])
        out.append(sum(logs[t['symbol']][y] - logs[t['symbol']][x] - ref(x, y) for x, y in pieces) + cost)
    return float(np.mean(out))


@pytest.mark.parametrize('against', ['cash', 'peers'])
def test_shift_zero_is_the_booked_book_and_shifts_move_whole_sessions(against):
    identity, days = build(sessions=150)
    panel = fund_panel(identity, days)
    result = engine.run(panel, minute_spec(45, FUNDS), 5, 'cash')
    book = evaluate.Book(panel, result.trades, against)
    T = len(panel.dates)
    assert book.m == M and book.T == T
    shifted, inside = book.shifted(0, T, [0, 70*M, 149*M])
    assert inside == len(result.trades)
    np.testing.assert_allclose(shifted[0], book.observed().mean(), rtol=0, atol=1e-12)  # prices reproduce the engine's book
    for value, k in zip(shifted[1:], (70*M, 149*M)):
        assert value == pytest.approx(_hand(panel, result.trades, k, against), abs=1e-12)
    # A shifted trade keeps its time of day.
    index = {d: i for i, d in enumerate(panel.dates)}
    a = np.array([index[t['entry_date']] for t in result.trades])
    assert np.array_equal((a + 70*M) % T % M, a % M)
    with pytest.raises(ValueError, match='whole sessions'):
        evaluate.Book(panel.__class__(panel.frames, panel.spy, panel.rf, panel.dates[:-1], panel.per_year, M), [], against)


def test_null_and_power_shift_by_whole_sessions_and_count_sessions(monkeypatch):
    identity, days = build(sessions=150)
    panel = fund_panel(identity, days)
    result = engine.run(panel, minute_spec(45, FUNDS), 5, 'cash')
    seen = []
    original = evaluate.Book.shifted

    def spy(self, lo, hi, shifts):
        seen.append((lo, hi, np.asarray(shifts)))
        return original(self, lo, hi, shifts)

    monkeypatch.setattr(evaluate.Book, 'shifted', spy)
    for against in ('cash', 'peers'):
        out = evaluate.null(panel, result, None, 0, 5, against)
        assert out['count'] == 150 - 2*evaluate.MIN_SHIFT + 1 and out['min_shift'] == 63 and out['statistic'] == against
        lo, hi, shifts = seen[-1]
        assert (lo, hi) == (0, len(panel.dates))
        assert np.all(shifts % M == 0) and shifts.min() == 63*M and shifts.max() == (150-63)*M
    seen.clear()
    check = evaluate.power(panel, result.trades, 20, 2, 146, seed=3, sims=6, draws=40)
    assert seen and all(lo % M == 0 and hi % M == 0 and np.all(s % M == 0) for lo, hi, s in seen)
    assert {hi - lo for lo, hi, _ in seen} == {150*M, 146*M}  # whole window, then holdout-length session windows
    windows = check['windows']
    assert windows['in_sample']['trades'] == len(result.trades)
    assert windows['holdout']['trades'] == pytest.approx(len(result.trades) * 146 / 150)  # trades x holdout / in-sample sessions
    assert windows['in_sample']['alpha'] == pytest.approx(.05/2) and windows['holdout']['alpha'] == pytest.approx(.05)
    assert check['min_shift'] == 63


def test_gate_constants_are_unchanged_and_minute_gate_rows_match_daily(tmp_path, goal, spec):
    assert (evaluate.MIN_SHIFT, evaluate.MIN_TRADES, evaluate.POWER) == (63, 30, .8)
    fields = goals.Goal.model_fields
    assert fields['cost_bps'].default == 5 and any(getattr(m, 'ge', None) == 5 for m in fields['cost_bps'].metadata)
    assert any(getattr(m, 'le', None) == 20 for m in fields['trial_budget'].metadata)
    identity, days = build(sessions=150)
    mgoal = minute_goal(tmp_path, days, minute_spec(), split=100)
    shape = lambda payload: ([(r['name'], r['required'], r['decides']) for r in payload['gates']],
                             [(r['name'], r['decides']) for r in payload['bars']])
    snapshot = synthetic(T=300)
    dates = snapshot['symbols']['SPY']['bars']
    daily_panel = data.panel(snapshot, ['AAA'], dates[0][0], dates[-1][0])
    minute_panel = data.panel(data.load(identity), ['AAA'], days[0], days[-1])
    for stage in ('in_sample', 'holdout', 'paper_forward'):
        ref = {'excess_mean': 0., 'excess_sd': 0.}
        d = evaluate.assess(daily_panel, spec, goal, stage, 1, ref)
        m = evaluate.assess(minute_panel, minute_spec(), mgoal, stage, 1, ref)
        assert shape(m) == shape(d), stage
        assert m['sessions'] == 150
    in_sample = evaluate.assess(minute_panel, minute_spec(), mgoal, 'in_sample', 1)
    assert in_sample['gates'][0]['required'] == 1 - .05/mgoal.trial_budget
    assert evaluate.assess(minute_panel, minute_spec(), mgoal, 'holdout', 1)['gates'][0]['required'] == .95


def test_metrics_annualize_by_bars_a_year():
    rng = np.random.default_rng(2)
    equity = np.cumprod(1 + rng.normal(.0001, .001, 2000))
    daily, minutely = evaluate.metrics(equity, 0.), evaluate.metrics(equity, 0., per_year=252*M)
    assert minutely['sharpe'] == pytest.approx(daily['sharpe'] * np.sqrt(M))
    assert minutely['cagr'] == pytest.approx(equity[-1] ** (252*M/2000) - 1)
    assert {k: v for k, v in minutely.items() if k not in ('sharpe', 'cagr')} == {k: v for k, v in daily.items() if k not in ('sharpe', 'cagr')}


# ---- controls ------------------------------------------------------------------------------------------------------

def test_minute_controls_pass_under_both_references():
    identity, days = build(sessions=300, thin=.03)
    panel = fund_panel(identity, days)
    result = evaluate.calibrate(panel)
    assert result['passed'], result
    assert result['freq'] == 'minute' and result['sessions'] == 300 and result['controls'] == evaluate.CONTROLS['minute']
    assert set(result['by_reference']) == {'cash', 'peers'}
    for r in result['by_reference'].values():
        assert .02 <= r['no_edge_pass_rate'] <= .08
        assert .02 <= r['synchronized_no_edge_pass_rate'] <= .08
        assert r['planted_pass_rate'] >= .80
    assert result['buy_hold_cagr_difference'] <= .001


# ---- goals, ledger, timer ------------------------------------------------------------------------------------------

def test_bar_freq_is_frozen_and_absent_from_daily_config(goal, tmp_path):
    assert 'bar_freq' not in goals.config(goal) and goal.bar_freq == 'daily'
    minute_one = goal.model_copy(update={'bar_freq': 'minute'})
    assert goals.config(minute_one)['bar_freq'] == 'minute'
    assert 'bar_freq' not in goals.power_key(goal, minute_spec(), 'x'*64)
    assert goals.power_key(minute_one, minute_spec(), 'x'*64)['bar_freq'] == 'minute'
    first = [{'type': 'run', 'goal_config': goals.config(goal)}]
    goals.validate_fixed(goal, first)
    with pytest.raises(ValueError, match='bar_freq is frozen'):
        goals.validate_fixed(minute_one, first)
    with pytest.raises(ValueError, match='bar_freq is frozen'):
        goals.validate_fixed(goal, [{'type': 'run', 'goal_config': goals.config(minute_one)}])


def test_minute_goals_need_minute_controls_and_minute_snapshots(tmp_path, goal):
    identity, days = build(sessions=200)
    mgoal = minute_goal(tmp_path, days, minute_spec(), grandfathered=True)
    goals.record({'type': 'calibration', 'engine_hash': goals.engine_hash(), 'passed': True})  # daily controls only
    with pytest.raises(ValueError, match='minute controls have not passed.*desk calibrate --minute'):
        goals.run_goal(mgoal, identity)
    goals.record({'type': 'calibration', 'engine_hash': goals.engine_hash(), 'passed': False, 'freq': 'minute'})
    with pytest.raises(ValueError, match='minute controls have not passed'):
        goals.run_goal(mgoal, identity)
    minute_calibrated()
    with pytest.raises(ValueError, match='cannot run on daily snapshot'):
        goals.run_goal(mgoal, data.save(synthetic(T=300)))
    with pytest.raises(ValueError, match='cannot run on minute snapshot'):
        goals.run_goal(goal, identity)
    # Minute calibrations never stand in for daily ones.
    assert goals.calibrated() and len(goals.calibrations('minute')) == 2 and len(goals.calibrations('daily')) == 1


def test_a_minute_run_is_deterministic_and_replays_exactly(tmp_path):
    identity, days = build(sessions=200)
    mgoal = minute_goal(tmp_path, days, minute_spec(), grandfathered=True)
    minute_calibrated()
    first = goals.run_goal(mgoal)  # the latest minute manifest by default
    assert first['snapshot_id'] == identity and first['stage'] == 'in_sample' and first['sessions'] == 150
    assert first['goal_config']['bar_freq'] == 'minute' and first['null']['count'] == 150 - 2*63 + 1
    assert goals.compute(mgoal, minute_spec(), identity, 'in_sample') == goals.compute(mgoal, minute_spec(), identity, 'in_sample')
    assert goals.replay(first['id']) == first['id']


def test_a_minute_power_check_records_sessions_and_reads_only_in_sample(tmp_path, monkeypatch):
    identity, days = build(sessions=200)
    mgoal = minute_goal(tmp_path, days, minute_spec())
    monkeypatch.setattr(evaluate, 'power', partial(evaluate.power, sims=6, draws=40))
    check = goals.power_check(mgoal)
    assert check['snapshot_id'] == identity and check['bar_freq'] == 'minute'
    assert check['in_sample_sessions'] == 150 and check['holdout_sessions'] == 50
    assert check['windows']['holdout']['trades'] == pytest.approx(check['trades_in_sample'] * 50 / 150)
    # Holdout prices cannot move the dry run: rewrite every holdout shard and the answer is the same.
    panel, trades, sessions = goals.dry_run(mgoal, minute_spec(), identity)
    assert panel.dates[-1] == f'{days[149]}T15:59' and sessions == 50
    manifest = data.load(identity)
    for symbol in ('AAA', 'SPY'):
        for day in days[150:]:
            rows = minute.read_shard(manifest['symbols'][symbol]['days'][day])
            manifest['symbols'][symbol]['days'][day] = minute.save_shard([[r[0], *(v*3 for v in r[1:5]), r[5]] for r in rows])
    other = minute.save(manifest)
    assert goals.dry_run(mgoal, minute_spec(), other)[1] == trades


def test_the_daily_timer_skips_minute_goals(tmp_path):
    directory = tmp_path/'goals'
    directory.mkdir()
    mgoal = minute_goal(tmp_path, ['2021-01-04']*150 + ['2021-06-01']*10, minute_spec())
    (directory/'minute.yaml').write_text(yaml.safe_dump(mgoal.model_dump(mode='json')))
    goals.record({'type': 'calibration', 'engine_hash': goals.engine_hash(), 'passed': True})
    minute_calibrated()
    summary = forward.daily(directory, snapshot_id=data.save(synthetic(T=300)))
    assert not summary['errors'] and not summary['transitions']
    assert summary['skipped'] == [{'goal': 'G-minute', 'label': 'minute bars',
                                   'message': 'minute-bar goal: runs in the research lane (desk goal run), not the daily timer'}]
    assert not goals.history('G-minute')
    # The scorecard's controls are the daily ones; a later minute calibration does not replace them.
    card = report.scorecard(directory)
    assert card['verdicts_valid'] and 'freq' not in card['last_calibration']
    assert card['goals'][0]['bar_freq'] == 'minute'


# ---- backfill ------------------------------------------------------------------------------------------------------

class FakeTiingo:
    """IEX minute and daily endpoints over the synthetic rows. `truncate` cuts the first response for a symbol inside
    its third day; `clip` cuts the final day of those request numbers at noon; `empty` days return nothing; `refuse`
    answers 429 on those request numbers. The key must arrive in a header for IEX, never in the URL."""

    def __init__(self, days, rows, truncate=(), empty=(), refuse=(), clip=()):
        self.days, self.rows, self.truncate, self.empty, self.refuse, self.clip = days, rows, set(truncate), set(empty), set(refuse), set(clip)
        self.calls = []

    def get(self, url, params, headers, timeout):
        self.calls.append((url, dict(params)))
        assert headers['User-Agent'].startswith('marketMan')
        response = requests.Response()
        response.url = url + '?' + '&'.join(f'{k}={v}' for k, v in params.items())
        if len(self.calls) in self.refuse:
            response.status_code = 429
            return response
        if '/iex/' in url:
            assert headers['Authorization'] == 'Token fake-token' and 'token' not in params
            symbol, body = url.split('/')[4], []
            for day in self.days:
                if params['startDate'] <= day <= params['endDate'] and day not in self.empty:
                    for r in self.rows[symbol][day]:
                        h, m = int(r[0][11:13]), int(r[0][14:16])
                        stamp = pd.Timestamp(f'{day} {h:02d}:{m:02d}', tz='America/New_York').tz_convert('UTC')
                        body.append({'date': stamp.strftime('%Y-%m-%dT%H:%M:%S.000Z'), 'open': r[1], 'high': r[2], 'low': r[3], 'close': r[4], 'volume': r[5]})
            if symbol in self.truncate:
                self.truncate.discard(symbol)
                third = [i for i, b in enumerate(body) if b['date'][:10] == sorted({b['date'][:10] for b in body})[min(2, len(body)-1)]]
                body = body[:third[len(third)//2]] if third else body
            if len(self.calls) in self.clip and body:
                final = body[-1]['date'][:10]
                body = [b for b in body if b['date'][:10] != final or b['date'][11:13] < '17']  # 17:00 UTC is noon in New York
            body.append({'date': f"{params['endDate']}T21:05:00.000Z", 'open': None, 'high': None, 'low': None, 'close': None})  # after hours, no print
        else:
            assert params['token'] == 'fake-token'
            body = [{'date': f'{d}T00:00:00.000Z', 'open': 1., 'high': 1., 'low': 1., 'close': 1., 'volume': 1,
                     'divCash': .25 if self.days[3:4] and d == self.days[3] else 0.,
                     'splitFactor': 2. if self.days[6:7] and d == self.days[6] else 1.} for d in self.days]
        response.status_code = 200
        response._content = json.dumps(body).encode()
        return response


class Clock:
    def __init__(self, now=2e9):
        self.slept, self.now = [], now

    def sleep(self, seconds):
        self.slept.append(seconds)

    def time(self):
        return self.now


def _daily_calendar(days):
    daily = synthetic(T=len(days))
    daily['symbols'] = {s: {**v, 'bars': [[d, *b[1:]] for d, b in zip(days, v['bars'])]} for s, v in daily['symbols'].items()}
    data.save(daily)
    return daily


def test_backfill_is_paced_resumable_and_seals_a_manifest(monkeypatch):
    days, rows = _rows(12, ('AAA', 'SPY'), 11, .0005, .08, (5,))
    daily = _daily_calendar(days)
    with pytest.raises(data.DataMissing, match='TIINGO_API_KEY'):
        minute.backfill(['AAA'], days[0], days[-1], session=FakeTiingo(days, rows), clock=Clock())
    monkeypatch.setenv('TIINGO_API_KEY', 'fake-token')
    fake, clock = FakeTiingo(days, rows, truncate={'AAA'}, empty={days[7]}, refuse={2}), Clock()
    with pytest.raises(data.DataMissing, match='refused after 2 request.*HTTP 429.*progress saved') as refused:
        minute.backfill(['AAA', 'SPY'], days[0], days[-1], session=fake, clock=clock, pace=90, chunk=5)
    assert 'fake-token' not in str(refused.value) and refused.value.__cause__ is None
    assert clock.slept == [90]
    saved = minute.working()['symbols']['AAA']
    assert sorted(saved['days']) == list(days[:2])  # the response stopped inside day 3: days 1-2 kept, day 3 asked again
    assert fake.calls[1][1]['startDate'] == days[2]
    # Pacing holds across runs: the saved last request time makes the next run's first request wait too.
    paused = minute.backfill(['AAA', 'SPY'], days[0], days[-1], session=fake, clock=clock, pace=90, chunk=5, max_requests=1)
    assert paused['snapshot'] is None and paused['requests'] == 1 and paused['pending'] == {'AAA': 5, 'SPY': 12}
    assert clock.slept == [90, 90]
    clock.now += 60  # 60 s already passed: only the remaining 30 are slept
    done = minute.backfill(['AAA', 'SPY'], days[0], days[-1], session=fake, clock=clock, pace=90, chunk=5)
    assert done['requests'] == 1 + 3 + 2 and clock.slept == [90, 90, 30] + [90]*5  # AAA's last chunk, SPY's three, two corporate actions
    identity = done['snapshot']
    assert identity and not any(done['pending'].values()) and minute.latest() == identity
    manifest = minute.load(identity)
    assert set(manifest['symbols']) == {'AAA', 'SPY'} and minute.verify(manifest) and manifest['calendar'] == list(days)
    assert days[7] not in manifest['symbols']['AAA']['days'] and days[7] in minute.working()['symbols']['AAA']['empty']
    assert sorted(manifest['symbols']['AAA']['days']) == [d for d in days if d != days[7]]
    for day in manifest['symbols']['AAA']['days']:
        assert minute.read_shard(manifest['symbols']['AAA']['days'][day]) == rows['AAA'][day]  # every print, exactly once
    assert manifest['symbols']['AAA']['dividends'] == [[days[3], .125]] and manifest['symbols']['AAA']['splits'] == [[days[6], 2.]]
    assert manifest['irx'] == daily['symbols']['^IRX']
    iex = [c for c in fake.calls if '/iex/' in c[0]]
    assert all(c[1]['resampleFreq'] == '1min' and c[1]['columns'] == 'open,high,low,close,volume' for c in iex)
    # Nothing left to fetch and the corporate actions are checkpointed: a rerun makes no request and seals the same id.
    before = len(fake.calls)
    again = minute.backfill(['AAA', 'SPY'], days[0], days[-1], session=fake, clock=clock)
    assert again['snapshot'] == identity and again['requests'] == 0 and len(fake.calls) == before
    assert 'fake-token' not in json.dumps(manifest) and 'fake-token' not in (state()/'minute'/'working.json').read_text()


def test_backfill_trusts_a_final_day_only_when_it_is_proven_whole(monkeypatch):
    monkeypatch.setenv('TIINGO_API_KEY', 'fake-token')
    days, rows = _rows(6, ('AAA', 'SPY'), 11, .0005, .08, (5,))
    _daily_calendar(days)
    fake = FakeTiingo(days, rows, clip={1})
    done = minute.backfill(['AAA'], days[0], days[4], session=fake, clock=Clock(), chunk=5)
    assert fake.calls[1][1]['startDate'] == days[4]  # day 5 stopped at noon: asked again, not sealed short
    assert minute.read_shard(minute.load(done['snapshot'])['symbols']['AAA']['days'][days[4]]) == rows['AAA'][days[4]]
    # A last day that ends early for real (the 13:00 half-day) is proven by asking for it alone.
    fake = FakeTiingo(days, rows)
    (state()/'minute'/'working.json').unlink()
    done = minute.backfill(['AAA'], days[1], days[5], session=fake, clock=Clock(), chunk=5)
    asked = [(c[1]['startDate'], c[1]['endDate']) for c in fake.calls if '/iex/' in c[0]]
    assert asked == [(days[1], days[5]), (days[5], days[5])]
    assert minute.read_shard(minute.load(done['snapshot'])['symbols']['AAA']['days'][days[5]]) == rows['AAA'][days[5]]


def test_the_one_day_fallback_survives_a_capped_run(monkeypatch):
    monkeypatch.setenv('TIINGO_API_KEY', 'fake-token')
    days, rows = _rows(3, ('AAA', 'SPY'), 11, .0005, .08, (0,))  # day 1 closes at 12:59, days 2-3 print nothing
    _daily_calendar(days)
    fake = FakeTiingo(days, rows, empty={days[1], days[2]})
    runs = [minute.backfill(['AAA'], days[0], days[-1], session=fake, clock=Clock(), chunk=3, max_requests=1) for _ in range(3)]
    asked = [(c[1]['startDate'], c[1]['endDate']) for c in fake.calls if '/iex/' in c[0]]
    assert asked == [(days[0], days[2]), (days[0], days[0]), (days[1], days[2])]  # the retry is asked alone, next run
    assert [r['pending']['AAA'] for r in runs] == [3, 2, 0]
    work = minute.working()['symbols']['AAA']
    assert list(work['days']) == [days[0]] and work['empty'] == [days[1], days[2]]
    assert minute.read_shard(work['days'][days[0]]) == rows['AAA'][days[0]]


def test_backfill_refuses_a_requested_symbol_without_prints_and_resumes_sealing(monkeypatch, capsys):
    monkeypatch.setenv('TIINGO_API_KEY', 'fake-token')
    days, rows = _rows(4, ('AAA', 'SPY'), 11, .0005, .08, ())
    _daily_calendar(days)
    nothing = {**rows, 'BBB': {d: [] for d in days}}
    with pytest.raises(data.DataMissing, match='no IEX prints for BBB'):
        minute.backfill(['BBB', 'SPY'], days[0], days[-1], session=FakeTiingo(days, nothing), clock=Clock())
    assert not (state()/'latest_minute').exists()
    with pytest.raises(data.DataMissing, match='no trading days'):
        minute.backfill(['SPY'], '1999-01-01', '1999-02-01', session=FakeTiingo(days, rows), clock=Clock())
    # Corporate actions are checkpointed: one request per run still finishes sealing.
    fake, outputs = FakeTiingo(days, rows), []
    for _ in range(5):
        outputs.append(minute.backfill(['AAA', 'SPY'], days[0], days[-1], session=fake, clock=Clock(), max_requests=1))
        if outputs[-1]['snapshot']:
            break
    # SPY's days were kept from the refused run above: AAA's days, then AAA's actions, then SPY's actions and the seal.
    assert [o['snapshot'] is None for o in outputs] == [True, True, False]
    assert [('/iex/' in c[0], c[0].split('/')[-2]) for c in fake.calls] == [(True, 'AAA'), (False, 'AAA'), (False, 'SPY')]
    monkeypatch.setattr(minute, 'backfill', lambda *a, **k: {'requests': 1, 'pending': {'AAA': 0, 'SPY': 0}, 'snapshot': None})
    assert cli.main(['minute', 'backfill', '--symbols', 'AAA', '--start', days[0], '--end', days[-1]]) == 4
    assert 'corporate actions pending' in capsys.readouterr().err


def test_minute_cli(monkeypatch, capsys):
    assert cli.main(['minute', 'show']) == 3
    assert cli.main(['calibrate', '--minute']) == 3
    identity, days = build(sessions=8, symbols=('AAA', 'SPY'))
    capsys.readouterr()
    assert cli.main(['minute', 'show']) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown['snapshot'] == identity and shown['symbols']['AAA'] == {'days': 8, 'first': days[0], 'last': days[-1]}
    assert cli.main(['minute', 'verify', identity]) == 0 and json.loads(capsys.readouterr().out)['verified'] is True
    monkeypatch.delenv('TIINGO_API_KEY', raising=False)
    assert cli.main(['minute', 'backfill', '--symbols', 'AAA', '--start', days[0], '--end', days[-1]]) == 3
    assert 'TIINGO_API_KEY' in capsys.readouterr().err
