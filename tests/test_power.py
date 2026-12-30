"""The statistical power gate: math, ledger transparency, draft enforcement, scorecard."""
from copy import deepcopy
import json
from pathlib import Path
from statistics import NormalDist

import pytest
import yaml

from desk import cli, data, evaluate, forward, goals, report
from desk.common import digest, state
from power_helpers import fresh, full, goal  # noqa: F401  (fixtures: grandfathered goal, gated fresh)


@pytest.fixture(autouse=True)
def controls_passed():
    goals.record({'type': 'calibration', 'engine_hash': goals.engine_hash(), 'passed': True})


@pytest.fixture
def passing_null(monkeypatch):
    monkeypatch.setattr(evaluate, 'null', lambda *a, **kw: {'percentile': 1., 'reason': None, 'count': 800})


def variant(goal, tmp_path, name, days=None, entry=None, **changes):
    """The goal pointed at a copy of its strategy with other exits (or entry) and any goal fields changed."""
    content = yaml.safe_load(Path(goal.strategy).read_text())
    if days is not None:
        content['exits'] = {'max_days': days}
    if entry is not None:
        content['entry'] = entry
    path = tmp_path/f'{name}.yaml'
    path.write_text(yaml.safe_dump(content))
    return goals.Goal.model_validate({**full(goal), 'strategy': str(path), **changes})


def power_checks(goal):
    return [r for r in goals.history(goal.id) if r['type'] == 'power_check']


def goals_dir(tmp_path, goal):
    directory = tmp_path/'goals'
    directory.mkdir(exist_ok=True)
    (directory/f'{goal.id}.yaml').write_text(yaml.safe_dump(full(goal)))
    return directory


# --- the math -----------------------------------------------------------------------------------------------

def test_alpha_parameterized_trade_count():
    assert NormalDist().inv_cdf(1 - .05/10) == pytest.approx(2.5758, abs=1e-3)
    n = evaluate.power_trades(120, 40, .05/10)
    assert n == pytest.approx(((NormalDist().inv_cdf(.995) + .842) * 3) ** 2)
    # At the holdout alpha it is the formula time_to_answer already ships.
    shipped = evaluate.time_to_answer(.012, 40, 1)['trades']
    assert evaluate.power_trades(120, 40, .05) == pytest.approx(shipped, rel=1e-3)
    assert evaluate.power_trades(None, 40, .005) is None
    assert evaluate.power_trades(120, 0, .005) is None


def test_power_at_the_needed_count_is_eighty_percent():
    n = evaluate.power_trades(120, 20, .005)
    assert evaluate.power_at(n, 120, 20, .005) == pytest.approx(.8, abs=1e-3)
    assert evaluate.power_at(0, 120, 20, .005) == 0.


def test_both_windows_use_the_trial_adjusted_alpha_and_the_pass_boundary():
    needed = evaluate.power_trades(120, 40, .005)
    assert 105 < needed < 106
    # 252 sessions each way makes expected trades exactly the closed count.
    ok = evaluate.power_gate(40, 10, 120, 106, 252, 252)
    assert ok['passed'] and ok['reason'] is None
    for window in ok['windows'].values():
        assert window['alpha'] == .005 and window['ok'] and window['trades_needed'] == needed and window['sd_bps'] == 120
    bad = evaluate.power_gate(40, 10, 120, 105, 252, 252)
    assert not bad['passed'] and all(not w['ok'] for w in bad['windows'].values())
    assert 'needs' in bad['reason']
    # The claimed edge, not a measured mean, drives the count: halve it and the need quadruples.
    assert evaluate.power_gate(20, 10, 120, 106, 252, 252)['windows']['holdout']['trades_needed'] == pytest.approx(4*needed)


def test_holdout_expectation_is_rate_times_years_and_can_bind():
    gate = evaluate.power_gate(40, 10, 120, 1700, 4284, 1260)  # 100 trades a year in, 5 years of holdout
    assert gate['windows']['holdout']['trades_expected'] == pytest.approx(1700*1260/4284)
    assert gate['windows']['in_sample']['trades_expected'] == 1700
    assert gate['windows']['holdout']['years'] == gate['windows']['in_sample']['years'] == pytest.approx(
        gate['windows']['holdout']['trades_needed'] / (1700*252/4284))
    # Plenty in-sample (170 >= 105.2) but the five-year holdout expects only ~50.
    sparse = evaluate.power_gate(40, 10, 120, 170, 4284, 1260)
    assert sparse['windows']['in_sample']['ok'] and not sparse['windows']['holdout']['ok'] and not sparse['passed']


def test_floor_of_thirty_trades_and_zero_trade_dry_runs():
    few = evaluate.power_gate(1000, 10, 50, 12, 4284, 1260)  # needs ~2 trades, but 12 in 17 years is not enough
    assert not few['passed'] and 'minimum 30' in few['reason']
    assert not few['windows']['in_sample']['ok'] and few['windows']['in_sample']['trades_needed'] < 30
    none = evaluate.power_gate(40, 10, None, 0, 4284, 1260)
    assert not none['passed']
    assert none['windows']['in_sample']['trades_needed'] is None and none['windows']['in_sample']['years'] is None
    assert none['windows']['in_sample']['trades_expected'] == 0
    # sd = 0 computes zero trades needed; the floor still decides.
    flat = evaluate.power_gate(40, 10, 0., 20, 252, 252)
    assert flat['windows']['in_sample']['trades_needed'] == 0 and not flat['passed']
    assert evaluate.power_gate(40, 10, 0., 40, 252, 252)['passed']


@pytest.mark.parametrize('edge', [0, -5])
def test_nonpositive_edge_is_rejected_before_any_computation(edge):
    gate = evaluate.power_gate(edge, 10, 120, 5000, 4284, 1260)
    assert not gate['passed'] and 'positive' in gate['reason']
    for window in gate['windows'].values():
        assert window['alpha'] == .005 and window['ok'] is False
        assert all(window[k] is None for k in ('trades_expected', 'sd_bps', 'trades_needed', 'years'))


def test_sparse_versus_dense_planted_edges():
    sparse = lambda edge: evaluate.power_gate(edge, 10, 120, 170, 4284, 1260)  # ~10 trades a year
    dense = lambda edge: evaluate.power_gate(edge, 10, 120, 1360, 4284, 1260)  # ~80 trades a year
    assert not sparse(0)['passed'] and not dense(0)['passed']
    assert not sparse(20)['passed'] and not sparse(40)['passed']
    assert dense(40)['passed']


# --- the ledger -----------------------------------------------------------------------------------------------

def test_power_check_is_invisible_to_state_selection_fixed_fields_and_replay(goal, snapshot, spec, tmp_path, passing_null):
    check = {'type': 'power_check', 'goal': goal.id, 'id': 'P-1', 'passed': True, 'claimed_edge_bps': 20, 'windows': {}}
    other = tmp_path/'other.yaml'
    other.write_text(yaml.safe_dump({**spec.model_dump(), 'name': 'other'}))
    iterate = {'type': 'iterate', 'goal': goal.id, 'strategy_path': str(other), 'strategy_id': 'S-x'}
    assert goals.current(goal, [check]) == ('draft', 'open')
    assert goals.current(goal, [iterate, check]) == ('in_sample', 'open')
    assert goals.current(goal, [{'type': 'retire', 'goal': goal.id, 'reason': 'done'}, check]) == ('retired', 'retired')
    assert goals.selected(goal, [check]).id == spec.id
    assert goals.selected(goal, [iterate, check]).name == 'other'
    Path(goal.strategy).write_text('invalid: yes')
    frozen = {'type': 'run', 'stage': 'holdout', 'strategy': spec.model_dump(), 'goal_config': goals.config(goal)}
    assert goals.selected(goal, [frozen, check]).id == spec.id
    goals.validate_fixed(goal, [frozen, check])
    with pytest.raises(ValueError, match='frozen'):
        goals.validate_fixed(goals.Goal.model_validate({**full(goal), 'claimed_edge_bps': 25}), [frozen, check])


def test_checks_between_runs_change_nothing(goal, snapshot, passing_null, monkeypatch):
    monkeypatch.setattr(evaluate, 'null', lambda *a, **kw: {'percentile': .1, 'reason': None, 'count': 800})
    identity = data.save(snapshot)
    first = goals.run_goal(goal, identity)
    before = (goals.current(goal), goals.selected(goal, goals.history(goal.id)).id)
    check = goals.power_check(goal, identity)
    assert goals.history(goal.id)[-1]['type'] == 'power_check'
    assert (goals.current(goal), goals.selected(goal, goals.history(goal.id)).id) == before
    # Re-running the same stage finds its record and writes no 'reuse' because a check came last.
    assert goals.run_goal(goal, identity)['id'] == first['id']
    assert 'reuse' not in [r['type'] for r in goals.history(goal.id)]
    assert goals.replay(first['id']) == first['id']
    assert check['informational']


# --- enforcement ----------------------------------------------------------------------------------------------

def test_draft_goal_cannot_run_without_a_passing_check(fresh, snapshot, tmp_path, capsys):
    identity = data.save(snapshot)
    with pytest.raises(ValueError, match='power check'):
        goals.run_goal(fresh, identity)
    [check] = power_checks(fresh)
    assert goals.current(fresh) == ('draft', 'open') and not [r for r in goals.history(fresh.id) if r['type'] == 'run']
    assert check['passed'] is False and check['reason'] and not check['informational']
    assert check['strategy_id'] and check['snapshot_id'] == identity and check['engine_hash'] == goals.engine_hash()
    inside, holdout = check['windows']['in_sample'], check['windows']['holdout']
    assert inside['alpha'] == holdout['alpha'] == pytest.approx(.025)
    assert inside['trades_expected'] >= 30 and inside['sd_bps'] > 0
    assert inside['trades_needed'] > inside['trades_expected'] and not inside['ok'] and not holdout['ok']
    assert holdout['trades_expected'] == pytest.approx(check['trades_closed'] * check['holdout_sessions'] / check['in_sample_sessions'])
    assert inside['trades_needed'] == holdout['trades_needed']
    # Same inputs again: still refused, not recorded twice.
    size = len(goals.ledger())
    with pytest.raises(ValueError, match='power check'):
        goals.run_goal(fresh, identity)
    assert len(goals.ledger()) == size
    # The CLI exits nonzero and says why.
    directory = goals_dir(tmp_path, fresh)
    assert cli.main(['--goals-dir', str(directory), 'goal', 'run', fresh.id]) == 1
    assert check['id'] in capsys.readouterr().err
    assert len(power_checks(fresh)) == 1


def test_passing_check_lets_the_goal_run(fresh, snapshot, tmp_path, passing_null):
    strong = variant(fresh, tmp_path, 'strong', claimed_edge_bps=300)
    run = goals.run_goal(strong, data.save(snapshot))
    assert run['type'] == 'run' and run['stage'] == 'in_sample'
    assert [r['type'] for r in goals.history(strong.id)] == ['power_check', 'run']
    assert power_checks(strong)[0]['passed']
    assert 'grandfathered' not in run['goal_config']
    # The check sits in the history BEFORE the run being replayed, so replay's slice of prior records contains it.
    ids = [r.get('id') for r in goals.history(strong.id)]
    assert ids.index(power_checks(strong)[0]['id']) < ids.index(run['id'])
    assert goals.replay(run['id']) == run['id']


def test_a_cached_check_never_authorizes_a_run_after_the_windows_change(fresh, snapshot, tmp_path, passing_null):
    identity = data.save(snapshot)
    good = variant(fresh, tmp_path, 'good', days=1)
    original = goals.power_check(good, identity)
    assert original['passed'] and original['goal_windows'] == goals.config(good)['windows']
    # Shorten the holdout to ~10 sessions: ~5 trades expected there, far under the 30 floor.
    shorter = goals.Goal.model_validate({**full(good), 'windows': {'in_sample': ['2000-01-03', '2001-12-31'], 'holdout': ['2002-01-01', '2002-01-15']}})
    with pytest.raises(goals.PowerGateRejected, match='power check'):
        goals.run_goal(shorter, identity)
    assert not [r for r in goals.history(good.id) if r['type'] == 'run']
    refused = [c for c in power_checks(good) if c['id'] != original['id']]
    assert len(refused) == 1 and not refused[0]['passed'] and refused[0]['holdout_sessions'] < original['holdout_sessions']
    # The original windows still hold their own record: one per (goal, strategy, snapshot, windows).
    assert goals.power_check(good, identity)['id'] == original['id'] and len(power_checks(good)) == 2
    assert goals.run_goal(good, identity)['type'] == 'run'


def test_failed_then_passing_check_at_the_same_edge(fresh, snapshot, tmp_path, passing_null):
    identity = data.save(snapshot)
    with pytest.raises(ValueError, match='power check'):
        goals.run_goal(fresh, identity)  # four-day trades: ~100 of them, ~350 needed
    sharper = variant(fresh, tmp_path, 'one-day', days=1)  # one-day trades: ~260, ~90 needed
    assert goals.run_goal(sharper, identity)['type'] == 'run'
    failed, passed = power_checks(fresh)
    assert (failed['passed'], passed['passed']) == (False, True)
    assert failed['claimed_edge_bps'] == passed['claimed_edge_bps'] == 20
    assert failed['strategy_id'] != passed['strategy_id']


def test_claimed_edge_cannot_be_raised_to_clear_a_failed_check(fresh, snapshot, tmp_path, passing_null):
    identity = data.save(snapshot)
    with pytest.raises(ValueError, match='power check'):
        goals.run_goal(fresh, identity)
    raised = variant(fresh, tmp_path, 'raised', claimed_edge_bps=300)
    with pytest.raises(ValueError, match='raised'):
        goals.run_goal(raised, identity)
    assert len(power_checks(fresh)) == 1 and not [r for r in goals.history(fresh.id) if r['type'] == 'run']


def test_a_pass_qualifies_only_its_own_snapshot_strategy_and_engine(fresh, snapshot, tmp_path, passing_null, monkeypatch):
    good = variant(fresh, tmp_path, 'good', days=1)
    first = data.save(snapshot)
    revised = deepcopy(snapshot)
    revised['symbols']['AAA']['bars'][5][4] += .01
    second = data.save(revised)
    a = goals.power_check(good, first)
    assert a['passed'] and goals.power_check(good, first)['id'] == a['id']
    run = goals.run_goal(good, second)  # another snapshot: gated again, a new record
    b = power_checks(good)[1]
    assert run['type'] == 'run' and b['id'] != a['id'] and b['snapshot_id'] == second
    spec = goals.selected(good, [])
    monkeypatch.setattr(goals, 'engine_hash', lambda: 'another engine')
    assert goals.power_key(good, spec, first) != {**goals.power_key(good, spec, first), 'engine_hash': a['engine_hash']}
    assert goals.power_key(good, spec, first)['engine_hash'] == 'another engine'


def test_dry_run_never_reads_holdout_prices(fresh, snapshot, tmp_path):
    good = variant(fresh, tmp_path, 'good', days=1)
    first = goals.power_check(good, data.save(snapshot))
    moved = deepcopy(snapshot)
    for bar in moved['symbols']['AAA']['bars']:
        if bar[0] > '2001-12-31':
            bar[1:5] = [x*1.3 for x in bar[1:5]]
    second = goals.power_check(good, data.save(moved))
    assert second['id'] != first['id']
    assert second['windows'] == first['windows'] and second['trades_closed'] == first['trades_closed']
    calendar = sum('2002-01-01' <= b[0] <= '2003-10-31' for b in snapshot['symbols']['AAA']['bars'])
    assert first['holdout_sessions'] == calendar > 0


def test_daily_skips_a_blocked_draft_goal_without_an_error(fresh, goal, snapshot, tmp_path, passing_null, monkeypatch, capsys):
    identity = data.save(snapshot)
    directory = goals_dir(tmp_path, fresh)  # G-test: draft, four-day trades at 20 bps, blocked by the gate
    other = goals.Goal.model_validate({**full(goal), 'id': 'G-other'})  # grandfathered: runs as usual
    (directory/'G-other.yaml').write_text(yaml.safe_dump(full(other)))
    first = forward.daily(directory, 1, identity)
    assert first['errors'] == []
    assert [s['goal'] for s in first['skipped']] == ['G-test'] and 'power check' in first['skipped'][0]['message']
    assert {t['goal'] for t in first['transitions']} == {'G-other'}  # the other goal went on regardless
    second = forward.daily(directory, 2, identity)  # in worker processes too
    assert second['errors'] == [] and [s['goal'] for s in second['skipped']] == ['G-test'] and second['transitions'] == []
    assert goals.current(fresh) == ('draft', 'open') and goals.current(other)[0] == 'paper_forward'
    assert len(power_checks(fresh)) == 1  # the same snapshot twice writes one record
    # And through the command line: exit 0, the skip is logged, nothing is reported as an error.
    monkeypatch.setattr(data, 'fetch', lambda symbols: snapshot)
    assert cli.main(['--goals-dir', str(directory), 'daily']) == 0
    err = capsys.readouterr().err
    assert 'G-test: skipped' in err and 'desk: G-test: power check' not in err
    # `desk goal run` keeps its nonzero exit for the same goal.
    assert cli.main(['--goals-dir', str(directory), 'goal', 'run', fresh.id]) == 1


def test_scorecard_follows_the_current_strategy_not_the_latest_check(fresh, snapshot, tmp_path):
    identity = data.save(snapshot)
    blocked, passing = fresh, variant(fresh, tmp_path, 'good', days=1)  # A fails the gate, B passes
    goals.power_check(blocked, identity)
    goals.power_check(passing, identity)  # the last check on the ledger is B's pass
    card = report.scorecard(goals_dir(tmp_path, blocked))['goals'][0]  # the goal is pointed at A
    assert card['power']['passed'] is False and card['flags'] == ['UNDERPOWERED']
    card = report.scorecard(goals_dir(tmp_path, passing))['goals'][0]  # pointed at B
    assert card['power']['passed'] is True and card['flags'] == []
    size = len(goals.ledger())
    assert goals.power_check(blocked, identity)['passed'] is False  # back to A: cached failure, no new record
    assert len(goals.ledger()) == size
    assert report.scorecard(goals_dir(tmp_path, blocked))['goals'][0]['flags'] == ['UNDERPOWERED']
    # Windows are part of "current": a goal whose windows changed has no check for them yet.
    moved = goals.Goal.model_validate({**full(passing), 'windows': {'in_sample': ['2000-01-03', '2001-12-31'], 'holdout': ['2002-01-01', '2003-10-30']}})
    card = report.scorecard(goals_dir(tmp_path, moved))['goals'][0]
    assert card['power']['check'] is None and card['flags'] == []



def test_scorecard_ignores_a_check_from_an_older_engine(fresh, snapshot, tmp_path, monkeypatch):
    identity = data.save(snapshot)
    passing = variant(fresh, tmp_path, 'good', days=1)
    goals.power_check(passing, identity)
    assert report.scorecard(goals_dir(tmp_path, passing))['goals'][0]['power']['passed'] is True
    monkeypatch.setattr(goals, 'engine_hash', lambda: 'f' * 64)  # engine code changed, goal not rechecked yet
    card = report.scorecard(goals_dir(tmp_path, passing))['goals'][0]
    assert card['power']['check'] is None and card['power']['passed'] is None


def test_iterate_is_not_a_way_around_the_gate(fresh, tmp_path):
    with pytest.raises(ValueError, match='power gate'):
        goals.iterate(fresh, variant(fresh, tmp_path, 'again', days=2).strategy)
    assert goals.current(fresh) == ('draft', 'open')


@pytest.mark.parametrize('edge', [0, -5])
def test_nonpositive_edge_loads_and_is_rejected_on_the_ledger(fresh, snapshot, tmp_path, capsys, edge):
    identity = data.save(snapshot)
    directory = tmp_path/'goals'
    directory.mkdir()
    (directory/'G-test.yaml').write_text(yaml.safe_dump({**full(fresh), 'claimed_edge_bps': edge}))
    [zero] = goals.load_all(directory)  # the normal loading path: the goal is a claim, not an invalid file
    assert zero.claimed_edge_bps == edge
    assert cli.main(['--goals-dir', str(directory), 'goal', 'run', zero.id]) == 1
    assert 'power check' in capsys.readouterr().err
    [check] = power_checks(zero)
    assert not check['passed'] and 'positive' in check['reason'] and check['claimed_edge_bps'] == edge
    assert check['trades_closed'] is None  # no dry run for an edge that can never pass
    assert all(check['windows'][w][k] is None for w in ('in_sample', 'holdout') for k in ('trades_expected', 'sd_bps', 'trades_needed', 'years'))
    assert cli.main(['--goals-dir', str(directory), 'goal', 'power', zero.id]) == 1  # the same record, nonzero for a gated goal
    assert len(power_checks(zero)) == 1
    assert [r['type'] for r in goals.history(zero.id)] == ['power_check']


def test_zero_trade_dry_run_records_nulls(fresh, snapshot, tmp_path):
    identity = data.save(snapshot)
    idle = variant(fresh, tmp_path, 'never', entry='close < 0')
    empty = goals.power_check(idle, identity)
    assert not empty['passed'] and empty['trades_closed'] == 0
    assert empty['windows']['in_sample']['sd_bps'] is None and empty['windows']['in_sample']['trades_needed'] is None


def test_grandfathered_goals_skip_the_gate_and_get_one_info_check(goal, snapshot, passing_null, tmp_path, capsys):
    identity = data.save(snapshot)
    assert goals.run_goal(goal, identity)['type'] == 'run'
    assert power_checks(goal) == []
    check = goals.power_check(goal, identity)
    assert check['informational'] is True
    size = len(goals.ledger())
    assert goals.power_check(goal, identity)['id'] == check['id'] and len(goals.ledger()) == size
    directory = goals_dir(tmp_path, goal)
    assert cli.main(['--goals-dir', str(directory), 'goal', 'power', goal.id]) == 0  # informational: exit 0 even if it failed
    assert json.loads(capsys.readouterr().out)['id'] == check['id']


def test_goal_power_cli_exits_nonzero_for_a_failing_gated_goal(fresh, snapshot, tmp_path, capsys):
    data.save(snapshot)
    assert cli.main(['--goals-dir', str(goals_dir(tmp_path, fresh)), 'goal', 'power', fresh.id]) == 1
    assert json.loads(capsys.readouterr().out)['passed'] is False


def test_the_live_goals_are_grandfathered():
    live = {g.id: g for g in goals.load_all()}
    for goal_id in ('G-002', 'G-003', 'G-004'):
        assert live[goal_id].grandfathered
    assert not live['G-005'].grandfathered
    assert all('grandfathered' not in goals.config(g) for g in live.values())


# --- the scorecard --------------------------------------------------------------------------------------------

def test_scorecard_without_a_check_is_null_and_unavailable(goal, fresh, tmp_path):
    for target, flags in ((fresh, []), (goal, ['UNDERPOWERED'])):
        card = report.scorecard(goals_dir(tmp_path, target))['goals'][0]
        assert card['claimed_edge_bps'] == 20 and card['flags'] == flags
        assert card['power']['check'] is None and card['power']['sd_bps'] is None and card['power']['passed'] is None
        assert all(v is None for w in card['power']['windows'].values() for v in w.values())
        assert report.markdown(report.scorecard(goals_dir(tmp_path, target))).count('unavailable') >= 2
    json.dumps(card, allow_nan=False)


def test_scorecard_reads_the_recorded_check(goal, fresh, snapshot, tmp_path, passing_null, capsys):
    identity = data.save(snapshot)
    directory = goals_dir(tmp_path, fresh)
    with pytest.raises(ValueError, match='power check'):
        goals.run_goal(fresh, identity)
    before = (state()/'ledger.jsonl').read_bytes()
    card = report.scorecard(directory)['goals'][0]
    [check] = power_checks(fresh)
    assert (state()/'ledger.jsonl').read_bytes() == before  # read-only
    assert card['flags'] == ['UNDERPOWERED'] and card['power']['passed'] is False
    assert card['power']['check'] == check['id'] and card['power']['sd_bps'] == check['windows']['in_sample']['sd_bps']
    for name in ('in_sample', 'holdout'):
        assert card['power']['windows'][name] == {k: check['windows'][name][k] for k in ('trades_needed', 'trades_expected', 'years', 'ok')}
    text = report.markdown(report.scorecard(directory))
    assert 'UNDERPOWERED' in text and 'unavailable' not in text and str(check['windows']['holdout']['trades_needed']) in text
    # A later passing check clears the flag; the displayed time-to-answer line is untouched.
    good = variant(fresh, tmp_path, 'good', days=1)
    goals.run_goal(good, identity)
    card = report.scorecard(directory)
    assert card['goals'][0]['flags'] == [] and card['goals'][0]['power']['passed'] is True
    assert 'Time to answer:' in report.markdown(card)
    assert cli.main(['scorecard', '--json', '--goals-dir', str(directory)]) == 0
    assert json.loads(capsys.readouterr().out)['goals'][0]['power']['passed'] is True
    # A grandfathered goal is flagged whatever its check says.
    # (A separate goal: G-test already holds a gated check with identical inputs, and the same inputs give the same record.)
    other = goals.Goal.model_validate({**full(goal), 'id': 'G-grand'})
    directory = goals_dir(tmp_path, other)  # G-grand.yaml sorts before G-test.yaml
    assert report.scorecard(directory)['goals'][0]['flags'] == ['UNDERPOWERED']
    informational = goals.power_check(other, identity)
    assert informational['informational']
    card = report.scorecard(directory)['goals'][0]
    assert card['id'] == 'G-grand' and card['flags'] == ['UNDERPOWERED'] and card['power']['check'] == informational['id']


def test_a_failure_is_not_rewritten_every_night_but_a_pass_is_rechecked(fresh, snapshot, tmp_path):
    first = data.save(snapshot)
    failed = goals.power_check(fresh, first)
    assert failed['passed'] is False
    later = deepcopy(snapshot)  # tonight's snapshot: one more session after the windows
    for raw in later['symbols'].values():
        day, *values = raw['bars'][-1]
        raw['bars'].append(['2099-01-02', *values])
    tonight = data.save(later)
    assert tonight != first
    size = len(goals.ledger())
    assert goals.power_check(fresh, tonight)['id'] == failed['id'] and len(goals.ledger()) == size
    passing = variant(fresh, tmp_path, 'good', days=1)
    assert goals.power_check(passing, first)['passed'] is True
    again = goals.power_check(passing, tonight)  # a pass on another snapshot does not stand in for this one
    assert again['passed'] is True and again['snapshot_id'] == tonight and len(goals.ledger()) == size + 2
