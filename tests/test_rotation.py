"""Cross-sectional rotation: schema, ranking, no lookahead, replay, null placement; and the legacy bytes it must not move."""
from copy import deepcopy
import json
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError
import yaml

from desk import data, engine, evaluate, goals, strategy
from desk.common import ROOT, canonical, digest
from desk.strategy import Indicator, indicator, signals
from conftest import synthetic
from power_helpers import fresh, full, goal  # noqa: F401  (fixtures: grandfathered goal, gated fresh)

SYMBOLS = ('AAA', 'BBB', 'CCC', 'DDD')


@pytest.fixture(autouse=True)
def controls_passed():
    goals.record({'type': 'calibration', 'engine_hash': goals.engine_hash(), 'passed': True})


def rotation_spec(top=2, lookback=20, rebalance_days=5, floor=0.0, symbols=SYMBOLS):
    return strategy.Strategy.model_validate({
        'name': 'rotation', 'universe': [{'symbol': s, 'reason': 'synthetic'} for s in symbols],
        'rotation': {'lookback': lookback, 'top': top, 'rebalance_days': rebalance_days, 'floor': floor}})


@pytest.fixture
def rsnap():
    return synthetic(symbols=(*SYMBOLS, 'SPY'), seed=11)


@pytest.fixture
def rpanel(rsnap):
    bars = rsnap['symbols']['SPY']['bars']
    return data.panel(rsnap, list(SYMBOLS), bars[0][0], bars[-1][0])


def rotation_goal(goal, tmp_path, spec, **changes):
    path = tmp_path/'rotation.yaml'
    path.write_text(yaml.safe_dump(spec.model_dump()))
    return goals.Goal.model_validate({**full(goal), 'strategy': str(path), **changes})


# --- schema ---------------------------------------------------------------------------------------------------

def test_schema_rotation_replaces_entry_and_exits():
    base = rotation_spec().model_dump()
    assert base['rotation'] == {'lookback': 20, 'top': 2, 'rebalance_days': 5, 'floor': 0.0}
    assert 'entry' not in base and 'exits' not in base
    assert strategy.Strategy.model_validate(base).id == rotation_spec().id
    for extra in ({'entry': 'close > 0'}, {'exits': {'max_days': 3}}, {'entry': 'close > 0', 'exits': {'max_days': 3}},
                  {'entry': None}, {'exits': None}, {'entry': None, 'exits': None}):  # null is not omitted
        with pytest.raises(ValidationError):
            strategy.Strategy.model_validate({**base, **extra})
    without = {k: v for k, v in base.items() if k != 'rotation'}
    with pytest.raises(ValidationError):  # neither rotation nor a rule
        strategy.Strategy.model_validate(without)
    with pytest.raises(ValidationError):
        strategy.Strategy.model_validate({**without, 'entry': 'close > 0'})  # entry without exits


def test_schema_top_and_parameter_bounds():
    base = rotation_spec().model_dump()
    assert rotation_spec(top=3).rotation.top == 3  # four symbols: top may be at most three
    for bad in ({'top': 0}, {'top': 4}, {'top': 9}, {'rebalance_days': 0}, {'lookback': 0}, {'unknown': 1}):
        with pytest.raises(ValidationError):
            strategy.Strategy.model_validate({**base, 'rotation': {**base['rotation'], **bad}})


def test_legacy_strategy_dump_and_ids_are_unchanged(spec):
    expected = {'name': 'fixture', 'universe': [{'symbol': 'AAA', 'reason': 'synthetic', 'hindsight': False}], 'indicators': {},
                'entry': 'close > 0', 'exits': {'signal': None, 'target': None, 'stop': None, 'atr_trail': None, 'max_days': 4}}
    assert spec.model_dump() == expected == spec.model_dump(mode='json')
    assert spec.id == 'S-' + digest(expected)[:8]
    live = strategy.load(ROOT/'strategies/rsi2-nine-etfs.yaml').model_dump()
    assert 'rotation' not in live and live['entry'] and live['exits']


def test_goal_config_is_unchanged_by_grandfathering(goal):
    assert set(goals.config(goal)) == {'id', 'title', 'hypothesis', 'strategy', 'claimed_edge_bps', 'idle', 'cost_bps', 'windows',
                                       'trial_budget', 'giveup', 'dd_ratio', 'sibling'}
    assert goals.config(goal) == goals.config(goals.Goal.model_validate({**full(goal), 'grandfathered': False}))


def legacy_schedule(panel, strategy):
    """The per-symbol scheduler exactly as it was before rotation existed."""
    schedules = {}
    for symbol, df in panel.frames.items():
        entry, exit_signal = signals(df, strategy)
        locations = df.index.get_indexer(panel.dates)
        atr = indicator(df, Indicator(fn='atr', args=[14])).to_numpy()
        trades, active, pending, peak = [], None, False, 0.
        for t, i in enumerate(locations):
            if active is not None and pending:
                trades.append((active, t))
                active, pending = None, False
                continue
            if active is None:
                if i == 0 or not entry[i - 1]:
                    continue
                active = t
                peak = df.open.iloc[i]
            close = df.close.iloc[i]
            price = df.open.iloc[locations[active]]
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


def test_a_pre_change_run_payload_is_reproduced_byte_for_byte(monkeypatch):
    """tests/data/legacy-replay-baseline.canonical.json is canonical(run payload) from the engine before rotation and the
    power gate (dev f22cb60). Recomputed here with the current code through the same compute/finish path replay() uses.
    The engine hash is pinned to the baseline's because the record id, key and null seed derive from it; replay()'s own
    refusal of a different engine is untouched (and tested in test_goals_forward_cli).

    2026-12-30: the deciding gate changed on purpose (common-shift null, excess against the other funds), so the gate's
    outputs are left out; every byte of the book itself (trades, equity, metrics, bars) is still the old engine's."""
    saved_bytes = (Path(__file__).parent/'data'/'legacy-replay-baseline.canonical.json').read_bytes()
    saved = json.loads(saved_bytes)
    snapshot = synthetic(T=60, symbols=('AAA', 'BBB', 'SPY'), seed=777, volatility=.006)
    identity = data.save(snapshot)
    assert identity == saved['snapshot_id']
    goal = goals.Goal.model_validate(saved['goal_config'])
    spec = strategy.Strategy.model_validate(saved['strategy'])
    assert spec.id == saved['strategy_id'] and goals.config(goal) == saved['goal_config']
    monkeypatch.setattr(goals, 'engine_hash', lambda: saved['engine_hash'])
    payload = goals.finish(goals.compute(goal, spec, identity, saved['stage'], saved['forward_start'], saved['reference'], saved['sibling_reference']), goal, [])
    # `regime` (2026-12-30) is a new informational key that never decides.
    assert payload.pop('regime')['decides'] is False
    gate = ('null', 'gates', 'time_to_answer', 'excess_mean', 'excess_sd', 'next_stage', 'status')
    assert payload['gates'][0]['name'] == 'random_timing' and saved['gates'][0]['name'] == 'matched_random_null'
    assert canonical({k: v for k, v in payload.items() if k not in gate}) == canonical({k: v for k, v in saved.items() if k not in gate})


@pytest.mark.parametrize('idle', ['cash', 'benchmark'])
def test_legacy_schedules_and_books_are_byte_identical(snapshot, idle):
    spec = strategy.load(ROOT/'strategies/rsi2-nine-etfs.yaml')
    spec = spec.model_copy(update={'universe': [strategy.Symbol(symbol=s, reason='synthetic') for s in ('AAA', 'BBB')],
                                   'exits': strategy.Exits(signal='close > sma5', max_days=10, target=.03, stop=.02, atr_trail=2.)})
    dates = [b[0] for b in snapshot['symbols']['AAA']['bars']]
    panel = data.panel(snapshot, ['AAA', 'BBB'], dates[210], dates[-1])
    reference = legacy_schedule(panel, spec)
    assert sum(len(v) for v in reference.values()) > 5
    assert engine.schedule(panel, spec) == reference
    now, before = engine.run(panel, spec, 5, idle), engine.simulate(panel, reference, 5, idle)
    assert now.equity.to_numpy().tobytes() == before.equity.to_numpy().tobytes()
    assert canonical([{k: str(v) for k, v in t.items()} for t in now.trades]) == canonical([{k: str(v) for k, v in t.items()} for t in before.trades])


# --- ranking and scheduling -----------------------------------------------------------------------------------

def test_ranking_matches_trailing_return_and_is_deterministic(rpanel):
    spec = rotation_spec(top=2, lookback=20, rebalance_days=5)
    picks = engine.rotation_picks(rpanel, spec)
    assert picks == engine.rotation_picks(rpanel, spec)
    assert list(picks) == list(range(0, len(rpanel.dates), 5))
    assert picks[0] == [] and picks[15] == []  # no 20 sessions of history yet: ineligible, not an error
    assert any(picks[t] for t in picks if t >= 20)
    for t, chosen in picks.items():
        i = rpanel.frames['AAA'].index.get_loc(rpanel.dates[t])
        scores = [(-(df.close.iloc[i]/df.close.iloc[i-20]-1), s) for s, df in rpanel.frames.items() if i >= 20]
        assert chosen == [s for r, s in sorted(scores) if r < 0][:2]


def test_ties_break_by_symbol_ascending(rsnap):
    tied = deepcopy(rsnap)
    tied['symbols']['BBB'] = deepcopy(tied['symbols']['AAA'])  # identical history: every return ties exactly
    bars = tied['symbols']['SPY']['bars']
    panel = data.panel(tied, ['BBB', 'AAA'], bars[0][0], bars[-1][0])  # universe order is not symbol order
    picks = engine.rotation_picks(panel, rotation_spec(top=1, symbols=('BBB', 'AAA')))
    assert set(map(tuple, picks.values())) == {(), ('AAA',)}
    picks = engine.rotation_picks(panel, rotation_spec(top=1, symbols=('BBB', 'AAA'), floor=-1.))  # floor below any return: always a pick once eligible
    assert all(p == ['AAA'] for t, p in picks.items() if t >= 20)


def test_fills_at_the_next_open_and_holds_to_the_next_rebalance(rpanel):
    spec = rotation_spec()
    picks, schedules = engine.rotation_picks(rpanel, spec), engine.schedule(rpanel, spec)
    T = len(rpanel.dates)
    assert sum(len(v) for v in schedules.values()) > 4
    for symbol, trades in schedules.items():
        for a, b in trades:
            assert (a - 1) % 5 == 0 and symbol in picks[a - 1]  # decided at the prior close
            assert b is None or ((b - 1) % 5 == 0 and symbol not in picks[b - 1])
            end = T if b is None else b
            assert all(symbol in picks[t] for t in picks if a - 1 <= t <= end - 2)  # kept at every rebalance in between
    result = engine.run(rpanel, spec, 5, 'benchmark')  # idle sleeves park in SPY without tripping the overlap checks
    assert np.all(np.isfinite(result.equity)) and result.held.shape == (4, T)
    assert result.trades[0]['entry_date'] == rpanel.dates[min(a for v in schedules.values() for a, _ in v)]


def test_floor_idles_every_sleeve(rpanel):
    spec = rotation_spec(floor=10.)  # nothing returned 1000%
    assert all(not p for p in engine.rotation_picks(rpanel, spec).values())
    result = engine.run(rpanel, spec, 5, 'cash')
    assert result.trades == [] and not result.held.any()
    np.testing.assert_allclose(result.equity.to_numpy(), np.cumprod(1 + rpanel.rf.loc[rpanel.dates].to_numpy()))


def test_decisions_at_a_rebalance_do_not_see_later_sessions(rpanel):
    spec = rotation_spec()
    base = engine.rotation_picks(rpanel, spec)
    t0 = 100  # a rebalance close
    assert t0 in base
    perturbed = deepcopy(rpanel)
    for (symbol, df), factor in zip(perturbed.frames.items(), (3., .2, 1.7, .6)):
        later = df.index[df.index.get_loc(perturbed.dates[t0 + 1]):]
        columns = ['open', 'high', 'low', 'close', 'raw_open', 'raw_high', 'raw_low', 'raw_close']
        df.loc[later, columns] = df.loc[later, columns] * factor
    after = engine.rotation_picks(perturbed, spec)
    assert {t: p for t, p in after.items() if t <= t0} == {t: p for t, p in base.items() if t <= t0}
    # A later rebalance may legitimately see the perturbed sessions.
    assert any(after[t] != base[t] for t in base if t > t0)
    # And what those decisions did, fills through t0 + 1, is the same; a later exit may differ.
    def decided(schedules):
        return {s: [(a, b if b is not None and b <= t0 + 1 else None) for a, b in v if a <= t0 + 1] for s, v in schedules.items()}
    assert decided(engine.schedule(rpanel, spec)) == decided(engine.schedule(perturbed, spec))


# --- the rest of the engine on a rotation book -----------------------------------------------------------------

def test_null_places_the_rotations_own_durations(rpanel):
    result = engine.run(rpanel, rotation_spec(), 5, 'cash')
    lengths = {s: [t['days'] for t in result.trades if t['symbol'] == s] for s in rpanel.frames}
    assert sum(map(len, lengths.values())) == len(result.trades) > 0
    T, rng = len(rpanel.dates), np.random.default_rng(3)
    for spans in filter(len, lengths.values()):
        starts, ends = evaluate.placements(spans, T, 20, rng)
        assert (np.sort(ends - starts, axis=1) == np.sort(spans)).all()  # the same durations, permuted
        assert starts.min() >= 0 and ends.max() <= T and (starts[:, 1:] > ends[:, :-1]).all()
    out = evaluate.null(rpanel, result, 100, 3, 5)
    assert out['count'] == 100 and 0 <= out['percentile'] <= 1
    assert evaluate.null(rpanel, result, 100, 3, 5) == out  # deterministic for a seed


@pytest.mark.parametrize('idle', ['cash', 'benchmark'])
def test_rotation_run_replays_byte_for_byte(goal, rsnap, tmp_path, idle):
    spec = rotation_spec()
    rotating = rotation_goal(goal, tmp_path, spec, idle=idle)
    run = goals.run_goal(rotating, data.save(rsnap))
    assert run['strategy'] == spec.model_dump() and 'entry' not in run['strategy'] and run['metrics']['trades'] > 0
    assert strategy.Strategy.model_validate(run['strategy']).id == run['strategy_id'] == spec.id
    assert goals.replay(run['id']) == run['id']
    saved = next(r['payload'] for r in goals.ledger() if r['payload'].get('id') == run['id'])
    again = goals.finish(goals.compute(rotating, spec, run['snapshot_id'], 'in_sample', None, run['reference'], run['sibling_reference']), rotating, [])
    assert canonical(again) == canonical(saved)


def test_the_gate_dry_runs_a_rotation(fresh, rsnap, tmp_path):
    rotating = rotation_goal(fresh, tmp_path, rotation_spec(), claimed_edge_bps=300)
    check = goals.power_check(rotating, data.save(rsnap))
    assert check['trades_in_sample'] > 0 and check['windows']['in_sample']['power'] is not None


# --- the staged files ------------------------------------------------------------------------------------------

def test_g005_and_the_staged_breadth_goal():
    spec = strategy.load(ROOT/'strategies/G-005-momentum.yaml')
    assert spec.rotation.model_dump() == {'lookback': 126, 'top': 3, 'rebalance_days': 5, 'floor': 0.0}
    assert len(spec.symbols) == len(set(spec.symbols)) == 24 and not any(s.hindsight for s in spec.universe)
    assert not {'XLC', 'DBC', 'USO', 'SLV', 'HYG', 'UUP'} & set(spec.symbols)
    goal = next(g for g in goals.load_all() if g.id == 'G-005')
    assert (goal.claimed_edge_bps, goal.trial_budget, goal.strategy, goal.grandfathered) == (40, 3, 'strategies/G-005-momentum.yaml', False)
    assert [str(d) for d in goal.windows.in_sample] == ['2005-01-03', '2021-12-31']
    assert [str(d) for d in goal.windows.holdout] == ['2022-01-03', '2026-12-24']
    # G-006 is staged outside goals/, so nothing loads or runs it.
    assert {g.id for g in goals.load_all()} == {'G-002', 'G-003', 'G-004', 'G-005', 'G-009'}
    staged = goals.Goal.model_validate(yaml.safe_load((ROOT/'goals/staged/G-006-breadth.yaml').read_text()))
    wide = strategy.load(ROOT/staged.strategy)
    assert staged.id == 'G-006' and not staged.grandfathered
    assert set(spec.symbols) < set(wide.symbols) and len(wide.symbols) >= 30 and not any(s.hindsight for s in wide.universe)
    assert wide.rotation == spec.rotation
