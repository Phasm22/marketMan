"""deploy/desk-daily: recalibrate after an engine change, fail loudly when the controls fail."""
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import subprocess

import pytest

SCRIPT = Path(__file__).resolve().parents[1]/'deploy/desk-daily'


@pytest.fixture
def runner():
    loader = importlib.machinery.SourceFileLoader('desk_daily', str(SCRIPT))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader('desk_daily', loader))
    loader.exec_module(module)
    return module


def card(last, engine='new', valid=None):
    valid = bool(last and last.get('engine_hash') == engine and last['passed']) if valid is None else valid
    return {'engine_hash': engine, 'last_calibration': last, 'verdicts_valid': valid}


@pytest.mark.parametrize('last, expected', [
    (None, True),
    ({'engine_hash': 'old', 'passed': True}, True),
    ({'engine_hash': 'new', 'passed': True}, False),
    ({'engine_hash': 'new', 'passed': False}, True),
    ({'passed': True}, True),
])
def test_needs_calibration(runner, last, expected):
    assert runner.needs_calibration(card(last)) is expected


def fake(runner, monkeypatch, cards, calibration=(0, {'passed': True}), daily=(0, {'transitions': [], 'errors': []})):
    calls, pushes, cards = [], [], list(cards)

    def desk(*args):
        calls.append(args[0])
        if args[0] == 'daily':
            code, out = daily
        elif args[0] == 'calibrate':
            code, out = calibration
        else:
            code, out = 0, cards.pop(0)
        return subprocess.CompletedProcess(args, code, json.dumps(out) if out is not None else '', 'desk: boom' if code else '')
    monkeypatch.setattr(runner, 'desk', desk)
    monkeypatch.setattr(runner, 'publish', lambda c: 'https://views/x/')
    monkeypatch.setattr(runner, 'notify', lambda title, message, url: pushes.append((title, message)))
    return calls, pushes


def test_engine_change_recalibrates_before_publishing(runner, monkeypatch):
    old, new = {'engine_hash': 'old', 'passed': True}, {'engine_hash': 'new', 'passed': True}
    calls, pushes = fake(runner, monkeypatch, [card(old), card(new)])
    assert runner.main() == 0
    assert calls == ['daily', 'scorecard', 'calibrate', 'scorecard']
    assert pushes == []


def test_current_calibration_is_not_rerun(runner, monkeypatch):
    calls, pushes = fake(runner, monkeypatch, [card({'engine_hash': 'new', 'passed': True})])
    assert runner.main() == 0
    assert calls == ['daily', 'scorecard']
    assert pushes == []


@pytest.mark.parametrize('calibration', [(1, {'passed': False, 'no_edge_pass_rate': .2, 'planted_pass_rate': .5}), (1, None)])
def test_failed_calibration_exits_non_zero_and_pushes(runner, monkeypatch, calibration):
    old = {'engine_hash': 'old', 'passed': True}
    failed = {'engine_hash': 'new', 'passed': False}
    calls, pushes = fake(runner, monkeypatch, [card(old), card(failed)], calibration=calibration)
    assert runner.main() == 1
    assert calls[-2:] == ['calibrate', 'scorecard']
    assert len(pushes) == 1 and pushes[0][0] == 'Paper desk error' and 'calibration failed' in pushes[0][1]


def test_passed_flag_but_invalid_scorecard_still_fails(runner, monkeypatch):
    calls, pushes = fake(runner, monkeypatch, [card(None), card(None, valid=False)])
    assert runner.main() == 1
    assert pushes and 'verdicts invalid' in pushes[0][1]


def test_calibration_and_desk_errors_share_one_push(runner, monkeypatch):
    daily = (1, {'transitions': [], 'errors': [{'goal': 'G-1', 'message': 'broke', 'code': 1}]})
    calls, pushes = fake(runner, monkeypatch, [card(None), card(None)], calibration=(1, {'passed': False}), daily=daily)
    assert runner.main() == 1
    assert len(pushes) == 1 and 'G-1: broke' in pushes[0][1] and 'controls:' in pushes[0][1]


def test_regime_rows_survive_a_filter_that_leaves_one_side_empty(runner):
    side = lambda n, bps: {'trades': n, 'mean_bps': bps}
    both = {'trades': 3, 'trending': side(1, 50.), 'sideways': side(2, -20.), 'p_value': .0004, 'rank_correlation': .11}
    only = {'trades': 3, 'trending': side(3, 44.), 'sideways': side(0, None), 'p_value': .016, 'rank_correlation': .086}
    none = {'trades': 0, 'trending': side(0, None), 'sideways': side(0, None), 'p_value': None, 'rank_correlation': None}
    assert [v for _, v in runner.regime({'regime': both})] == [
        '1 trades, +50 bps a trade vs random', '2 trades, -20 bps a trade vs random', 'rank correlation +0.11, p < 0.001 (never decides)']
    assert [v for _, v in runner.regime({'regime': only})] == [
        '3 trades, +44 bps a trade vs random', 'no trades', 'rank correlation +0.09, p = 0.016 (never decides)']
    assert runner.regime({'regime': none}) == runner.regime({}) == []


def test_the_card_says_what_a_test_can_see(runner):
    card = lambda passed, smallest: {'claimed_edge_bps': 60, 'power': {'check': 'P-1', 'passed': passed, 'smallest_edge_bps': smallest}}
    assert runner.reach(card(True, 60.)) == ' Smallest edge its test can catch: about 60 bps a trade (claims 60).'
    assert runner.reach(card(False, 130.)).endswith('(claims 60). Too blunt to answer that claim.')
    assert 'nothing up to 1,000' in runner.reach(card(False, None))
    assert runner.reach({'claimed_edge_bps': 60, 'power': {'check': None}}) == ''
    assert runner.reach({**card(False, 130.), 'measured_against': 'cash'}).startswith(' Measured against cash: tests when to hold')
    assert runner.reach({'claimed_edge_bps': 60, 'measured_against': 'peers', 'power': {'check': None}}).startswith(' Measured against the other funds')
