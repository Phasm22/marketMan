"""One quant step for a goal: propose, validate, iterate, run, report.

Exit codes: 0 work done, 1 error (bad proposals, model failure, desk refusal), 4 nothing to do (goal already
finished and reported). The model sees in-sample results only; holdout and forward runs never enter the brief.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

import yaml

from desk import data, goals, strategy
from desk.common import ROOT, append, state

HERE = Path(__file__).resolve().parent
BASE = 'https://palindrome.taile4907b.ts.net:8445'
TERMINAL = ('passed', 'edge_only', 'retired', 'paper_forward')  # 'failed' is terminal only when trials or looks are spent
HOLDOUT_LOOKS = 3
KEEP = ('total', 'cagr', 'sharpe', 'max_drawdown', 'exposure', 'trades', 'win_rate', 'payoff', 'expectancy_bps')
CALL_TIMEOUT = 300


class Refused(ValueError):
    """A proposal the desk must not accept; the message goes back to the model."""


def settings(goal_id):
    table = yaml.safe_load((HERE/'config.yaml').read_text())['goals']
    if goal_id not in table:
        raise ValueError(f'{goal_id} is not a quant goal (quant/config.yaml)')
    return table[goal_id]


def workdir(goal_id):
    path = state()/'quant'/goal_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def prompt():
    text = (HERE/'PROMPT.md').read_text()
    return text, hashlib.sha256(text.encode()).hexdigest()[:12]


def round_(value):
    return round(value, 4) if isinstance(value, float) else value


def trials(goal, records):
    """Every in-sample trial, latest run per version, with the rationale the seat gave for it."""
    latest = {}
    for r in records:
        if r['type'] == 'run' and r['stage'] == 'in_sample':
            latest[r['strategy_id']] = r
    out = []
    for sid, r in sorted(latest.items(), key=lambda item: item[1]['trial']):
        note = workdir(goal.id)/f'{sid}.json'
        rows = [{k: round_(g[k]) for k in ('name', 'value', 'required', 'passed')} for g in r['gates'] + r['bars']]
        looked = sid in goals.holdouts(records)
        out.append({'trial': r['trial'], 'run': r['id'], 'strategy_id': sid, 'strategy': r['strategy'],
                    'holdout': 'failed (numbers withheld)' if looked else 'not tested',
                    'rationale': json.loads(note.read_text())['rationale'] if note.exists() else None,
                    'metrics': {k: round_(r['metrics'].get(k)) for k in KEEP},
                    'gates': rows, 'verdict': 'cleared in-sample' if r['next_stage'] != 'in_sample' and r['status'] != 'failed' else 'missed'})
    return out


def brief(goal, cfg, records, error=None):
    used = len(goals.trials(records))
    body = {'goal': {'id': goal.id, 'title': goal.title, 'hypothesis': goal.hypothesis,
                     'trial_budget': goal.trial_budget, 'trials_used': used, 'this_is_trial': used + 1,
                     'required_in_sample_percentile': 1 - .05/goal.trial_budget},
            'allowed_universe': cfg['universe'],
            'tried_elsewhere': 'RSI(2) < 10 above SMA(200), exit above SMA(5) or after 10 days, on SPY and QQQ (goal '
                               'G-002) beat 90.7% of random clones in-sample and missed 99.5%.',
            'earlier_trials': trials(goal, records)}
    text = 'Brief:\n' + json.dumps(body, indent=1)
    if error:
        text += f'\n\nYour previous attempt in this run was refused: {error}\nReturn a corrected JSON object.'
    return text


def claude():
    """The claude CLI: $DESK_QUANT_CLAUDE, PATH, else the newest nvm install (systemd units have no nvm PATH)."""
    found = os.environ.get('DESK_QUANT_CLAUDE') or shutil.which('claude')
    if not found:
        installs = sorted(Path.home().glob('.nvm/versions/node/*/bin/claude'),
                          key=lambda p: [int(x) for x in re.findall(r'\d+', p.parent.parent.name)])
        found = str(installs[-1]) if installs else None
    if not found:
        raise RuntimeError('claude CLI not found (set DESK_QUANT_CLAUDE or PATH)')
    return found


def ask(model, system, user):
    """Cloud call, no tools, no MCP, no settings, nothing saved. Returns (text, meta)."""
    exe = claude()
    env = {k: v for k, v in os.environ.items() if k != 'ANTHROPIC_API_KEY'}  # subscription auth, never a metered key
    env['PATH'] = f"{Path(exe).parent}:{env.get('PATH', '/usr/bin:/bin')}"  # an nvm install needs its node beside it
    run = subprocess.run([exe, '-p', '--model', model, '--tools', '', '--strict-mcp-config', '--no-session-persistence',
                          '--setting-sources', '', '--system-prompt', system, '--output-format', 'json'],
                         input=user, capture_output=True, text=True, timeout=CALL_TIMEOUT, env=env, cwd=workdir('_cwd'))
    if run.returncode:
        raise RuntimeError(f'claude exited {run.returncode}: {run.stderr.strip()[:300]}')
    out = json.loads(run.stdout)
    if out.get('is_error'):
        raise RuntimeError(f"claude error: {str(out.get('result'))[:300]}")
    return out['result'], {'model': ','.join(out.get('modelUsage') or [model]), 'cost_usd': out.get('total_cost_usd')}


def parse(text):
    candidates = [text.strip()]
    fence = re.search(r'```(?:json)?\s*(\{.*\})\s*```', text, re.S)
    if fence:
        candidates.append(fence[1])
    if '{' in text:
        candidates.append(text[text.index('{'):text.rindex('}')+1])
    for c in candidates:
        try:
            value = json.loads(c)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    raise Refused('reply was not one JSON object')


def check(proposal, cfg, records, snapshot_symbols):
    if set(proposal) != {'rationale', 'strategy'}:
        raise Refused('the object must have exactly the keys "rationale" and "strategy"')
    rationale = proposal['rationale']
    if not isinstance(rationale, str) or not rationale.strip():
        raise Refused('rationale must be a non-empty string')
    try:
        spec = strategy.Strategy.model_validate(proposal['strategy'])
    except Exception as exc:
        raise Refused(f'strategy does not validate: {exc}') from None
    outside = sorted(set(spec.symbols) - set(cfg['universe']))
    if outside:
        raise Refused(f'symbols outside the allowed universe: {outside}')
    missing = sorted(set(spec.symbols) - set(snapshot_symbols))
    if missing:
        raise Refused(f'no data for: {missing}')
    if any(s.hindsight for s in spec.universe):
        raise Refused('hindsight symbols are not allowed')
    if spec.id in goals.trials(records):
        raise Refused(f'{spec.id} is identical to an earlier trial; change the rule')
    return rationale.strip()[:600], spec


def propose(goal, cfg, records, runner=ask):
    system, prompt_sha = prompt()
    symbols = data.load(data.latest())['symbols']
    error = None
    for attempt in range(1, int(cfg.get('attempts', 3)) + 1):
        user = brief(goal, cfg, records, error)
        started, line = time.monotonic(), {'goal': goal.id, 'attempt': attempt, 'prompt_sha': prompt_sha,
                                           'brief_sha': hashlib.sha256(user.encode()).hexdigest()[:12]}
        try:
            text, meta = runner(cfg['model'], system, user)
            line.update(meta)
            rationale, spec = check(parse(text), cfg, records, symbols)
        except Refused as exc:
            error = str(exc)
            log(line, started, ok=False, why='schema', error=error)
            continue
        except (RuntimeError, subprocess.TimeoutExpired, ValueError) as exc:
            log(line, started, ok=False, why='transport', error=str(exc)[:300])
            raise RuntimeError(f'quant call failed: {exc}') from exc
        log(line, started, ok=True, strategy_id=spec.id)
        trial = len(goals.trials(records)) + 1
        folder = workdir(goal.id)
        path = folder/f'trial-{trial:02d}-{spec.id}.yaml'
        path.write_text(yaml.safe_dump(spec.model_dump(), sort_keys=False))
        (folder/f'{spec.id}.json').write_text(json.dumps({'rationale': rationale, 'trial': trial, **line,
                                                          'created': datetime.now(timezone.utc).isoformat()}, indent=1))
        return path, spec, rationale
    raise RuntimeError(f'{goal.id}: {cfg.get("attempts", 3)} proposals refused, last: {error}')


def log(line, started, **extra):
    append(state()/'quant'/'calls.jsonl', {'ts': datetime.now(timezone.utc).isoformat(), 'task': 'desk_quant', **line,
                                          'latency_s': round(time.monotonic()-started, 2), **extra})


def pct(value):
    return 'no answer' if value is None else f'{value*100:.1f}%'


def summary(run):
    gate = next(g for g in run['gates'] if g['name'] in ('random_timing', 'matched_random_null'))
    text = f"beat {pct(gate['value'])} of random timings, needs {pct(gate['required'])}"
    if run['stage'] == 'holdout':
        bars = {b['name']: b for b in run['bars']}
        text += f"; Sharpe {bars['sharpe']['value']:.2f} vs SPY {bars['sharpe']['required']:.2f}"
    return text


def scorecard_url():
    view = state()/'view_id'
    return f'{BASE}/v/{view.read_text().strip()}/' if view.exists() else BASE


def notify(title, message):
    subprocess.run([str(Path.home()/'bin/pnotify'), title, message], check=True,
                   env={**os.environ, 'PUSHOVER_URL': scorecard_url(), 'PUSHOVER_URL_TITLE': 'Scorecard'})


def stop_timer():
    if os.environ.get('INVOCATION_ID'):  # only when systemd runs us; a manual run leaves the timer alone
        subprocess.run(['systemctl', '--user', 'disable', '--now', 'desk-quant.timer'], check=False)


def step(goal_id, runner=ask, notifier=notify, done=stop_timer, goals_dir=None):
    goal = next((g for g in goals.load_all(goals_dir) if g.id == goal_id), None)
    if goal is None:
        raise ValueError(f'unknown goal {goal_id}')
    cfg = settings(goal_id)
    records = goals.history(goal.id)
    stage, status = goals.current(goal, records)
    marker = workdir(goal.id)/'finished'
    if over(goal, stage, records):
        if marker.exists():
            print(f'{goal.id}: finished at {stage}; nothing to do')
            return 4
        return finish(goal, stage, records, marker, notifier, done)
    if stage == 'draft':
        spec = goals.selected(goal, records)  # the committed seed, trial 1 (see `quant seed`)
        note = workdir(goal.id)/f'{spec.id}.json'
        rationale = json.loads(note.read_text())['rationale'] if note.exists() else '(seed)'
    elif stage == 'in_sample' and records and records[-1]['type'] == 'iterate':
        spec, rationale = goals.selected(goal, records), '(resumed an iterate whose run did not finish)'
    elif stage == 'holdout':
        spec, rationale = goals.selected(goal, records), '(holdout pending)'
    else:
        path, spec, rationale = propose(goal, cfg, records, runner)
        goals.iterate(goal, path)
    runs = []
    for _ in range(2):  # in-sample, then the holdout straight away if it cleared
        run = goals.run_goal(goal)
        runs.append(run)
        if run['next_stage'] != 'holdout':
            break
    print(json.dumps({'goal': goal.id, 'strategy': spec.id, 'rationale': rationale,
                      'runs': [{'id': r['id'], 'stage': r['stage'], 'next': r['next_stage'], 'status': r['status']} for r in runs]}))
    last = runs[-1]
    trial = f"trial {last['trial']}/{goal.trial_budget}"
    lines = [f"{r['stage'].replace('_', '-')}: {summary(r)}" for r in runs]
    verdict = {('in_sample', 'in_sample'): 'missed', ('in_sample', 'failed'): 'missed, budget spent',
               ('in_sample', 'holdout'): 'cleared in-sample', ('holdout', 'failed'): 'cleared in-sample, failed holdout',
               ('holdout', 'paper_forward'): 'passed holdout, paper forward next'}[(last['stage'], last['next_stage'])]
    notifier(f'Desk {goal.id} {trial}: {verdict}', f"{spec.name}\n" + '\n'.join(lines) + f"\nrun {last['id']}")
    records = goals.history(goal.id)
    stage, _ = goals.current(goal, records)
    if over(goal, stage, records):
        return finish(goal, stage, records, marker, notifier, done, notified=True)
    return 0


def over(goal, stage, records):
    if stage in TERMINAL:
        return True
    return stage == 'failed' and (len(goals.trials(records)) >= goal.trial_budget or len(goals.holdouts(records)) >= HOLDOUT_LOOKS)


def finish(goal, stage, records, marker, notifier, done, notified=False):
    used = len(goals.trials(records))
    if not notified:
        notifier(f'Desk {goal.id} finished', f'{stage} after {used} of {goal.trial_budget} trials')
    marker.write_text(f'{stage} {used}\n')
    done()
    print(f'{goal.id}: {stage} after {used} trials; quant timer stopped')
    return 0


def seed_goal(goal_id, runner=ask):
    goal = next(g for g in goals.load_all() if g.id == goal_id)
    records = goals.history(goal.id)
    if records:
        raise ValueError(f'{goal.id} already has ledger records; seed only a new goal')
    path, spec, rationale = propose(goal, settings(goal.id), records, runner)
    out = ROOT/goal.strategy
    header = '# Trial 1, proposed by the quant seat. Rationale:\n' + ''.join(f'#   {l}\n' for l in wrap(rationale))
    out.write_text(header + path.read_text())
    if strategy.load(out).id != spec.id:
        raise ValueError('seed file does not round-trip to the proposed strategy')
    return f'{out.relative_to(ROOT)} {spec.id}'


def wrap(text, width=100):
    words, lines, line = text.split(), [], ''
    for w in words:
        if line and len(line) + len(w) + 1 > width:
            lines.append(line)
            line = w
        else:
            line = f'{line} {w}'.strip()
    return lines + ([line] if line else [])


def main(argv=None):
    parser = argparse.ArgumentParser(prog='quant', description='Quant seat for the paper desk')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('run').add_argument('goal')
    sub.add_parser('brief').add_argument('goal')
    seed = sub.add_parser('seed', help='propose trial 1 into a repo file the goal points at; goal must be a draft')
    seed.add_argument('goal')
    args = parser.parse_args(argv)
    try:
        if args.command == 'brief':
            goal = next(g for g in goals.load_all() if g.id == args.goal)
            print(brief(goal, settings(goal.id), goals.history(goal.id)))
            return 0
        if args.command == 'seed':
            print(seed_goal(args.goal))
            return 0
        return step(args.goal)
    except Exception as exc:
        print(f'quant: {exc}', file=sys.stderr)
        return 1
