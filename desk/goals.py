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

from . import data, engine, evaluate, strategy
from .common import ROOT, append, canonical, digest, lock, state


class PowerGateRejected(ValueError):
    """A draft goal that the power gate blocks. Expected, and on the ledger: `desk daily` skips it rather than failing."""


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
    claimed_edge_bps: float  # a claim: zero and negative values load, and the power gate rejects and records them
    # What each trade is measured against, declared from the claim and frozen with it (evaluate.Book): cash for claims
    # about when to hold (market timing included), peers for claims about which fund. Runs before 2026-12-30 had none
    # and are read as cash: the matched null they used compared timing inside each fund.
    measured_against: Literal['cash', 'peers'] = 'cash'
    # The bars the goal is tested on, frozen with it: daily snapshots, or minute manifests (desk minute backfill) on a
    # fixed 390-slot session grid. Minute goals run in the research lane only; the daily timer skips them.
    bar_freq: Literal['daily', 'minute'] = 'daily'
    idle: Literal['cash', 'benchmark'] = 'benchmark'
    cost_bps: float = Field(default=5, ge=5, lt=10000)
    windows: Windows
    trial_budget: int = Field(ge=1, le=20)
    giveup: float = Field(default=0, ge=0)
    dd_ratio: float = Field(default=1.1, gt=0)
    sibling: str | None = Field(default=None, pattern=r'^G-[A-Za-z0-9_-]+$')
    # Adopted before the power gate existed: skips the draft gate, is flagged UNDERPOWERED. Not part of config().
    grandfathered: bool = False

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
    # `grandfathered` stays out so goal_config, run keys and old replays are unchanged by its arrival. So does
    # `measured_against` when it is cash, which is what every run before it meant; only peers is written. Likewise
    # `bar_freq` when daily.
    exclude = ({'grandfathered'} | ({'measured_against'} if goal.measured_against == 'cash' else set())
               | ({'bar_freq'} if goal.bar_freq == 'daily' else set()))
    return goal.model_dump(mode='json', exclude=exclude)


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
        implied = {'measured_against': 'cash', 'bar_freq': 'daily'}  # what config() leaves out
        for key in ('trial_budget', 'windows', 'cost_bps', 'idle', 'claimed_edge_bps', 'giveup', 'dd_ratio', 'sibling', 'measured_against', 'bar_freq'):
            # A budget may shrink: trials already spent were tested at a stricter bar, so the family's lucky-pass
            # chance (the sum of the bars' alphas) stays under 5%. It may never grow.
            now, then = config(goal).get(key, implied.get(key)), original.get(key, implied.get(key))
            if key == 'trial_budget' and now < then:
                continue
            if then != now:
                raise ValueError(f'{goal.id}: {key} is frozen after the first run')


def trials(records):
    return {r['strategy_id'] for r in records if r['type'] == 'run' and r['stage'] == 'in_sample'}


def holdouts(records):
    return {r['strategy_id'] for r in records if r['type'] == 'run' and r['stage'] == 'holdout'}


def selected(goal, records):
    active = [r for r in records if r['type'] not in ('retire', 'power_check')]
    last = active[-1] if active else {}
    if last.get('type') in ('run', 'reuse') and (last.get('forward_start') or last.get('stage') == 'holdout' or last.get('next_stage') == 'holdout'):
        return strategy.Strategy.model_validate(last['strategy'])
    path = next((r['strategy_path'] for r in reversed(records) if r['type'] == 'iterate'), goal.strategy)
    return strategy.load(ROOT/path)


def current(goal, records=None):
    records = history(goal.id) if records is None else records
    records = [r for r in records if r['type'] != 'power_check']  # a check is not a lifecycle event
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
        if not goal.grandfathered and not any(r['type'] == 'run' for r in records):
            raise ValueError(f'{goal.id}: draft goals pass the power gate (desk goal run) before they iterate')
        spec = strategy.load(ROOT/path)
        if not goal.grandfathered:  # a version that cannot detect the claimed edge is refused before it is registered
            _require_power(goal, spec, data.latest_for(goal.bar_freq), records)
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
    if data.freq(snapshot) != goal.bar_freq:
        raise ValueError(f'{goal.id}: a {goal.bar_freq} goal cannot run on {data.freq(snapshot)} snapshot {snapshot_id}')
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
    """Run the controls on every symbol's shared history and record them for this engine. A minute manifest runs the
    minute controls, and its record says freq 'minute' (a daily record has no freq)."""
    snapshot = data.load(snapshot_id)
    symbols = sorted(set(snapshot['symbols']) - {'^IRX'})
    if data.freq(snapshot) == 'minute':
        first = max(min(snapshot['symbols'][s]['days']) for s in symbols)
    else:
        first = max(snapshot['symbols'][s]['bars'][0][0] for s in symbols)
    result = evaluate.calibrate(data.panel(snapshot, symbols, first, data.last_date(snapshot)))
    return record({'type': 'calibration', 'snapshot_id': snapshot_id, 'engine_hash': engine_hash(), **result})


def calibrations(bar_freq='daily'):
    """This engine's calibration records at one bar frequency, oldest first."""
    return [r['payload'] for r in ledger() if r['payload']['type'] == 'calibration' and r['payload']['engine_hash'] == engine_hash()
            and r['payload'].get('freq', 'daily') == bar_freq]


def calibrated():
    return bool(calibrations('daily'))


def power_key(goal, spec, snapshot_id):
    """A recorded pass qualifies only a run with the same goal, strategy, snapshot, engine, claimed edge and budget."""
    return {'goal': goal.id, 'strategy_id': spec.id, 'snapshot_id': snapshot_id, 'engine_hash': engine_hash(),
            'claimed_edge_bps': goal.claimed_edge_bps, 'trial_budget': goal.trial_budget, 'measured_against': goal.measured_against,
            'goal_windows': config(goal)['windows'],  # the dry run and holdout projection depend on them
            **({'bar_freq': goal.bar_freq} if goal.bar_freq != 'daily' else {})}


def dry_run(goal, spec, snapshot_id):
    """In-sample dry run as assess() does it (cash book). Prices after the in-sample window are cut away before the
    panel is built; the holdout contributes only its session count, from the snapshot's calendar."""
    snapshot = data.load(snapshot_id)
    if data.freq(snapshot) != goal.bar_freq:
        raise ValueError(f'{goal.id}: a {goal.bar_freq} goal cannot run on {data.freq(snapshot)} snapshot {snapshot_id}')
    first, last = (str(d) for d in goal.windows.in_sample)
    try:
        if goal.bar_freq == 'minute':
            from . import minute
            cut = minute.cut(snapshot, {*spec.symbols, 'SPY'}, last)
        else:
            cut = {'symbols': {s: {k: [x for x in snapshot['symbols'][s][k] if x[0] <= last] for k in ('bars', 'dividends', 'splits')}
                               for s in {*spec.symbols, 'SPY', '^IRX'}}}
        days = data.sessions(snapshot, [*spec.symbols, 'SPY'])
    except KeyError as exc:
        raise data.DataMissing(f'snapshot lacks symbol {exc}') from exc
    panel = data.panel(cut, spec.symbols, first, last)
    low, high = (str(d) for d in goal.windows.holdout)
    return panel, engine.run(panel, spec, goal.cost_bps, 'cash').trades, sum(low <= d <= high for d in days)


def _power_check(goal, spec, snapshot_id):
    key = power_key(goal, spec, snapshot_id)
    check_id = 'P-' + digest(key)[:12]
    existing = next((r for r in history(goal.id) if r['type'] == 'power_check' and r['id'] == check_id), None)
    if existing:  # same inputs, same answer: one record per attempt
        return existing
    # A failure stands across nightly snapshots: the dry run reads only the fixed in-sample window and the holdout's
    # session count, so a new day of bars cannot change it. Reuse it instead of writing the same failure every night.
    # A pass is never reused across snapshots: a run still needs a check on its own snapshot.
    same = {k: v for k, v in key.items() if k != 'snapshot_id'}
    failed = next((r for r in reversed(history(goal.id)) if r['type'] == 'power_check' and not r['passed']
                   and {k: r.get(k) for k in same} == same), None)
    if failed:
        return failed
    # A nonpositive edge is rejected before any computation, the dry run included.
    if goal.claimed_edge_bps <= 0:
        counts = dict.fromkeys(('trades_in_sample', 'in_sample_sessions', 'holdout_sessions'))
        gate = evaluate.rejected_power(goal.claimed_edge_bps, goal.trial_budget, f'claimed edge must be positive (got {goal.claimed_edge_bps} bps)')
    else:
        panel, trades, holdout_sessions = dry_run(goal, spec, snapshot_id)
        counts = {'trades_in_sample': len(trades), 'in_sample_sessions': panel.sessions, 'holdout_sessions': holdout_sessions}
        # Seeded without the snapshot: the same in-sample prices give the same answer night after night.
        seed = int(digest({k: v for k, v in key.items() if k != 'snapshot_id'})[:16], 16)
        gate = (evaluate.power(panel, trades, goal.claimed_edge_bps, goal.trial_budget, holdout_sessions, seed, against=goal.measured_against)
                if trades else evaluate.rejected_power(goal.claimed_edge_bps, goal.trial_budget, 'the dry run made no trades'))
    return record({'type': 'power_check', 'id': check_id, **key, 'informational': goal.grandfathered, **counts, **gate})


def power_check(goal, snapshot_id=None):
    """Record (once per distinct inputs) the power check of the goal's selected strategy. Informational for grandfathered goals."""
    with lock(goal.id):
        return _power_check(goal, selected(goal, history(goal.id)), snapshot_id or data.latest_for(goal.bar_freq))


def _require_power(goal, spec, snapshot_id, records):
    lowered = [r['claimed_edge_bps'] for r in records if r['type'] == 'power_check' and not r['passed'] and r['claimed_edge_bps'] < goal.claimed_edge_bps]
    if lowered:
        raise PowerGateRejected(f'{goal.id}: claimed_edge_bps {goal.claimed_edge_bps} was raised after a failed power check at {min(lowered)}; '
                         'run a new check at the same edge or stay in draft')
    check = _power_check(goal, spec, snapshot_id)
    if not check['passed']:
        raise PowerGateRejected(f"{goal.id}: power check {check['id']} failed: {check['reason']}; windows {canonical(check['windows']).decode()}")


def run_goal(goal, snapshot_id=None, _locked=False):
    if not _locked:
        with lock(goal.id):
            return run_goal(goal, snapshot_id, True)
    records = history(goal.id)
    validate_fixed(goal, records)
    passed = calibrations(goal.bar_freq)
    if not passed or not passed[-1]['passed']:
        which, command = ('minute ', 'desk calibrate --minute') if goal.bar_freq == 'minute' else ('', 'desk calibrate')
        raise ValueError(f'{which}controls have not passed on this engine; run {command} (no verdict counts until they do)')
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
    snapshot_id = snapshot_id or data.latest_for(goal.bar_freq)
    if not goal.grandfathered and stage == 'in_sample' and spec.id not in trials(records):
        _require_power(goal, spec, snapshot_id, records)  # every new trial, not only the first
    previous = next((r for r in reversed(records) if r['type'] in ('run', 'reuse')), None)
    forward_start = previous.get('forward_start') if stage == 'paper_forward' else None
    if stage == 'paper_forward' and previous['stage'] == 'holdout':
        sessions = data.sessions(data.load(snapshot_id), spec.symbols+['SPY'])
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
        last = [r for r in records if r['type'] != 'power_check'][-1]
        if last.get('id', last.get('run_id')) != existing['id']:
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
