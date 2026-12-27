"""Yahoo daily bars, immutable raw snapshots, and locally adjusted panels."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import gzip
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
    ny = datetime.fromtimestamp(now, ZoneInfo('America/New_York'))
    completed = ny.date() if (ny.hour, ny.minute) >= (16, 30) else ny.date() - timedelta(days=1)
    cutoff = completed.isoformat()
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


def fetch(symbols, session=None, clock=time):
    session = session or requests.Session()
    output = {}
    for i, symbol in enumerate(sorted(set(symbols) | {'^IRX'})):
        if i:
            clock.sleep(2)
        error = None
        for attempt in range(4):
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
            if attempt < 3:
                # Yahoo answers 429 to impatience: wait as long as it asks, within reason.
                asked = str(getattr(getattr(error, 'response', None), 'headers', {}).get('Retry-After', ''))
                clock.sleep(max((5, 20, 60)[attempt], min(int(asked), 300) if asked.isdigit() else 0))
        if symbol not in output:
            raise DataMissing(f'{symbol}: fetch failed after 3 retries: {error}')
    return {'symbols': output}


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


def last_date(snapshot, symbols=None):
    symbols = symbols or [s for s in snapshot['symbols'] if s != '^IRX']
    return min(snapshot['symbols'][s]['bars'][-1][0] for s in symbols)


def frame(raw):
    df = pd.DataFrame(raw['bars'], columns=['date', 'open', 'high', 'low', 'close', 'volume']).set_index('date').astype(float)
    prices = df[['open', 'high', 'low', 'close']].copy()
    df['asof_factor'] = 1.
    for day, amount in raw['dividends']:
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


def panel(snapshot, symbols, start, end):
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
