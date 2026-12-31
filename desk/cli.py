"""Paper desk command line; failures are explicit and nonzero."""
import argparse
import json
import sys

from . import __version__, data, evaluate, forward, goals, report, strategy
from .common import ROOT


def main(argv=None):
    parser = argparse.ArgumentParser(prog='desk', description='Paper-only trading desk')
    parser.add_argument('--version', action='version', version=f'desk {__version__}')
    parser.add_argument('--goals-dir', default=str(ROOT/'goals'))
    commands = parser.add_subparsers(dest='command')
    snapshot = commands.add_parser('snapshot').add_subparsers(dest='action', required=True)
    snapshot.add_parser('take').add_argument('--symbols', nargs='+', default=[], metavar='SYMBOL',
                                             help='extra symbols to fetch alongside every goal\'s (adds, never removes)')
    snapshot.add_parser('show').add_argument('snapshot', nargs='?')
    goal = commands.add_parser('goal').add_subparsers(dest='action', required=True)
    goal.add_parser('run').add_argument('goal')
    goal.add_parser('power').add_argument('goal')
    iterate = goal.add_parser('iterate')
    iterate.add_argument('goal')
    iterate.add_argument('--strategy', required=True)
    retire = goal.add_parser('retire')
    retire.add_argument('goal')
    retire.add_argument('--reason', required=True)
    commands.add_parser('daily').add_argument('--jobs', type=int, choices=[1, 2], default=1)
    calibrate = commands.add_parser('calibrate')
    calibrate.add_argument('--snapshot')
    calibrate.add_argument('--minute', action='store_true', help='the minute controls, on the latest minute manifest')
    minute = commands.add_parser('minute').add_subparsers(dest='action', required=True)
    backfill = minute.add_parser('backfill', help='paced, resumable Tiingo IEX 1-minute backfill; seals a manifest when done')
    backfill.add_argument('--symbols', nargs='+', required=True, metavar='SYMBOL')
    backfill.add_argument('--start', required=True)
    backfill.add_argument('--end', required=True)
    backfill.add_argument('--pace', type=float, default=None, help='seconds between requests (default: minute.PACE_SECONDS)')
    backfill.add_argument('--chunk-days', type=int, default=None)
    backfill.add_argument('--max-requests', type=int, default=None, help='stop after this many requests; rerun to resume')
    minute.add_parser('show').add_argument('snapshot', nargs='?')
    minute.add_parser('verify').add_argument('snapshot', nargs='?')
    commands.add_parser('status')
    scorecard = commands.add_parser('scorecard').add_mutually_exclusive_group()
    scorecard.add_argument('--json', action='store_true')
    scorecard.add_argument('--md', action='store_true')
    commands.add_parser('replay').add_argument('run_id')
    # Accept the global option on either side of the subcommand.
    args_list = list(sys.argv[1:] if argv is None else argv)
    for i, arg in enumerate(args_list):
        if arg.startswith('--goals-dir='):
            args_list = [arg] + args_list[:i] + args_list[i+1:]
            break
        if arg == '--goals-dir' and i+1 < len(args_list):
            args_list = args_list[i:i+2] + args_list[:i] + args_list[i+2:]
            break
    args = parser.parse_args(args_list)
    if not args.command:
        parser.print_help()
        return 2
    try:
        if args.command == 'daily':
            output = forward.daily(args.goals_dir, args.jobs)
            print(json.dumps(output, sort_keys=True, allow_nan=False))
            for skip in output['skipped']:
                print(f"desk: {skip['goal']}: skipped ({skip.get('label', 'stays draft')}): {skip['message']}", file=sys.stderr)
            for error in output['errors']:
                print(f"desk: {error['goal'] or 'data'}: {error['message']}", file=sys.stderr)
            return max([0]+[e['code'] for e in output['errors']])
        if args.command in ('status', 'scorecard'):
            card = report.scorecard(args.goals_dir)
            output = report.markdown(card) if args.command == 'status' or args.md else card
        elif args.command == 'snapshot':
            if args.action == 'take':
                # Staging data for a goal that does not exist yet is not a run: no budget, no verdict.
                symbols = {'SPY'} | {strategy.Symbol(symbol=s, reason='requested').symbol for s in args.symbols}
                for goal in goals.load_all(args.goals_dir):
                    symbols.update(goals.selected(goal, goals.history(goal.id)).symbols)
                output = {'snapshot': data.save(data.fetch(symbols))}
            else:
                identity = args.snapshot or data.latest()
                snapshot = data.load(identity)
                output = {'snapshot': identity, 'session': data.last_date(snapshot), 'symbols': sorted(snapshot['symbols'])}
        elif args.command == 'goal':
            goal = next((g for g in goals.load_all(args.goals_dir) if g.id == args.goal), None)
            if goal is None:
                raise ValueError(f'unknown goal {args.goal}')
            if args.action == 'run':
                output = goals.run_goal(goal)
            elif args.action == 'power':
                output = check = goals.power_check(goal)
                print(json.dumps(output, sort_keys=True, allow_nan=False))
                return 0 if check['passed'] or check['informational'] else 1
            elif args.action == 'iterate':
                goals.iterate(goal, args.strategy)
                output = {'goal': goal.id, 'event': 'iterate'}
            else:
                goals.retire(goal, args.reason)
                output = {'goal': goal.id, 'event': 'retired'}
        elif args.command == 'minute':
            from . import minute
            if args.action == 'backfill':
                symbols = sorted({'SPY'} | {strategy.Symbol(symbol=s, reason='requested').symbol for s in args.symbols})
                options = {k: v for k, v in (('pace', args.pace), ('chunk', args.chunk_days), ('max_requests', args.max_requests)) if v is not None}
                output = minute.backfill(symbols, args.start, args.end, **options)
                print(json.dumps(output, sort_keys=True, allow_nan=False))
                if output['snapshot'] is None:
                    left = sum(output['pending'].values())
                    print(f"desk: backfill paused with {f'{left} symbol-days' if left else 'corporate actions'} pending; rerun to resume", file=sys.stderr)
                    return 4
                return 0
            identity = args.snapshot or minute.latest()
            output = minute.describe(identity) if args.action == 'show' else {'snapshot': identity, 'verified': minute.verify(minute.load(identity))}
        elif args.command == 'calibrate':
            if args.minute and args.snapshot:
                raise ValueError('--minute takes the latest minute manifest; pass a manifest id to --snapshot instead')
            output = result = goals.calibrate(args.snapshot or (data.latest_for('minute') if args.minute else data.latest()))
            print(json.dumps(output, sort_keys=True, allow_nan=False))
            return 0 if result['passed'] else 1
        else:
            output = {'replay': goals.replay(args.run_id), 'exact': True}
        print(output if isinstance(output, str) else json.dumps(output, sort_keys=True, allow_nan=False))
        return 0
    except Exception as exc:
        code = 3 if isinstance(exc, data.DataMissing) else 1
        if args.command == 'daily':
            print(json.dumps({'snapshot': None, 'session': None, 'goals': 0, 'transitions': [],
                              'errors': [{'goal': None, 'message': str(exc), 'code': code}]}))
        print(f'desk: {exc}', file=sys.stderr)
        return code


if __name__ == '__main__':
    sys.exit(main())
