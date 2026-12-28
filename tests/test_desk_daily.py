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
