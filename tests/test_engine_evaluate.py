from copy import deepcopy
import time

import numpy as np
import pandas as pd
import pytest

from desk import data, engine, evaluate, strategy
from desk.common import canonical
from conftest import synthetic


def six_bars():
    dates = pd.bdate_range('2020-01-01', periods=7).strftime('%Y-%m-%d').tolist()
    symbols = {}
    for symbol, opens, closes in [('AAA', [90, 100, 112, 120, 110, 121, 99], [95, 110, 115, 118, 120, 108, 100]),
                                  ('SPY', [200, 200, 204, 210, 220, 225, 230], [200, 202, 208, 215, 222, 228, 232]),
                                  ('^IRX', [25.2]*7, [25.2]*7)]:
        symbols[symbol] = {'bars': [[d, o, max(o, c), min(o, c), c, 1] for d, o, c in zip(dates, opens, closes)], 'dividends': [], 'splits': []}
    return data.panel({'symbols': symbols}, ['AAA'], dates[1], dates[-1])


@pytest.mark.parametrize('idle', ['cash', 'benchmark'])
def test_six_bar_hand_fills_and_costs(spec, idle):
    panel = six_bars()
    spec = spec.model_copy(update={'exits': strategy.Exits(max_days=2)})
    result = engine.run(panel, spec, 10, idle)
    c, rf = .999, .001
    if idle == 'cash':
        factors = [110/100*c, 115/110, 120/115*c*(1+rf), 120/110*c, 108/120, 99/108*c*(1+rf)]
    else:
        factors = [110/100*c*c, 115/110, 120/115*c*c*215/210, 220/215*120/110*c*c, 108/120, 99/108*c*c*232/230]
    np.testing.assert_allclose(result.equity, np.cumprod(factors), rtol=1e-13)
    assert result.held.tolist() == [[True, True, False, True, True, False]]
    assert [t['entry_date'] for t in result.trades] == [panel.dates[0], panel.dates[3]]
    assert [t['exit_date'] for t in result.trades] == [panel.dates[2], panel.dates[5]]
    assert result.trades[0]['net_return'] == pytest.approx(1.2*c**(4 if idle == 'benchmark' else 2)-1)
    assert result.trades[0]['entry_raw'] == result.trades[0]['entry_adjusted'] == 100


def test_window_end_mark_and_no_exit_cost(spec):
    panel = six_bars()
    spec = spec.model_copy(update={'exits': strategy.Exits(max_days=10)})
    result = engine.run(panel, spec, 10, 'cash')
    assert len(result.trades) == 1
    assert result.trades[0]['exit_date'] is None
    assert result.equity.iloc[-1] == pytest.approx(100/100*.999)
    assert result.trades[0]['days'] == 6
    edge = engine.run(panel, spec, 10, 'cash', .008)
    assert edge.equity.iloc[-1]/result.equity.iloc[-1] == pytest.approx(1.008)


@pytest.mark.parametrize('exits', [strategy.Exits(target=.05), strategy.Exits(stop=.01), strategy.Exits(atr_trail=.1), strategy.Exits(signal='close > 100')])
def test_every_exit_is_next_open(spec, exits):
    panel = six_bars()
    result = engine.run(panel, spec.model_copy(update={'exits': exits}))
    for t in result.trades:
        if t['exit_date']:
            assert t['exit_adjusted'] == panel.frames['AAA'].loc[t['exit_date'], 'open']
            assert t['exit_date'] > t['entry_date']


def test_warmup_and_lookahead(snapshot):
    spec = strategy.load('strategies/rsi2-nine-etfs.yaml')
    spec = spec.model_copy(update={'universe': [strategy.Symbol(symbol='AAA', reason='synthetic')]})
    dates = [b[0] for b in snapshot['symbols']['AAA']['bars']]
    cutoff = dates[700]
    before = data.panel(snapshot, ['AAA'], dates[210], dates[-1])
    altered = deepcopy(snapshot)
    for symbol in ('AAA', 'SPY'):
        for bar in altered['symbols'][symbol]['bars'][701:]:
            bar[1:5] = [x*2 for x in bar[1:5]]
    after = data.panel(altered, ['AAA'], dates[210], dates[-1])
    for a, b in zip(strategy.signals(before.frames['AAA'], spec), strategy.signals(after.frames['AAA'], spec)):
        np.testing.assert_array_equal(a[:701], b[:701])
    a, b = engine.run(before, spec), engine.run(after, spec)
    np.testing.assert_array_equal(a.equity.loc[:cutoff], b.equity.loc[:cutoff])
    for t in a.trades:
        if t['entry_date'] <= cutoff:
            assert any(v['entry_date'] == t['entry_date'] for v in b.trades)
    assert not strategy.indicator(before.frames['AAA'], strategy.Indicator(fn='sma', args=[200])).loc[dates[210]:].isna().any()


def test_equal_sleeves_no_rebalancing(panel):
    schedules = {'AAA': [(0, 5)], 'BBB': [(20, 25)]}
    result = engine.simulate(panel, schedules)
    np.testing.assert_allclose(result.equity, result.sleeve_equity.mean(axis=0))
    assert result.held.sum() == 10


def test_metric_hand_values():
    equity = pd.Series([1.1, .99, 1.089])
    rf = np.array([.001]*3)
    trades = [{'exit_date': 'x', 'net_return': .2}, {'exit_date': 'x', 'net_return': -.1}, {'exit_date': None, 'net_return': .3}]
    stats = evaluate.metrics(equity, rf, trades, np.array([[1, 1, 0], [0, 1, 0]]))
    assert stats['total'] == pytest.approx(.089)
    assert stats['cagr'] == pytest.approx(1.089**84-1)
    assert stats['sharpe'] == pytest.approx(np.mean([.099, -.101, .099])/np.std([.099, -.101, .099])*np.sqrt(252))
    assert stats['max_drawdown'] == pytest.approx(.1)
    assert stats['exposure'] == .5
    assert stats['win_rate'] == .5
    assert stats['payoff'] == 2
    assert stats['expectancy_bps'] == pytest.approx(500)
    assert evaluate.metrics([.8, .9], [0, 0])['max_drawdown'] == pytest.approx(.2)


def test_placement_spacing_and_null_reproducibility(panel):
    lengths = [2, 4, 1, 10, 3]
    a, b = evaluate.placements(lengths, 50, 1000, np.random.default_rng(3))
    assert np.all(a[:, 1:] >= b[:, :-1]+1)
    assert np.all(b[:, -1] <= 50)
    assert np.all(a[:, 0] >= 0)
    np.testing.assert_array_equal(np.sort(b-a, axis=1), np.tile(sorted(lengths), (1000, 1)))
    result = engine.simulate(panel, {s: [(20, 24), (30, 32)] for s in panel.frames})
    first = evaluate.null(panel, result)
    assert canonical(first) == canonical(evaluate.null(panel, result))
    assert 0 <= first['percentile'] <= 1 and first['method'] == 'common_shift' and first['statistic'] == 'cash'  # the default
    assert evaluate.null(panel, result, against='peers')['statistic'] == 'peers'
    assert first['count'] == len(panel.dates) - 2*evaluate.MIN_SHIFT + 1  # every shift of at least a quarter, either way
    sampled = evaluate.null(panel, result, 100, 4)
    assert sampled['count'] == 100 and sampled == evaluate.null(panel, result, 100, 4)  # deterministic for a seed
    assert evaluate.null(panel, engine.simulate(panel, {}))['reason'] == 'zero trades'
    short = panel.__class__({s: f.iloc[:100] for s, f in panel.frames.items()}, panel.spy, panel.rf, panel.dates[:100])
    assert 'too short' in evaluate.null(short, engine.simulate(short, {'AAA': [(5, 9)]}))['reason']


def _book_by_hand(panel, schedule, k, against):
    """The excess of `schedule` moved by k sessions, computed trade by trade from opens (the other fund or cash as reference)."""
    T, names = len(panel.dates), list(panel.frames)
    logs = {s: np.log(np.r_[f.loc[panel.dates].open.to_numpy(), f.loc[panel.dates].close.iloc[-1]]) for s, f in panel.frames.items()}
    logs['cash'] = np.r_[0., np.cumsum(np.log1p(panel.rf.loc[panel.dates].to_numpy()))]
    out = []
    for symbol, trades in schedule.items():
        other = next(n for n in names if n != symbol) if against == 'peers' else 'cash'
        for a, b in trades:
            end, sides = (T, 1) if b is None else (b, 2)
            s, e = (a + k) % T, (a + k) % T + end - a
            pieces = [(s, min(e, T))] + ([(0, e - T)] if e > T else [])
            out.append(sum(logs[symbol][y] - logs[symbol][x] - (logs[other][y] - logs[other][x]) for x, y in pieces) + sides*np.log1p(-5/1e4))
    return float(np.mean(out))


@pytest.mark.parametrize('against', ['cash', 'peers'])
def test_shift_zero_is_the_booked_trades_and_shifts_wrap_by_hand(panel, against):
    T = len(panel.dates)
    schedule = {'AAA': [(10, 14), (200, 230), (T-20, None)], 'BBB': [(5, 8), (T-9, T-2)]}
    result = engine.simulate(panel, schedule, 5)
    book = evaluate.Book(panel, result.trades, against)
    assert book.statistic == against and book.n == 2
    observed = book.observed()
    shifts = (0, 10, 37, T//2, T-30)  # 10 splits the open trade across the end; the last two move trades past it
    shifted, inside = book.shifted(0, T, shifts)
    assert inside == len(result.trades) == 5
    np.testing.assert_allclose(shifted[0], observed.mean(), rtol=0, atol=1e-12)  # prices reproduce the engine's book
    for value, k in zip(shifted, shifts):
        assert value == pytest.approx(_book_by_hand(panel, schedule, k, against), abs=1e-12)
    # A planted edge lives in the booked returns, never in shifted prices.
    planted = evaluate.Book(panel, engine.simulate(panel, schedule, 5, alpha=.01).trades, against)
    assert planted.observed().mean() == pytest.approx(observed.mean() + np.log1p(.01), abs=1e-9)
    np.testing.assert_allclose(planted.shifted(0, T, [37])[0], book.shifted(0, T, [37])[0], atol=1e-12)


def test_single_fund_books_are_measured_against_cash(panel):
    one = panel.__class__({'AAA': panel.frames['AAA']}, panel.spy, panel.rf, panel.dates)
    result = engine.simulate(one, {'AAA': [(10, 14)]}, 5)
    book = evaluate.Book(one, result.trades)
    rf = np.r_[0., np.cumsum(np.log1p(one.rf.loc[one.dates].to_numpy()))]
    assert book.statistic == 'cash'
    assert book.observed()[0] == pytest.approx(np.log1p(result.trades[0]['net_return']) - (rf[14] - rf[10]))
    with pytest.raises(ValueError, match='at least two funds'):
        evaluate.Book(one, result.trades, 'peers')
    with pytest.raises(ValueError, match='unknown reference'):
        evaluate.Book(one, result.trades, 'spy')


def test_timing_the_funds_share_cancels_against_peers_but_not_against_cash(panel):
    """Why the reference is declared per goal (2026-12-30): two funds that move together, both bought on the same days.
    Against cash each trade keeps its whole move; against the other fund the move cancels and only costs are left."""
    twin = panel.__class__({'AAA': panel.frames['AAA'], 'BBB': panel.frames['AAA'].copy()}, panel.spy, panel.rf, panel.dates)
    trades = engine.simulate(twin, {s: [(10, 30), (100, 140)] for s in twin.frames}, 5).trades
    gross = np.log1p([t['gross_return'] for t in trades])
    net = np.log1p([t['net_return'] for t in trades])
    np.testing.assert_allclose(evaluate.trade_excess(twin, trades, 'peers'), net - gross, atol=1e-12)
    rf = np.r_[0., np.cumsum(np.log1p(twin.rf.loc[twin.dates].to_numpy()))]
    at = {d: i for i, d in enumerate(twin.dates)}
    held = np.array([rf[at[t['exit_date']]] - rf[at[t['entry_date']]] for t in trades])
    np.testing.assert_allclose(evaluate.trade_excess(twin, trades, 'cash'), net - held, atol=1e-12)


def test_trade_excess_hand():
    panel = six_bars()
    result = engine.simulate(panel, {'AAA': [(0, 2), (3, None)]}, 10)
    closed = result.trades[0]
    rf = np.r_[0., np.cumsum(np.log1p(panel.rf.loc[panel.dates].to_numpy()))]
    actual = evaluate.trade_excess(panel, result.trades)
    assert len(actual) == 1  # the open trade is not a closed excess
    assert actual[0] == pytest.approx(np.log1p(closed['net_return']) - (rf[2] - rf[0]))


def test_null_realistic_speed():
    snapshot = synthetic(T=14*252, symbols=tuple('ABCDEFGHI')+('SPY',))
    dates = snapshot['symbols']['SPY']['bars']
    panel = data.panel(snapshot, list('ABCDEFGHI'), dates[0][0], dates[-1][0])
    schedules = {s: [(i, i+2) for i in range(0, 14*252-2, 3)][:14*75] for s in panel.frames}
    result = engine.simulate(panel, schedules)
    started = time.monotonic()
    matched = evaluate.null(panel, result)
    assert matched['count'] == len(panel.dates) - 2*evaluate.MIN_SHIFT + 1
    assert time.monotonic()-started < 30


def test_calibration_passes_and_detects_broken_null(monkeypatch):
    snapshot = synthetic(T=252*8, symbols=('AAA', 'BBB', 'CCC', 'DDD', 'SPY'), volatility=.003)
    dates = snapshot['symbols']['SPY']['bars']
    panel = data.panel(snapshot, ['AAA', 'BBB', 'CCC', 'DDD'], dates[0][0], dates[-1][0])
    result = evaluate.calibrate(panel)
    assert result['passed'], result
    assert .02 <= result['no_edge_pass_rate'] <= .08
    assert .02 <= result['synchronized_no_edge_pass_rate'] <= .08  # funds buying together: the case the old null missed
    assert result['planted_pass_rate'] >= .80
    assert result['buy_hold_cagr_difference'] <= .001
    assert set(result['by_reference']) == {'cash', 'peers'} and all(r['passed'] for r in result['by_reference'].values())
    monkeypatch.setattr(evaluate, 'null', lambda *a, **kw: {'percentile': 1.})
    broken = evaluate.calibrate(panel)
    assert not broken['passed']
    assert broken['no_edge_pass_rate'] == broken['synchronized_no_edge_pass_rate'] == 1


def test_future_dividend_reference_cannot_change_absolute_price_signals(spec):
    snapshot = synthetic(T=300)
    bars = snapshot['symbols']['AAA']['bars']
    snapshot['symbols']['AAA']['dividends'] = [[bars[250][0], 10.]]
    # This threshold is crossed if a future dividend is applied prematurely.
    threshold = bars[100][4] * .95
    spec = spec.model_copy(update={'entry': f'close > {threshold}', 'indicators': {'sma': strategy.Indicator(fn='sma', args=[5])}})
    first = data.frame(snapshot['symbols']['AAA'])
    revised = deepcopy(snapshot)
    revised['symbols']['AAA']['bars'][249][4] *= 3
    second = data.frame(revised['symbols']['AAA'])
    for x, y in zip(strategy.signals(first, spec), strategy.signals(second, spec)):
        np.testing.assert_array_equal(x[:201], y[:201])
    assert strategy.signals(first, spec)[0][100]
    # The as-of indicator agrees with a snapshot ending on the decision date.
    prefix = deepcopy(snapshot['symbols']['AAA'])
    prefix['bars'] = prefix['bars'][:201]
    prefix['dividends'] = []
    for text in ('sma > 90', 'close > sma', 'close > 90 and sma < 150'):
        rule = spec.model_copy(update={'entry': text})
        np.testing.assert_array_equal(strategy.signals(first, rule)[0][:201], strategy.signals(data.frame(prefix), rule)[0])


def test_regime_measurement_is_informational_deterministic_and_aligned(snapshot):
    panel = data.panel(snapshot, ['AAA', 'BBB'], '2000-12-01', snapshot['symbols']['AAA']['bars'][-1][0])
    spec = strategy.Strategy.model_validate({'name': 'regime', 'universe': [{'symbol': s, 'reason': 'synthetic'} for s in ('AAA', 'BBB')],
        'indicators': {'r5': {'fn': 'ret', 'args': [5]}}, 'entry': 'r5 < -0.01', 'exits': {'max_days': 3}})
    trades = engine.run(panel, spec, 5, 'cash').trades
    first, second = evaluate.regime(panel, trades, seed=7), evaluate.regime(panel, trades, seed=7)
    assert canonical(first) == canonical(second) and first['decides'] is False
    assert first['trades'] == first['trending']['trades'] + first['sideways']['trades'] > 30
    assert 0 < first['p_value'] <= 1 and -1 <= first['rank_correlation'] <= 1
    # The score is read at the signal close, the session before the fill: changing the fill day's prices cannot move it.
    t = next(t for t in trades if t['exit_date'])
    frame = panel.frames[t['symbol']]
    i = frame.index.get_loc(t['entry_date'])
    close, atr = frame.close, evaluate_atr(frame)
    expected = (close.iloc[i-1] / close.iloc[i-1-63] - 1) / (atr.iloc[i-1] / close.iloc[i-1])
    assert (expected >= 8) == (expected >= evaluate.REGIME['threshold'])
    assert evaluate.regime(panel, [], seed=7)['p_value'] is None  # nothing to measure, no NaN in the payload


def evaluate_atr(frame):
    return strategy.indicator(frame, strategy.Indicator(fn='atr', args=[14]))


def test_g009_files_are_honest_and_load():
    import yaml
    from desk import goals
    goal = goals.Goal.model_validate(yaml.safe_load(open('goals/G-009-trend-pullback.yaml')))
    spec = goals.selected(goal, [])
    assert goal.claimed_edge_bps == 60 and goal.trial_budget == 3 and not goal.grandfathered
    assert len(spec.symbols) == 38 and not any(s.hindsight for s in spec.universe)
