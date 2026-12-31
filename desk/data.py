"""Yahoo daily bars (Tiingo when Yahoo refuses), immutable raw snapshots, and locally adjusted panels."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import gzip
import os
import time
from zoneinfo import ZoneInfo

import pandas as pd
import requests

from .common import atomic, canonical, digest, state


class DataMissing(RuntimeError):
    pass


def _date(timestamp, offset):
    return datetime.fromtimestamp(timestamp + offset, timezone.utc).date().isoformat()


def normalize(result, now):
    meta = result['meta']
    offset = meta.get('gmtoffset', 0)
    cutoff = _cutoff(now)
    quote = result['indicators']['quote'][0]
    bars = {}
    for i, timestamp in enumerate(result.get('timestamp', [])):
        day = _date(timestamp, offset)
        if day > cutoff or any(quote[k][i] is None for k in ('open', 'close')):
            continue
        values = [quote[k][i] for k in ('open', 'high', 'low', 'close')]
        if any(v is None for v in values):
            raise DataMissing(f'missing OHLC for {day}')
        bars[day] = [day, *[round(float(v), 4) for v in values], int(quote.get('volume', [0] * len(result['timestamp']))[i] or 0)]
    last = _date(meta.get('regularMarketTime', 0), offset)
    if not bars or (last <= cutoff and last > max(bars)):
        raise DataMissing(f'latest completed session {last} missing from bars')
    events = result.get('events', {})
    dividends = sorted([_date(v['date'], offset), round(float(v['amount']), 6)]
                       for v in events.get('dividends', {}).values() if _date(v['date'], offset) <= cutoff)
    splits = sorted([_date(v['date'], offset), round(float(v['numerator']) / float(v['denominator']), 6)]
                    for v in events.get('splits', {}).values() if _date(v['date'], offset) <= cutoff)
    return {'bars': [bars[d] for d in sorted(bars)], 'dividends': dividends, 'splits': splits}


def _cutoff(now):
    ny = datetime.fromtimestamp(now, ZoneInfo('America/New_York'))
    return (ny.date() if (ny.hour, ny.minute) >= (16, 30) else ny.date() - timedelta(days=1)).isoformat()


def normalize_tiingo(rows, now):
    """Tiingo's raw bars into Yahoo's shape: prices and volume split-adjusted, dividends in split-adjusted dollars."""
    cutoff = _cutoff(now)
    rows = sorted((r for r in rows if r['date'][:10] <= cutoff), key=lambda r: r['date'])
    if not rows:
        raise DataMissing('tiingo returned no completed bars')
    splits = [[r['date'][:10], round(float(r['splitFactor']), 6)] for r in rows if float(r['splitFactor']) != 1.0]
    later = 1.0  # product of the splits after the row being read
    bars, dividends = [], []
    for r in reversed(rows):
        day = r['date'][:10]
        values = [r[k] for k in ('open', 'high', 'low', 'close')]
        if any(v is None for v in values):
            raise DataMissing(f'missing OHLC for {day}')
        bars.append([day, *[round(float(v) / later, 4) for v in values], int(round(float(r.get('volume') or 0) * later))])
        if float(r.get('divCash') or 0) > 0:
            dividends.append([day, round(float(r['divCash']) / later, 6)])
        later *= float(r['splitFactor'])
    return {'bars': bars[::-1], 'dividends': sorted(dividends), 'splits': splits}


def tiingo(symbol, session, clock, token):
    response = session.get(f'https://api.tiingo.com/tiingo/daily/{symbol}/prices',
                           params={'startDate': '1990-01-01', 'token': token},
                           headers={'User-Agent': 'marketMan-desk/0.1'}, timeout=60)
    response.raise_for_status()
    return normalize_tiingo(response.json(), clock.time())


def fetch(symbols, session=None, clock=time):
    session = session or requests.Session()
    output, sources = {}, {}
    for i, symbol in enumerate(sorted(set(symbols) | {'^IRX'})):
        if i:
            clock.sleep(2)
        error = None
        tries = 1 if sources else 4  # once Yahoo has refused a symbol, don't sit through its backoff again
        for attempt in range(tries):
            for host in ('query1', 'query2'):
                try:
                    response = session.get(f'https://{host}.finance.yahoo.com/v8/finance/chart/{symbol}',
                                           params={'period1': 0, 'period2': int(clock.time()), 'interval': '1d', 'events': 'div,splits'},
                                           headers={'User-Agent': 'marketMan-desk/0.1'}, timeout=30)
                    response.raise_for_status()
                    result = response.json()['chart']['result'][0]
                    output[symbol] = normalize(result, clock.time())
                    break
                except (requests.RequestException, KeyError, IndexError, TypeError, ValueError, DataMissing) as exc:
                    error = exc
            if symbol in output:
                break
            if attempt < tries - 1:
                # Yahoo answers 429 to impatience: wait as long as it asks, within reason.
                asked = str(getattr(getattr(error, 'response', None), 'headers', {}).get('Retry-After', ''))
                clock.sleep(max((5, 20, 60)[attempt], min(int(asked), 300) if asked.isdigit() else 0))
        if symbol not in output:
            fallback(symbol, output, sources, session, clock, error)
    if sources:
        # A fallback bar must be as fresh as Yahoo's, or the evening retry should wait for it.
        fresh = max((output[s]['bars'][-1][0] for s in output if s not in sources and s != '^IRX'), default=None)
        stale = sorted(s for s in sources if s != '^IRX' and fresh and output[s]['bars'][-1][0] < fresh)
        if stale:
            raise DataMissing(f'fallback bars behind Yahoo ({fresh}) for {", ".join(stale)}')
        return {'symbols': output, 'sources': sources}
    return {'symbols': output}


def fallback(symbol, output, sources, session, clock, error):
    """Yahoo refused after its retries. Keep Yahoo's history from the last snapshot and append only the newer
    days from Tiingo: the vendors disagree on old prints by up to a few percent, and history must not move."""
    try:
        previous = load(latest())['symbols'].get(symbol)
    except (DataMissing, ValueError):
        previous = None
    if symbol == '^IRX':
        if not previous:
            raise DataMissing(f'^IRX: fetch failed after 3 retries ({error}) and no earlier snapshot has it')
        output[symbol], sources[symbol] = previous, 'previous_snapshot'
        return
    token = os.environ.get('TIINGO_API_KEY')
    if not token:
        raise DataMissing(f'{symbol}: fetch failed after 3 retries: {error}')
    try:
        fresh = tiingo(symbol, session, clock, token)
    except (requests.RequestException, KeyError, TypeError, ValueError, DataMissing) as exc:
        raise DataMissing(f'{symbol}: fetch failed after 3 retries: {error}; tiingo: {type(exc).__name__}') from exc
    if previous:
        output[symbol], sources[symbol] = splice(previous, fresh), 'yahoo+tiingo'
        if output[symbol]['bars'][-1][0] <= previous['bars'][-1][0]:
            raise DataMissing(f'{symbol}: yahoo refused and tiingo has no session after {previous["bars"][-1][0]} yet')
    else:
        output[symbol], sources[symbol] = fresh, 'tiingo'


def splice(previous, fresh, tolerance=0.005):
    last = previous['bars'][-1][0]
    seam = {b[0]: b for b in fresh['bars']}.get(last)
    splits = [s for s in fresh['splits'] if s[0] > last]
    factor = 1.0
    for _, ratio in splits:
        factor *= ratio
    if seam is None or abs(seam[4] * factor / previous['bars'][-1][4] - 1) > tolerance:
        raise DataMissing(f'tiingo does not meet yahoo at {last}: {seam and seam[4]} vs {previous["bars"][-1][4]}')
    bars = [[b[0], *[round(v / factor, 4) for v in b[1:5]], int(round(b[5] * factor))] for b in previous['bars']]
    return {'bars': bars + [b for b in fresh['bars'] if b[0] > last],
            'dividends': [[d, round(a / factor, 6)] for d, a in previous['dividends']] + [d for d in fresh['dividends'] if d[0] > last],
            'splits': previous['splits'] + splits}


def save(snapshot):
    identity = digest(snapshot)
    directory = state() / 'snapshots'
    directory.mkdir(exist_ok=True)
    target = directory / f'{identity}.json.gz'
    if not target.exists():
        atomic(target, gzip.compress(canonical(snapshot), mtime=0))
    else:
        load(identity)
    atomic(state()/'latest_snapshot', identity.encode())
    return identity


def load(identity):
    import json
    if len(identity) != 64 or any(c not in '0123456789abcdef' for c in identity):
        raise ValueError('invalid snapshot id')
    from . import minute
    if not (state() / 'snapshots' / f'{identity}.json.gz').exists() and minute.is_manifest(identity):
        return minute.load(identity)
    try:
        snapshot = json.loads(gzip.decompress((state() / 'snapshots' / f'{identity}.json.gz').read_bytes()))
    except (OSError, ValueError, EOFError) as exc:
        raise ValueError(f'cannot read snapshot {identity}: {exc}') from exc
    if digest(snapshot) != identity:
        raise ValueError(f'snapshot hash mismatch: {identity}')
    return snapshot


def latest():
    pointer = state()/'latest_snapshot'
    if pointer.exists():
        return pointer.read_text().strip()
    files = list((state() / 'snapshots').glob('*.json.gz'))
    if not files:
        raise DataMissing('no snapshot; run desk snapshot take')
    return max(files, key=lambda p: (p.stat().st_mtime_ns, p.name)).name.split('.')[0]


def freq(snapshot):
    """'minute' for a minute manifest; daily snapshots carry no field."""
    return snapshot.get('freq', 'daily')


def latest_for(bar_freq):
    from . import minute
    return minute.latest() if bar_freq == 'minute' else latest()


def sessions(snapshot, symbols):
    """Trading days every listed symbol has bars on."""
    if freq(snapshot) == 'minute':
        from . import minute
        return minute.sessions(snapshot, symbols)
    return set.intersection(*[{b[0] for b in snapshot['symbols'][s]['bars']} for s in symbols])


def last_date(snapshot, symbols=None):
    if freq(snapshot) == 'minute':
        from . import minute
        return minute.last_date(snapshot, symbols)
    symbols = symbols or [s for s in snapshot['symbols'] if s != '^IRX']
    return min(snapshot['symbols'][s]['bars'][-1][0] for s in symbols)


def frame(raw):
    df = pd.DataFrame(raw['bars'], columns=['date', 'open', 'high', 'low', 'close', 'volume']).set_index('date').astype(float)
    return adjust(df, raw['dividends'])


def adjust(df, dividends):
    """As-of dividend adjustment: prices before each ex-date scaled by (1 - amount / the last close before it)."""
    prices = df[['open', 'high', 'low', 'close']].copy()
    df['asof_factor'] = 1.
    for day, amount in dividends:
        prior = df.index < day
        if prior.any():
            factor = 1 - amount / df.loc[prior, 'close'].iloc[-1]
            if factor <= 0:
                raise DataMissing(f'invalid dividend adjustment at {day}')
            prices.loc[prior] *= factor
            df.loc[~prior, 'asof_factor'] *= factor
    for name in prices:
        df['raw_' + name] = df[name]
        df[name] = prices[name]
    return df


@dataclass
class Panel:
    frames: dict
    spy: pd.DataFrame
    rf: pd.Series
    dates: pd.Index
    per_year: int = 252  # bars a year, for annualizing metrics only
    bars_per_session: int = 1  # minute panels: 390 slots a session on a fixed grid

    @property
    def sessions(self):
        return len(self.dates) // self.bars_per_session


def panel(snapshot, symbols, start, end):
    if freq(snapshot) == 'minute':
        from . import minute
        return minute.panel(snapshot, symbols, start, end)
    try:
        frames = {s: frame(snapshot['symbols'][s]) for s in set(symbols) | {'SPY'}}
        index = frames['SPY'].index
        for df in frames.values():
            index = index.intersection(df.index)
        index = index[index <= str(end)].sort_values()
        frames = {s: df.loc[index] for s, df in frames.items()}
        rf = frame(snapshot['symbols']['^IRX'])['close'].reindex(index.union(frame(snapshot['symbols']['^IRX']).index)).sort_index().ffill().bfill().reindex(index) / 100 / 252
    except KeyError as exc:
        raise DataMissing(f'snapshot lacks symbol {exc}') from exc
    dates = index[index >= str(start)]
    if not len(dates) or rf.isna().any():
        raise DataMissing(f'no complete data in {start}..{end}')
    return Panel({s: frames[s] for s in symbols}, frames['SPY'], rf, dates)
