"""Goal validation, a hash-chained ledger, and deterministic stage runs."""
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import subprocess
from typing import Literal

import numpy as np
import pandas as pd
from pydantic import Field, model_validator
import yaml

from . import data, evaluate, strategy
from .common import ROOT, append, canonical, digest, lock, state


class Windows(strategy.Strict):
    in_sample: tuple[date, date]
    holdout: tuple[date, date]

    @model_validator(mode='after')
    def ordered(self):
        if not self.in_sample[0] <= self.in_sample[1] < self.holdout[0] <= self.holdout[1]:
            raise ValueError('windows must be ordered, disjoint and nonempty')
        return self


class Goal(strategy.Strict):
    id: str = Field(pattern=r'^G-[A-Za-z0-9_-]+$')
    title: str = Field(min_length=1)
    hypothesis: str = Field(min_length=1)
    strategy: str = Field(min_length=1)
    claimed_edge_bps: float = Field(gt=0)
    idle: Literal['cash', 'benchmark'] = 'benchmark'
    cost_bps: float = Field(default=5, ge=5, lt=10000)
    windows: Windows
    trial_budget: int = Field(ge=1, le=20)
    giveup: float = Field(default=0, ge=0)
    dd_ratio: float = Field(default=1.1, gt=0)
    sibling: str | None = Field(default=None, pattern=r'^G-[A-Za-z0-9_-]+$')

    @model_validator(mode='after')
    def no_self_sibling(self):
        if self.sibling == self.id:
            raise ValueError('goal cannot be its own sibling')
        return self


def load_all(directory=None, errors=None):
    directory = Path(directory or ROOT/'goals')
    if not directory.is_dir():
        raise ValueError(f'goals directory does not exist: {directory}')
    goals = []
    for path in sorted(directory.glob('*.yaml')):
        try:
            goals.append(Goal.model_validate(yaml.safe_load(path.read_text())))
        except Exception as exc:
            if errors is None:
                raise
            errors.append({'goal': path.stem, 'message': str(exc), 'code': 1})
    duplicates = {g.id for g in goals if sum(peer.id == g.id for peer in goals) > 1}
    if duplicates:
        if errors is None:
            raise ValueError(f'duplicate goal id: {sorted(duplicates)}')
        errors.extend({'goal': g, 'message': 'duplicate goal id', 'code': 1} for g in sorted(duplicates))
        goals = [g for g in goals if g.id not in duplicates]
    return goals


def config(goal):
    return goal.model_dump(mode='json')


def engine_hash():
    h = hashlib.sha256()
    for path in sorted((ROOT/'desk').glob('*.py')):
        h.update(path.name.encode() + b'\0' + path.read_bytes() + b'\0')
    h.update(canonical({'numpy': np.__version__, 'pandas': pd.__version__}))
    return h.hexdigest()


def ledger(_locked=False):
    if not _locked:
        with lock('ledger'):
            return ledger(True)
    path = state() / 'ledger.jsonl'
    previous, records = '0'*64, []
    if not path.exists():
        return records
    content = path.read_bytes()
    if content and not content.endswith(b'\n'):
        raise ValueError('ledger tamper or corruption: incomplete last line')
    for n, line in enumerate(content.splitlines(), 1):
        try:
            record = json.loads(line)
            if record['prev'] != previous or canonical(record) != line or record['sha256'] != digest({k: v for k, v in record.items() if k != 'sha256'}):
                raise ValueError('chain mismatch')
            records.append(record)
            previous = hashlib.sha256(line).hexdigest()
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError(f'ledger tamper or corruption at line {n}: {exc}') from exc
    return records


def record(payload):
    with lock('ledger'):
        records = ledger(True)
        if payload.get('id'):
            existing = next((r['payload'] for r in records if r['payload'].get('id') == payload['id']), None)
            if existing is not None:
                if canonical(existing) != canonical(payload):
                    raise ValueError('run id collision: payload differs')
                return existing
        sha = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=ROOT, capture_output=True, text=True, check=False).stdout.strip() or None
        previous = digest(records[-1]) if records else '0'*64
        line = {'prev': previous, 'payload': payload, 'created_at': datetime.now(timezone.utc).isoformat(), 'git_sha': sha}
        append(state()/'ledger.jsonl', {**line, 'sha256': digest(line)})
    return payload


def history(goal_id):
    return [r['payload'] for r in ledger() if r['payload'].get('goal') == goal_id]


def validate_fixed(goal, records):
    first = next((r for r in records if r['type'] == 'run'), None)
    if first:
        original = first['goal_config']
        for key in ('trial_budget', 'windows', 'cost_bps', 'idle', 'claimed_edge_bps', 'giveup', 'dd_ratio', 'sibling'):
            if original[key] != config(goal)[key]:
                raise ValueError(f'{goal.id}: {key} is frozen after the first run')


def trials(records):
    return {r['strategy_id'] for r in records if r['type'] == 'run' and r['stage'] == 'in_sample'}


def holdouts(records):
    return {r['strategy_id'] for r in records if r['type'] == 'run' and r['stage'] == 'holdout'}


def selected(goal, records):
    active = [r for r in records if r['type'] != 'retire']
    last = active[-1] if active else {}
    if last.get('type') in ('run', 'reuse') and (last.get('forward_start') or last.get('stage') == 'holdout' or last.get('next_stage') == 'holdout'):
        return strategy.Strategy.model_validate(last['strategy'])
    path = next((r['strategy_path'] for r in reversed(records) if r['type'] == 'iterate'), goal.strategy)
    return strategy.load(ROOT/path)


def current(goal, records=None):
    records = history(goal.id) if records is None else records
    if not records:
        return 'draft', 'open'
    last = records[-1]
    if last['type'] == 'retire':
        return 'retired', 'retired'
    if last['type'] == 'iterate':
        return 'in_sample', 'open'
    return last['next_stage'], last['status']


def iterate(goal, path):
    with lock(goal.id):
        records = history(goal.id)
        validate_fixed(goal, records)
        stage, status = current(goal, records)
        if stage in ('paper_forward', 'passed', 'edge_only', 'retired'):
            raise ValueError(f'{goal.id}: strategy is frozen at {stage}')
        if len(trials(records)) >= goal.trial_budget:
            raise ValueError(f'{goal.id}: trial budget spent')
        spec = strategy.load(ROOT/path)
        record({'type': 'iterate', 'goal': goal.id, 'strategy_path': str(path), 'strategy_id': spec.id})


def retire(goal, reason):
    if not reason.strip():
        raise ValueError('retirement requires a reason')
    with lock(goal.id):
        record({'type': 'retire', 'goal': goal.id, 'reason': reason})


def key_for(goal, stage, spec, snapshot, forward_start=None):
    return {'goal': goal.id, 'goal_config_hash': digest(config(goal)), 'stage': stage,
            'strategy_id': spec.id, 'snapshot_id': snapshot, 'engine_hash': engine_hash(), 'forward_start': forward_start}


def compute(goal, spec, snapshot_id, stage, forward_start=None, reference=None, sibling=None):
    key = key_for(goal, stage, spec, snapshot_id, forward_start)
    seed = int(digest(key)[:16], 16)
    snapshot = data.load(snapshot_id)
    start, end = (forward_start, data.last_date(snapshot, spec.symbols+['SPY'])) if stage == 'paper_forward' else getattr(goal.windows, stage)
    panel = data.panel(snapshot, spec.symbols, str(start), str(end))
    assessment = evaluate.assess(panel, spec, goal, stage, seed, reference, sibling)
    # A forward run records its baseline and sibling inputs for exact replay.
    return {'type': 'run', 'id': 'R-'+digest(key)[:12], 'goal': goal.id, 'key': key,
            'goal_config': config(goal), 'stage': stage, 'strategy_id': spec.id, 'strategy': spec.model_dump(),
            'snapshot_id': snapshot_id, 'engine_hash': key['engine_hash'], 'seed': seed,
            'forward_start': forward_start, 'reference': reference, 'sibling_reference': sibling, **assessment}


def finish(payload, goal, records):
    versions = list(dict.fromkeys(r['strategy_id'] for r in records if r['type'] == 'run' and r['stage'] == 'in_sample'))
    if payload['strategy_id'] not in versions:
        versions.append(payload['strategy_id'])
    payload['trial'] = versions.index(payload['strategy_id']) + 1
    stage = payload['stage']
    passes = all(r['passed'] for r in payload['gates'] if r['decides'])
    if stage == 'in_sample':
        used = trials(records) | {payload['strategy_id']}
        next_stage, status = ('holdout', 'open') if passes else ('in_sample', 'failed_trial') if len(used) < goal.trial_budget else ('failed', 'failed')
    elif stage == 'holdout':
        next_stage, status = ('paper_forward', 'open') if passes else ('failed', 'failed')
        if passes:
            # The actual next exchange session is discovered from the next snapshot.
            last = data.last_date(data.load(payload['snapshot_id']), strategy.Strategy.model_validate(payload['strategy']).symbols + ['SPY'])
            payload['forward_start'] = (date.fromisoformat(last)+timedelta(days=1)).isoformat()
    else:
        killed = any(not r['passed'] for r in payload['gates'] if r['name'] in ('kill_switch', 'signal_drift'))
        mature = payload['sessions'] >= 60 and payload['metrics']['trades'] >= 30
        if killed or (mature and not passes):
            next_stage, status = 'failed', 'failed'
        elif passes:
            holdout = next(r for r in reversed(records) if r['type'] == 'run' and r['stage'] == 'holdout' and r['strategy_id'] == payload['strategy_id'])
            success = all(r['passed'] for r in holdout['bars'] if r['decides'])
            next_stage = status = 'passed' if success else 'edge_only'
        else:
            next_stage, status = 'paper_forward', 'open'
    payload.update(next_stage=next_stage, status=status)
    return payload


def calibrate(snapshot_id):
    """Run the controls on every symbol's shared history and record them for this engine."""
    snapshot = data.load(snapshot_id)
    symbols = sorted(set(snapshot['symbols']) - {'^IRX'})
    first = max(snapshot['symbols'][s]['bars'][0][0] for s in symbols)
    result = evaluate.calibrate(data.panel(snapshot, symbols, first, data.last_date(snapshot)))
    return record({'type': 'calibration', 'snapshot_id': snapshot_id, 'engine_hash': engine_hash(), **result})


def calibrated():
    return any(r['payload']['type'] == 'calibration' and r['payload']['engine_hash'] == engine_hash() for r in ledger())


def run_goal(goal, snapshot_id=None, _locked=False):
    if not _locked:
        with lock(goal.id):
            return run_goal(goal, snapshot_id, True)
    records = history(goal.id)
    validate_fixed(goal, records)
    calibrations = [r['payload'] for r in ledger() if r['payload']['type'] == 'calibration' and r['payload']['engine_hash'] == engine_hash()]
    if not calibrations or not calibrations[-1]['passed']:
        raise ValueError('controls have not passed on this engine; run desk calibrate (no verdict counts until they do)')
    stage, status = current(goal, records)
    if stage == 'retired':
        raise ValueError(f'{goal.id}: retired')
    spec = selected(goal, records)
    if stage in ('failed', 'passed', 'edge_only'):
        stage = next(r['stage'] for r in reversed(records) if r['type'] in ('run', 'reuse'))
    if stage == 'draft':
        stage = 'in_sample'
    if stage == 'in_sample' and spec.id not in trials(records) and len(trials(records)) >= goal.trial_budget:
        raise ValueError(f'{goal.id}: trial budget spent')
    if stage == 'holdout' and spec.id not in holdouts(records) and len(holdouts(records)) >= 3:
        raise ValueError(f'{goal.id}: holdout look budget spent (3)')
    snapshot_id = snapshot_id or data.latest()
    previous = next((r for r in reversed(records) if r['type'] in ('run', 'reuse')), None)
    forward_start = previous.get('forward_start') if stage == 'paper_forward' else None
    if stage == 'paper_forward' and previous['stage'] == 'holdout':
        raw = data.load(snapshot_id)['symbols']
        sessions = set.intersection(*[{b[0] for b in raw[s]['bars']} for s in spec.symbols+['SPY']])
        future = sorted(d for d in sessions if d >= forward_start)
        if not future:
            raise data.DataMissing('no new session after forward start')
        forward_start = future[0]
    key = key_for(goal, stage, spec, snapshot_id, forward_start)
    existing = next((r for r in records if r.get('key') == key), None)
    if existing:
        if stage == 'paper_forward':
            from .forward import check_book
            check_book(existing)
        if records[-1].get('id', records[-1].get('run_id')) != existing['id']:
            record({'type': 'reuse', 'goal': goal.id, 'run_id': existing['id'],
                    **{k: existing[k] for k in ('stage', 'next_stage', 'status', 'strategy', 'strategy_id', 'forward_start')}})
        return existing
    if status in ('failed', 'passed', 'edge_only') and stage == 'paper_forward':
        raise ValueError(f'{goal.id}: forward verdict is final; replay the run or iterate a new trial')
    reference = next(({'excess_mean': r['excess_mean'], 'excess_sd': r['excess_sd']} for r in reversed(records) if r['type'] == 'run' and r['stage'] == 'in_sample' and r['strategy_id'] == spec.id), None)
    sibling = next((r['payload'] for r in reversed(ledger()) if r['payload'].get('goal') == goal.sibling and r['payload'].get('stage') == stage), None) if goal.sibling else None
    if sibling and sibling['type'] == 'reuse':
        sibling = next(r['payload'] for r in ledger() if r['payload'].get('id') == sibling['run_id'])
    sibling = {'gates': sibling['gates'], 'bars': sibling['bars']} if sibling else None
    payload = compute(goal, spec, snapshot_id, stage, forward_start, reference, sibling)
    if stage == 'paper_forward':
        from .forward import check_book
        check_book(payload)
    return record(finish(payload, goal, records))


def replay(run_id):
    runs = [r['payload'] for r in ledger() if r['payload'].get('id') == run_id]
    if not runs:
        raise ValueError(f'unknown run {run_id}')
    saved = runs[0]
    if saved['engine_hash'] != engine_hash():
        raise ValueError('engine hash differs; replay requires the original desk code and numpy/pandas versions')
    goal = Goal.model_validate(saved['goal_config'])
    spec = strategy.Strategy.model_validate(saved['strategy'])
    payload = compute(goal, spec, saved['snapshot_id'], saved['stage'], saved['key']['forward_start'], saved['reference'], saved['sibling_reference'])
    records = history(goal.id)
    prior = records[:next(i for i, r in enumerate(records) if r.get('id') == run_id)]
    payload = finish(payload, goal, prior)
    if canonical(payload) != canonical(saved):
        raise ValueError(f'replay payload mismatch: {run_id}')
    return run_id
