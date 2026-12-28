import json

import pytest
import yaml

from desk import data, evaluate, goals
from desk.common import state
from power_helpers import full, goal  # noqa: F401  (goal: grandfathered override of the conftest fixture)
from quant import seat


@pytest.fixture(autouse=True)
def controls_passed():
    goals.record({'type': 'calibration', 'engine_hash': goals.engine_hash(), 'passed': True})


@pytest.fixture
def setup(goal, snapshot, tmp_path, monkeypatch):
    directory = tmp_path/'goals'
    directory.mkdir()
    (directory/f'{goal.id}.yaml').write_text(yaml.safe_dump(full(goal)))
    monkeypatch.setattr(seat, 'settings', lambda _: {'universe': ['AAA', 'BBB'], 'model': 'fake', 'attempts': 2})
    data.save(snapshot)
    return goal, directory


def null(monkeypatch, percentile):
    monkeypatch.setattr(evaluate, 'null', lambda *a, **kw: {'percentile': percentile, 'reason': None, 'count': 800})


def reply(entry, symbol='AAA'):
    return json.dumps({'rationale': f'try {entry}', 'strategy': {
        'name': entry, 'universe': [{'symbol': symbol, 'reason': 'synthetic'}],
        'indicators': {'s5': {'fn': 'sma', 'args': [5]}}, 'entry': entry, 'exits': {'max_days': 3}}})


def scripted(*texts):
    texts, calls = list(texts), []
    def runner(model, system, user):
        calls.append(user)
        return texts.pop(0), {'model': model, 'cost_usd': 0}
    runner.calls = calls
    return runner


def no_model(*_):
    raise AssertionError('the model must not be called')


def test_draft_runs_seed_then_proposals_until_budget(setup, monkeypatch):
    goal, directory = setup
    null(monkeypatch, .1)
    sent, stopped = [], []
    notifier, done = (lambda t, m: sent.append(t)), (lambda: stopped.append(1))
    assert seat.step(goal.id, no_model, notifier, done, directory) == 0
    assert goals.current(goal) == ('in_sample', 'failed_trial')
    runner = scripted(reply('close > s5'))
    assert seat.step(goal.id, runner, notifier, done, directory) == 0
    records = goals.history(goal.id)
    assert len(goals.trials(records)) == 2 and records[-1]['type'] == 'run'
    assert [r['type'] for r in records].count('iterate') == 1
    assert sent == ['Desk G-test trial 1/2: missed', 'Desk G-test trial 2/2: missed, budget spent']
    assert stopped == [1] and (state()/'quant'/goal.id/'finished').exists()
    assert seat.step(goal.id, no_model, notifier, done, directory) == 4


def test_brief_withholds_holdout_numbers(setup, monkeypatch):
    goal, directory = setup
    null(monkeypatch, 1.)
    goals.run_goal(goal)
    null(monkeypatch, .1)
    holdout = goals.run_goal(goal)
    assert holdout['stage'] == 'holdout' and holdout['status'] == 'failed'
    text = seat.brief(goal, seat.settings(goal.id), goals.history(goal.id))
    assert holdout['id'] not in text and 'numbers withheld' in text
    assert all(t['run'] != holdout['id'] for t in seat.trials(goal, goals.history(goal.id)))
    # A failed holdout with trials and looks left is not the end: the seat proposes again.
    assert not seat.over(goal, 'failed', goals.history(goal.id))


def test_in_sample_pass_goes_straight_to_holdout(setup, monkeypatch):
    goal, directory = setup
    null(monkeypatch, 1.)
    sent = []
    assert seat.step(goal.id, no_model, lambda t, m: sent.append((t, m)), lambda: None, directory) == 0
    stages = [r['stage'] for r in goals.history(goal.id) if r['type'] == 'run']
    assert stages == ['in_sample', 'holdout']
    assert 'holdout' in sent[0][1] and 'in-sample' in sent[0][1]


def test_refused_proposals_are_retried_then_fail(setup, monkeypatch):
    goal, directory = setup
    null(monkeypatch, .1)
    seat.step(goal.id, no_model, lambda *a: None, lambda: None, directory)
    records = goals.history(goal.id)
    seed = goals.selected(goal, records).model_dump()
    duplicate = json.dumps({'rationale': 'same again', 'strategy': seed})
    runner = scripted('not json', reply('close > s5', symbol='ZZZ'))
    with pytest.raises(RuntimeError, match='2 proposals refused'):
        seat.propose(goal, seat.settings(goal.id), records, runner)
    assert 'refused: reply was not one JSON object' in runner.calls[1]
    with pytest.raises(RuntimeError, match='identical to an earlier trial'):
        seat.propose(goal, seat.settings(goal.id), records, scripted(duplicate, duplicate))
    path, spec, rationale = seat.propose(goal, seat.settings(goal.id), records, scripted('nope', reply('close > s5')))
    assert path.exists() and rationale == 'try close > s5'
    lines = [json.loads(l) for l in (state()/'quant'/'calls.jsonl').read_text().splitlines()]
    assert [l['ok'] for l in lines] == [False, False, False, False, False, True]
    assert {l['why'] for l in lines if not l['ok']} == {'schema'}


def test_transport_failure_is_an_error(setup, monkeypatch):
    goal, directory = setup
    def broken(*_):
        raise RuntimeError('claude exited 1')
    with pytest.raises(RuntimeError, match='quant call failed'):
        seat.propose(goal, seat.settings(goal.id), [], broken)


def test_quant_is_outside_the_engine_hash(monkeypatch):
    before = goals.engine_hash()
    monkeypatch.setattr(seat, 'CALL_TIMEOUT', 1)
    assert goals.engine_hash() == before
    assert not list((goals.ROOT/'desk').glob('*quant*'))
