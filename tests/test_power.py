"""The simulated power gate: math, ledger transparency, enforcement on every trial, scorecard."""
from copy import deepcopy
import json
from pathlib import Path

import pytest
import yaml

from desk import cli, data, engine, evaluate, forward, goals, report, strategy
from desk.common import digest, state
from power_helpers import full, goal  # noqa: F401  (fixture: grandfathered goal; `fresh` is defined below)


@pytest.fixture(autouse=True)
def controls_passed():
    goals.record({'type': 'calibration', 'engine_hash': goals.engine_hash(), 'passed': True})


@pytest.fixture
def passing_null(monkeypatch):
    monkeypatch.setattr(evaluate, 'null', lambda *a, **kw: {'percentile': 1., 'reason': None, 'count': 800})


TIMED = {'r1': {'fn': 'ret', 'args': [1]}}


def variant(goal, tmp_path, name, days=None, entry=None, indicators=None, **changes):
    """The goal pointed at a copy of its strategy with other exits (or entry, indicators) and any goal fields changed."""
    content = yaml.safe_load(Path(goal.strategy).read_text())
    if days is not None:
        content['exits'] = {'max_days': days}
    if entry is not None:
        content['entry'] = entry
    if indicators is not None:
        content['indicators'] = indicators
    path = tmp_path/f'{name}.yaml'
    path.write_text(yaml.safe_dump(content))
    return goals.Goal.model_validate({**full(goal), 'strategy': str(path), **changes})


@pytest.fixture
def fresh(goal, tmp_path):
    """A gated goal with timing to test: in after a down day, out after 8 sessions. ~50 trades in-sample, too few to
    see 20 bps (about a third of the time); `days=1` makes ~165, which see it nearly always.
    (An always-in rule like the conftest's `close > 0` has nothing to time, so shifting it cannot test it.)"""
    timed = variant(goal, tmp_path, 'timed', days=8, entry='r1 < 0', indicators=TIMED)
    return goals.Goal.model_validate({**full(timed), 'grandfathered': False})


def power_checks(goal):
    return [r for r in goals.history(goal.id) if r['type'] == 'power_check']


def goals_dir(tmp_path, goal):
    directory = tmp_path/'goals'
    directory.mkdir(exist_ok=True)
    (directory/f'{goal.id}.yaml').write_text(yaml.safe_dump(full(goal)))
    return directory


# --- the math -----------------------------------------------------------------------------------------------

def book(snapshot, entry='r1 < 0', days=1):
    spec = strategy.Strategy.model_validate({'name': 'timed', 'universe': [{'symbol': 'AAA', 'reason': 'synthetic'}],
                                             'indicators': TIMED, 'entry': entry, 'exits': {'max_days': days}})
    panel = data.panel(snapshot, spec.symbols, '2000-01-03', '2001-12-31')
    return panel, engine.run(panel, spec, 5, 'cash').trades


def test_power_sees_what_a_sharp_schedule_can_and_refuses_a_blunt_one(snapshot):
    sharp = evaluate.power(*book(snapshot, days=1), 20, 2, 480, seed=1)
    blunt = evaluate.power(*book(snapshot, days=8), 20, 2, 480, seed=1)
    assert sharp['passed'] and sharp['reason'] is None
    assert all(w['ok'] and w['power'] >= .8 and w['smallest_edge_bps'] <= 20 for w in sharp['windows'].values())
    assert not blunt['passed'] and 'finds a 20 bps edge' in blunt['reason'] and 'smallest edge it finds' in blunt['reason']
    assert all(w['power'] < .8 and w['smallest_edge_bps'] > 20 for w in blunt['windows'].values())
    for result in (sharp, blunt):  # the bars, and the gate's own luck on each schedule stays within them
        inside, out = result['windows']['in_sample'], result['windows']['holdout']
        assert inside['alpha'] == pytest.approx(.025) and out['alpha'] == pytest.approx(.05)
        assert inside['false_pass'] <= inside['false_pass_allowed'] and out['false_pass'] <= out['false_pass_allowed']
        assert result['method'] == 'simulated_common_shift' and result['sims'] == evaluate.POWER_SIMS
    assert evaluate.power(*book(snapshot, days=1), 20, 2, 480, seed=1) == sharp  # seeded
    # A larger claim is easier to see: the same blunt schedule finds 300 bps.
    assert evaluate.power(*book(snapshot, days=8), 300, 2, 480, seed=1)['passed']


def test_holdout_expectation_and_the_thirty_trade_floor(snapshot):
    panel, trades = book(snapshot, 'r1 < -0.01', 8)
    sparse = evaluate.power(panel, trades, 1000, 2, 480, seed=1)
    assert len(trades) < 30 and not sparse['passed'] and 'minimum 30' in sparse['reason']
    assert sparse['windows']['in_sample']['trades'] == len(trades)
    assert sparse['windows']['holdout']['trades'] == pytest.approx(len(trades) * 480 / len(panel.dates))


def test_a_gate_that_passes_by_luck_too_often_is_refused(snapshot, monkeypatch):
    panel, trades = book(snapshot, days=1)
    honest = evaluate.power(panel, trades, 20, 2, 480, seed=1)
    real = evaluate.Book.shifted
    # Break the null: every shifted copy scores far below the traded book, so even no edge "passes".
    monkeypatch.setattr(evaluate.Book, 'shifted', lambda self, lo, hi, shifts: (lambda v: (v[0] - (len(shifts) > 1), v[1]))(real(self, lo, hi, shifts)))
    broken = evaluate.power(panel, trades, 20, 2, 480, seed=1)
    assert honest['passed'] and not broken['passed'] and 'by luck' in broken['reason']
    assert broken['windows']['in_sample']['false_pass'] == 1


@pytest.mark.parametrize('edge', [0, -5])
def test_a_power_result_that_was_never_computed(edge):
    gate = evaluate.rejected_power(edge, 10, 'claimed edge must be positive')
    assert not gate['passed'] and 'positive' in gate['reason']
    assert gate['windows']['in_sample']['alpha'] == pytest.approx(.005) and gate['windows']['holdout']['alpha'] == pytest.approx(.05)
    for window in gate['windows'].values():
        assert window['ok'] is False and all(window[k] is None for k in ('trades', 'power', 'smallest_edge_bps', 'false_pass'))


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
    assert inside['alpha'] == pytest.approx(.025) and holdout['alpha'] == pytest.approx(.05)
    assert inside['trades'] >= 30 and inside['power'] < .8 and not inside['ok'] and not holdout['ok']
    assert holdout['trades'] == pytest.approx(check['trades_in_sample'] * check['holdout_sessions'] / check['in_sample_sessions'])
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
        goals.run_goal(fresh, identity)  # eight-day trades: ~50 of them, a 20 bps edge found about a third of the time
    sharper = variant(fresh, tmp_path, 'one-day', days=1)  # one-day trades: ~165, found nearly always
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
    assert second['windows'] == first['windows'] and second['trades_in_sample'] == first['trades_in_sample']
    calendar = sum('2002-01-01' <= b[0] <= '2003-10-31' for b in snapshot['symbols']['AAA']['bars'])
    assert first['holdout_sessions'] == calendar > 0


def test_daily_skips_a_blocked_draft_goal_without_an_error(fresh, goal, snapshot, tmp_path, passing_null, monkeypatch, capsys):
    identity = data.save(snapshot)
    directory = goals_dir(tmp_path, fresh)  # G-test: draft, eight-day trades at 20 bps, blocked by the gate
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
    assert check['trades_in_sample'] is None  # no dry run for an edge that can never pass
    assert all(check['windows'][w][k] is None for w in ('in_sample', 'holdout') for k in ('trades', 'power', 'smallest_edge_bps', 'false_pass'))
    assert cli.main(['--goals-dir', str(directory), 'goal', 'power', zero.id]) == 1  # the same record, nonzero for a gated goal
    assert len(power_checks(zero)) == 1
    assert [r['type'] for r in goals.history(zero.id)] == ['power_check']


def test_zero_trade_dry_run_records_nulls(fresh, snapshot, tmp_path):
    identity = data.save(snapshot)
    idle = variant(fresh, tmp_path, 'never', entry='close < 0')
    empty = goals.power_check(idle, identity)
    assert not empty['passed'] and empty['trades_in_sample'] == 0 and 'no trades' in empty['reason']
    assert empty['windows']['in_sample']['power'] is None and empty['windows']['in_sample']['smallest_edge_bps'] is None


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


def test_only_closed_live_goals_are_grandfathered():
    live = {g.id: g for g in goals.load_all()}
    # G-003 failed at holdout and G-004 is closed; every goal that can still run a trial is power-checked.
    assert {g for g, goal in live.items() if goal.grandfathered} == {'G-003', 'G-004'}
    assert all(live[g].trial_budget == 3 for g in ('G-002', 'G-004', 'G-005', 'G-009'))
    assert all('grandfathered' not in goals.config(g) for g in live.values())


# --- the scorecard --------------------------------------------------------------------------------------------

def test_scorecard_without_a_check_is_null_and_unavailable(goal, fresh, tmp_path):
    for target, flags in ((fresh, []), (goal, ['UNDERPOWERED'])):
        card = report.scorecard(goals_dir(tmp_path, target))['goals'][0]
        assert card['claimed_edge_bps'] == 20 and card['flags'] == flags
        assert card['power']['check'] is None and card['power']['smallest_edge_bps'] is None and card['power']['passed'] is None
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
    assert card['power']['check'] == check['id']
    assert card['power']['smallest_edge_bps'] == max(check['windows'][w]['smallest_edge_bps'] for w in ('in_sample', 'holdout'))
    for name in ('in_sample', 'holdout'):
        assert card['power']['windows'][name] == {k: check['windows'][name][k] for k in ('trades', 'power', 'smallest_edge_bps', 'false_pass', 'ok')}
    text = report.markdown(report.scorecard(directory))
    assert 'UNDERPOWERED' in text and 'unavailable' not in text and str(check['windows']['holdout']['power']) in text
    # A later passing check clears the flag.
    good = variant(fresh, tmp_path, 'good', days=1)
    goals.run_goal(good, identity)
    card = report.scorecard(directory)
    assert card['goals'][0]['flags'] == [] and card['goals'][0]['power']['passed'] is True
    assert 'Time to answer:' not in report.markdown(card)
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


def test_a_trial_budget_may_shrink_but_never_grow(goal, spec):
    first = {'type': 'run', 'stage': 'in_sample', 'strategy': spec.model_dump(), 'goal_config': goals.config(goal)}  # budget 2
    goals.validate_fixed(goals.Goal.model_validate({**full(goal), 'trial_budget': 1}), [first])
    with pytest.raises(ValueError, match='trial_budget is frozen'):
        goals.validate_fixed(goals.Goal.model_validate({**full(goal), 'trial_budget': 3}), [first])


def test_the_reference_is_declared_frozen_and_part_of_the_power_key(goal, spec):
    # Cash is what every run before the field meant, so it stays out of goal_config and old configs are unchanged.
    assert goal.measured_against == 'cash' and 'measured_against' not in goals.config(goal)
    peers = goals.Goal.model_validate({**full(goal), 'measured_against': 'peers'})
    assert goals.config(peers)['measured_against'] == 'peers'
    first = {'type': 'run', 'stage': 'in_sample', 'strategy': spec.model_dump(), 'goal_config': goals.config(goal)}
    goals.validate_fixed(goal, [first])  # an old record without the field reads as cash
    with pytest.raises(ValueError, match='measured_against is frozen'):
        goals.validate_fixed(peers, [first])
    with pytest.raises(ValueError, match='measured_against is frozen'):
        goals.validate_fixed(goal, [{**first, 'goal_config': goals.config(peers)}])
    # A pass measured against one reference never authorizes a run measured against the other.
    assert goals.power_key(goal, spec, 'snap') != goals.power_key(peers, spec, 'snap')


def test_live_goals_declare_the_reference_their_claim_needs():
    live = {g.id: g for g in goals.load_all()}
    assert {g: live[g].measured_against for g in ('G-002', 'G-005', 'G-009')} == {'G-002': 'cash', 'G-005': 'peers', 'G-009': 'cash'}


def test_every_new_trial_is_power_checked_not_only_the_first(fresh, snapshot, tmp_path, monkeypatch):
    monkeypatch.setattr(evaluate, 'null', lambda *a, **kw: {'percentile': .1, 'reason': None, 'count': 800})  # trials miss
    identity = data.save(snapshot)
    budget = goals.Goal.model_validate({**full(variant(fresh, tmp_path, 'sharp', days=1)), 'trial_budget': 3})
    assert goals.run_goal(budget, identity)['status'] == 'failed_trial'  # trial 1: powered, ran, missed
    blunt = variant(fresh, tmp_path, 'blunt', days=8).strategy
    with pytest.raises(goals.PowerGateRejected, match='finds a 20 bps edge'):
        goals.iterate(budget, blunt)  # an unanswerable version is refused before it is registered
    assert [r['type'] for r in goals.history(budget.id)][-1] == 'power_check' and goals.current(budget) == ('in_sample', 'failed_trial')
    # A version registered without a check (an older desk) is still refused before its run spends a trial.
    goals.record({'type': 'iterate', 'goal': budget.id, 'strategy_path': blunt, 'strategy_id': strategy.load(Path(blunt)).id})
    with pytest.raises(goals.PowerGateRejected, match='power check'):
        goals.run_goal(budget, identity)
    assert len(goals.trials(goals.history(budget.id))) == 1
    # A powered version iterates and runs as trial 2.
    goals.iterate(budget, variant(fresh, tmp_path, 'sharp-two', days=1, entry='r1 < 0.0001').strategy)
    assert goals.run_goal(budget, identity)['trial'] == 2
