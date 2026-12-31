from copy import deepcopy
import json
from pathlib import Path

import numpy as np
import pytest
import yaml
from pydantic import ValidationError

from desk import cli, data, evaluate, forward, goals, report, strategy
from desk.common import canonical, digest, state
from conftest import synthetic
from power_helpers import full, goal  # noqa: F401  (goal: grandfathered override of the conftest fixture)


@pytest.fixture(autouse=True)
def controls_passed():
    goals.record({'type': 'calibration', 'engine_hash': goals.engine_hash(), 'passed': True})


def test_no_verdict_before_the_controls_ran(goal, snapshot, tmp_path, monkeypatch):
    monkeypatch.setenv('DESK_STATE', str(tmp_path/'fresh'))
    with pytest.raises(ValueError, match='controls have not passed'):
        goals.run_goal(goal, data.save(snapshot))


@pytest.fixture
def passing_null(monkeypatch):
    monkeypatch.setattr(evaluate, 'null', lambda *args, **kwargs: {'percentile': 1., 'reason': None, 'count': 800})


def write_goal(directory, goal):
    directory.mkdir(exist_ok=True)
    (directory/f'{goal.id}.yaml').write_text(yaml.safe_dump(full(goal)))


def change_strategy(goal, name):
    path = Path(goal.strategy).with_name(name+'.yaml')
    content = yaml.safe_load(Path(goal.strategy).read_text())
    content['name'] = name
    path.write_text(yaml.safe_dump(content))
    return str(path)


def test_ledger_chain_tamper_and_truncation():
    goals.record({'type': 'event', 'value': 1})
    goals.record({'type': 'event', 'value': 2})
    assert len(goals.ledger()) == 3  # the controls, then two events
    path = state()/'ledger.jsonl'
    original = path.read_bytes()
    altered = original.replace(b'"value":1', b'"value":9')
    path.write_bytes(altered)
    with pytest.raises(ValueError, match='tamper'):
        goals.ledger()
    path.write_bytes(original[:-1])
    with pytest.raises(ValueError, match='incomplete'):
        goals.ledger()


def test_strict_goal_schema(goal):
    for values in ({'stage': 'holdout'}, {'status': 'passed'}, {'cost_bps': 4}, {'trial_budget': 21}):
        with pytest.raises(ValidationError):
            goals.Goal.model_validate({**full(goal), **values})


def test_budget_failed_trial_and_fixed_fields(goal, snapshot, monkeypatch):
    monkeypatch.setattr(evaluate, 'null', lambda *a, **kw: {'percentile': .1, 'reason': None, 'count': 800})
    identity = data.save(snapshot)
    first = goals.run_goal(goal, identity)
    assert first['status'] == 'failed_trial'
    assert goals.current(goal) == ('in_sample', 'failed_trial')
    assert goals.run_goal(goal, identity)['id'] == first['id']
    revised = deepcopy(snapshot)
    revised['symbols']['AAA']['bars'][5][4] += .01
    assert goals.run_goal(goal, data.save(revised))['id'] != first['id']
    assert len(goals.trials(goals.history(goal.id))) == 1
    for field, value in [('trial_budget', 3), ('cost_bps', 10), ('idle', 'benchmark'), ('claimed_edge_bps', 25)]:
        changed = goals.Goal.model_validate({**full(goal), field: value})
        with pytest.raises(ValueError, match='frozen'):
            goals.run_goal(changed, identity)
    goals.iterate(goal, change_strategy(goal, 'second'))
    second = goals.run_goal(goal, identity)
    assert second['status'] == 'failed'
    assert len(goals.trials(goals.history(goal.id))) == 2
    with pytest.raises(ValueError, match='budget spent'):
        goals.iterate(goal, change_strategy(goal, 'third'))


def test_holdout_look_cap_and_frozen_strategy(goal, snapshot, monkeypatch, passing_null):
    goal = goals.Goal.model_validate({**full(goal), 'trial_budget': 10})
    identity = data.save(snapshot)
    for i in range(3):
        if i:
            goals.iterate(goal, change_strategy(goal, f'v{i}'))
        first = goals.run_goal(goal, identity)
        assert first['stage'] == 'in_sample'
        # Pass in-sample, fail holdout, so iteration remains possible.
        monkeypatch.setattr(evaluate, 'null', lambda *a, **kw: {'percentile': .1, 'count': 4000, 'reason': None})
        second = goals.run_goal(goal, identity)
        assert second['stage'] == 'holdout'
        assert second['strategy_id'] == first['strategy_id']
        assert second['status'] == 'failed'
        revised = deepcopy(snapshot)
        revised['symbols']['AAA']['bars'][550][4] += .01
        again = goals.run_goal(goal, data.save(revised))
        assert again['stage'] == 'holdout'
        assert len(goals.holdouts(goals.history(goal.id))) == i+1
        monkeypatch.setattr(evaluate, 'null', lambda *a, **kw: {'percentile': 1., 'count': 4000, 'reason': None})
    goals.iterate(goal, change_strategy(goal, 'v4'))
    goals.run_goal(goal, identity)
    with pytest.raises(ValueError, match='holdout look budget'):
        goals.run_goal(goal, identity)


def test_snapshot_replay_exact_and_engine_refusal(goal, snapshot, passing_null, monkeypatch):
    first = goals.run_goal(goal, data.save(snapshot))
    assert goals.replay(first['id']) == first['id']
    monkeypatch.setattr(goals, 'engine_hash', lambda: 'different')
    with pytest.raises(ValueError, match='engine hash differs'):
        goals.replay(first['id'])


def test_replay_payload_tamper_even_with_valid_chain(goal, snapshot, passing_null):
    first = goals.run_goal(goal, data.save(snapshot))
    path = state()/'ledger.jsonl'
    controls, line = path.read_bytes().splitlines()
    record = json.loads(line)
    record['payload']['metrics']['total'] += .01
    record['sha256'] = digest({k: v for k, v in record.items() if k != 'sha256'})
    path.write_bytes(controls+b'\n'+canonical(record)+b'\n')
    with pytest.raises(ValueError, match='payload mismatch'):
        goals.replay(first['id'])


def test_daily_idempotent_and_new_goals_start(goal, snapshot, tmp_path, passing_null, capsys):
    directory = tmp_path/'goals'
    write_goal(directory, goal)
    identity = data.save(snapshot)
    first = forward.daily(directory, snapshot_id=identity)
    assert not first['errors']
    assert [(t['from'], t['to']) for t in first['transitions']] == [('draft', 'holdout'), ('holdout', 'paper_forward')]
    assert goals.current(goal)[0] == 'paper_forward'
    ledger = (state()/'ledger.jsonl').read_bytes()
    second = forward.daily(directory, snapshot_id=identity)
    assert not second['errors'] and not second['transitions']
    assert (state()/'ledger.jsonl').read_bytes() == ledger
    assert 'no new session' in capsys.readouterr().err
    records = goals.history(goal.id)
    assert records[-1]['forward_start'] > data.last_date(snapshot)
    # The on-disk YAML cannot alter the frozen forward rule.
    path = Path(goal.strategy)
    path.write_text('invalid: yes')
    assert goals.selected(goal, records).id == records[-1]['strategy_id']
    with pytest.raises(ValueError, match='frozen'):
        goals.iterate(goal, 'missing.yaml')


def test_forward_book_and_split_aware_drift(tmp_path):
    snapshot = synthetic(T=100)
    identity = data.save(snapshot)
    dates = [r[0] for r in snapshot['symbols']['AAA']['bars']]
    price = snapshot['symbols']['AAA']['bars'][10][1]
    payload = {'goal': 'G-test', 'snapshot_id': identity,
               'trades': [{'symbol': 'AAA', 'entry_date': dates[10], 'exit_date': None, 'entry_raw': price, 'exit_raw': None}]}
    assert forward.check_book(payload) == 1
    assert forward.check_book(payload) == 0
    split = deepcopy(snapshot)
    split['symbols']['AAA']['splits'] = [[dates[20], 2.]]
    payload['snapshot_id'] = data.save(split)
    payload['trades'][0]['entry_raw'] = price/2
    assert forward.check_book(payload) == 0
    payload['trades'][0]['entry_raw'] *= 1.002
    with pytest.raises(ValueError, match='signal drift'):
        forward.check_book(payload)
    payload['trades'] = []
    with pytest.raises(ValueError, match='disappeared'):
        forward.check_book(payload)


def test_forward_sessions_book_replay(goal, passing_null, tmp_path):
    snapshot = synthetic(T=1100)
    short = deepcopy(snapshot)
    for symbol in short['symbols']:
        short['symbols'][symbol]['bars'] = short['symbols'][symbol]['bars'][:1000]
    directory = tmp_path/'goals'
    write_goal(directory, goal)
    forward.daily(directory, snapshot_id=data.save(short))
    newer = data.save(snapshot)
    result = forward.daily(directory, snapshot_id=newer)
    assert not result['errors'], result
    records = goals.history(goal.id)
    assert records[-1]['stage'] == 'paper_forward'
    assert records[-1]['sessions'] == 100
    book = (state()/'books'/f'{goal.id}.jsonl').read_bytes()
    assert book
    assert goals.replay(records[-1]['id']) == records[-1]['id']
    forward.daily(directory, snapshot_id=newer)
    assert (state()/'books'/f'{goal.id}.jsonl').read_bytes() == book
    revised = deepcopy(snapshot)
    for bar in revised['symbols']['AAA']['bars'][1000:]:
        bar[1:5] = [x*1.01 for x in bar[1:5]]
    failed = forward.daily(directory, snapshot_id=data.save(revised))
    assert failed['errors'] and 'signal drift' in failed['errors'][0]['message']


def test_refused_evenings_cost_nothing(goal, passing_null, tmp_path, monkeypatch):
    """A run that missed ten sessions ends with the same book and numbers as one that saw every day."""
    full = synthetic(T=1020)
    def upto(n):
        cut = deepcopy(full)
        for symbol in cut['symbols'].values():
            symbol['bars'] = symbol['bars'][:n]
        return cut
    write_goal(tmp_path/'goals', goal)
    ends = []
    for name, days in (('every', [1000, *range(1001, 1021)]), ('gaps', [1000, 1003, 1013, 1020])):
        monkeypatch.setenv('DESK_STATE', str(tmp_path/name))
        goals.record({'type': 'calibration', 'engine_hash': goals.engine_hash(), 'passed': True})
        for n in days:
            assert not forward.daily(tmp_path/'goals', snapshot_id=data.save(upto(n)))['errors']
        last = goals.history(goal.id)[-1]
        ends.append(((state()/'books'/f'{goal.id}.jsonl').read_bytes(), last['id'], canonical(last)))
    assert ends[0] == ends[1]


def test_kill_switch_floor(panel, spec, goal):
    # With a near-flat SPY, a 4% drawdown survives; 6% does not.
    small = deepcopy(panel)
    dates = small.dates
    for frame in (small.frames['AAA'], small.spy):
        for col in ('open', 'high', 'low', 'close', 'raw_open', 'raw_close'):
            frame.loc[:, col] = 100.
    small.frames = {'AAA': small.frames['AAA']}
    spec = spec.model_copy(update={'exits': strategy.Exits(max_days=5000)})
    for drawdown, expected in ((.04, True), (.06, False)):
        small.frames['AAA'].loc[dates[2]:, 'close'] = 100*(1-drawdown)
        result = evaluate.assess(small, spec, goal, 'paper_forward', 4, {'excess_mean': 0, 'excess_sd': .01})
        gate = next(r for r in result['gates'] if r['name'] == 'kill_switch')
        assert gate['passed'] is expected
        assert gate['value'] is (not expected)


def test_hindsight_cannot_pass_question_two(panel, goal, spec, passing_null):
    panel.frames = {'AAA': panel.frames['AAA']}
    spec = spec.model_copy(update={'universe': [strategy.Symbol(symbol='AAA', reason='chosen today', hindsight=True)]})
    result = evaluate.assess(panel, spec, goal, 'holdout', 3)
    assert not next(b for b in result['bars'] if b['name'] == 'universe_honesty')['passed']
    assert all(not b['decides'] for b in result['bars'] if b['name'] in ('win_rate', 'payoff', 'exposure_matched_hold'))


def test_parallel_equals_serial(goal, snapshot, tmp_path, monkeypatch):
    directory = tmp_path/'goals'
    write_goal(directory, goal)
    other = goals.Goal.model_validate({**full(goal), 'id': 'G-other'})
    write_goal(directory, other)
    results = []
    for jobs in (1, 2):
        monkeypatch.setenv('DESK_STATE', str(tmp_path/f'state-{jobs}'))
        identity = data.save(snapshot)
        summary = forward.daily(directory, jobs, identity)
        assert not summary['errors']
        results.append((summary, [r['payload'] for r in goals.ledger()]))
    assert canonical(results[0][0]) == canonical(results[1][0])
    a, b = [sorted(records, key=lambda r: r['id']) for _, records in [(s, [r for r in rs if r['type'] == 'run']) for s, rs in results]]
    assert canonical(a) == canonical(b)


def test_one_goal_error_does_not_stop_others(goal, snapshot, tmp_path, monkeypatch):
    directory = tmp_path/'goals'
    write_goal(directory, goal)
    write_goal(directory, goals.Goal.model_validate({**full(goal), 'id': 'G-other'}))
    original = goals.run_goal
    def fail_one(g, *a, **kw):
        if g.id == goal.id:
            raise ValueError('synthetic goal error')
        return original(g, *a, **kw)
    monkeypatch.setattr(goals, 'run_goal', fail_one)
    summary = forward.daily(directory, snapshot_id=data.save(snapshot))
    assert len(summary['errors']) == 1
    assert goals.history('G-other')


def test_scorecard_and_cli(goal, snapshot, tmp_path, passing_null, capsys):
    directory = tmp_path/'goals'
    write_goal(directory, goal)
    identity = data.save(snapshot)
    first = goals.run_goal(goal, identity)
    card = report.scorecard(directory)
    assert card['goals'][0]['trials'] == {'used': 1, 'budget': 2}
    assert len(card['goals'][0]['runs']['in_sample']['equity']) <= 200
    assert card['expected_lucky_passes'] == .025
    assert first['id'] in report.markdown(card)
    assert cli.main(['scorecard', '--json', '--goals-dir', str(directory)]) == 0
    assert json.loads(capsys.readouterr().out)['goals'][0]['id'] == goal.id
    assert cli.main(['replay', first['id']]) == 0
    assert json.loads(capsys.readouterr().out)['exact']
    assert cli.main(['--goals-dir', str(directory), 'goal', 'retire', goal.id, '--reason', 'done']) == 0
    assert goals.current(goal) == ('retired', 'retired')


def test_missing_data_exit_3(monkeypatch, capsys, tmp_path):
    def unavailable(*a, **kw):
        raise data.DataMissing('synthetic missing completed bar')
    monkeypatch.setattr(data, 'fetch', unavailable)
    assert cli.main(['--goals-dir', str(tmp_path), 'snapshot', 'take']) == 3
    assert 'missing completed bar' in capsys.readouterr().err
    assert cli.main(['--goals-dir', str(tmp_path), 'daily']) == 3
    assert 'missing completed bar' in capsys.readouterr().err


def test_snapshot_take_extra_symbols_only_add(goal, tmp_path, monkeypatch, capsys):
    directory = tmp_path/'goals'
    write_goal(directory, goal)
    requested = []
    def fake(symbols):
        requested.append(set(symbols))
        return synthetic(T=50, symbols=tuple(sorted(set(symbols))))
    monkeypatch.setattr(data, 'fetch', fake)
    assert cli.main(['--goals-dir', str(directory), 'snapshot', 'take']) == 0
    assert cli.main(['--goals-dir', str(directory), 'snapshot', 'take', '--symbols', 'XLU', 'EWJ', 'AAA']) == 0
    assert requested == [{'SPY', 'AAA'}, {'SPY', 'AAA', 'XLU', 'EWJ'}]
    identity = json.loads(capsys.readouterr().out.splitlines()[-1])['snapshot']
    assert {'XLU', 'EWJ', 'AAA', 'SPY'} <= set(data.load(identity)['symbols'])
    assert not any(r['payload'].get('type') == 'run' for r in goals.ledger())
    with pytest.raises(SystemExit):
        cli.main(['snapshot', 'take', '--symbols'])
    assert cli.main(['--goals-dir', str(directory), 'snapshot', 'take', '--symbols', 'bad symbol']) == 1
    assert len(requested) == 2


def test_last_ledger_line_is_checked():
    goals.record({'type': 'event', 'value': 1})
    path = state()/'ledger.jsonl'
    path.write_bytes(path.read_bytes().replace(b'"value":1', b'"value":2'))
    with pytest.raises(ValueError, match='tamper'):
        goals.ledger()


def test_failed_calibration_blocks_verdicts(goal, snapshot, passing_null):
    identity = data.save(snapshot)
    goals.record({'type': 'calibration', 'engine_hash': goals.engine_hash(), 'passed': False})
    with pytest.raises(ValueError, match='controls have not passed'):
        goals.run_goal(goal, identity)
    goals.record({'type': 'calibration', 'engine_hash': goals.engine_hash(), 'passed': True})
    assert goals.run_goal(goal, identity)['type'] == 'run'


def test_invalid_goal_is_isolated(goal, snapshot, tmp_path, passing_null):
    directory = tmp_path/'goals'
    write_goal(directory, goal)
    (directory/'G-broken.yaml').write_text('id: G-broken\nunknown: true')
    summary = forward.daily(directory, snapshot_id=data.save(snapshot))
    assert len(summary['errors']) == 1
    assert summary['errors'][0]['goal'] == 'G-broken'
    assert goals.current(goal)[0] == 'paper_forward'


def test_invalid_strategy_is_isolated(goal, snapshot, tmp_path, passing_null):
    directory = tmp_path/'goals'
    write_goal(directory, goal)
    broken = goals.Goal.model_validate({**full(goal), 'id': 'G-broken', 'strategy': 'nonexistent.yaml'})
    write_goal(directory, broken)
    summary = forward.daily(directory, snapshot_id=data.save(snapshot))
    assert len(summary['errors']) == 1
    assert summary['errors'][0]['goal'] == 'G-broken'
    assert goals.current(goal)[0] == 'paper_forward'


def test_sibling_dependencies_equal_in_processes(goal, snapshot, tmp_path, monkeypatch):
    directory = tmp_path/'goals'
    # The child sorts before its parent to exercise dependency scheduling.
    parent = goals.Goal.model_validate({**full(goal), 'id': 'G-Zparent'})
    child = goals.Goal.model_validate({**full(goal), 'id': 'G-Achild', 'sibling': parent.id})
    write_goal(directory, child)
    write_goal(directory, parent)
    outputs = []
    for jobs in (1, 2):
        monkeypatch.setenv('DESK_STATE', str(tmp_path/f'sibling-{jobs}'))
        summary = forward.daily(directory, jobs, data.save(snapshot))
        assert not summary['errors']
        records = goals.history(child.id)
        assert records[-1]['sibling_reference']
        outputs.append([r['payload'] for r in goals.ledger()])
    assert canonical(outputs[0]) == canonical(outputs[1])


@pytest.mark.parametrize('bars_pass, expected', [(True, 'passed'), (False, 'edge_only')])
def test_forward_final_uses_holdout_bars(goal, bars_pass, expected):
    records = [{'type': 'run', 'stage': 'holdout', 'strategy_id': 'S-test',
                'bars': [evaluate.row('cagr', 1, 2, bars_pass), evaluate.row('win_rate', .1, None, False, False)]}]
    payload = {'stage': 'paper_forward', 'strategy_id': 'S-test', 'sessions': 60,
               'metrics': {'trades': 30}, 'gates': [evaluate.row('closed_trades', 30, 30, True)]}
    final = goals.finish(payload, goal, records)
    assert final['status'] == final['next_stage'] == expected


def test_forward_minimums_and_kill_are_independent(goal):
    payload = {'stage': 'paper_forward', 'strategy_id': 'S-test', 'sessions': 2, 'metrics': {'trades': 0},
               'gates': [evaluate.row('sessions', 2, 60, False), evaluate.row('kill_switch', True, False, False)]}
    assert goals.finish(payload, goal, [])['status'] == 'failed'
    payload['gates'][1] = evaluate.row('kill_switch', False, False, True)
    assert goals.finish(payload, goal, [])['status'] == 'open'


def test_daily_missing_fetch_has_json_summary(monkeypatch, tmp_path, capsys):
    def missing(*args, **kwargs):
        raise data.DataMissing('offline')
    monkeypatch.setattr(data, 'fetch', missing)
    assert cli.main(['daily', '--goals-dir', str(tmp_path)]) == 3
    output = capsys.readouterr()
    summary = json.loads(output.out)
    assert summary == {'snapshot': None, 'session': None, 'goals': 0, 'transitions': [], 'errors': [{'goal': None, 'code': 3, 'message': 'offline'}], 'skipped': []}
    assert 'offline' in output.err


def test_reusing_strategy_does_not_spend_a_trial_or_loop(goal, snapshot, monkeypatch):
    monkeypatch.setattr(evaluate, 'null', lambda *a, **kw: {'percentile': .1, 'count': 800, 'reason': None})
    goal = goals.Goal.model_validate({**full(goal), 'trial_budget': 3})
    identity = data.save(snapshot)
    original = goals.run_goal(goal, identity)
    goals.iterate(goal, change_strategy(goal, 'another'))
    goals.run_goal(goal, identity)
    goals.iterate(goal, goal.strategy)
    reused = goals.run_goal(goal, identity)
    assert reused['id'] == original['id']
    assert goals.current(goal) == ('in_sample', 'failed_trial')
    assert len(goals.trials(goals.history(goal.id))) == 2
    assert goals.replay(original['id']) == original['id']


def test_forward_first_session_is_resolved_from_data(goal, passing_null):
    full = synthetic(T=1100)
    # The 1000th bar lands on a Friday; forward's first available session is Monday.
    short = deepcopy(full)
    for symbol in short['symbols']:
        short['symbols'][symbol]['bars'] = short['symbols'][symbol]['bars'][:1000]
    identity = data.save(short)
    goals.run_goal(goal, identity)
    goals.run_goal(goal, identity)
    next_run = goals.run_goal(goal, data.save(full))
    first_session = full['symbols']['SPY']['bars'][1000][0]
    assert next_run['forward_start'] == next_run['key']['forward_start'] == first_session
    assert next_run['equity'][0]['date'] == first_session


def test_book_keeps_trials_separate(snapshot):
    identity = data.save(snapshot)
    bars = snapshot['symbols']['AAA']['bars']
    def payload(version, day):
        return {'goal': 'G-test', 'snapshot_id': identity, 'strategy_id': version, 'forward_start': bars[0][0],
                'trades': [{'symbol': 'AAA', 'entry_date': bars[day][0], 'exit_date': None, 'entry_raw': bars[day][1], 'exit_raw': None}]}
    assert forward.check_book(payload('S-first', 5)) == 1
    assert forward.check_book(payload('S-second', 10)) == 1
    assert forward.check_book(payload('S-first', 5)) == 0
    assert len((state()/'books'/'G-test.jsonl').read_text().splitlines()) == 2
