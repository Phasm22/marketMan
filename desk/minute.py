"""Minute bars: content-addressed Parquet day shards, a paced resumable Tiingo IEX backfill, and minute panels.

Layout under `state()` (docs/desk/SPEC-minute.md):
  minute/shards/<aa>/<digest>.parquet   one (symbol, day) of raw IEX prints; digest = digest(rows), never file bytes
  minute/working.json                   the backfill's progress (mutable, resumable)
  snapshots/minute/<identity>.json.gz   a sealed manifest, identity = digest(manifest)
  latest_minute                         pointer to the newest sealed manifest
"""
from datetime import datetime
import gzip
import io
import json
import os
import time
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from .common import atomic, canonical, digest, state

SOURCE = 'tiingo-iex-1min'  # IEX-venue prints, not the consolidated tape
SESSION = 390  # regular session 09:30-16:00 New York, one slot per minute
PER_YEAR = 252 * SESSION  # annualization for metrics only (Sharpe, CAGR); half-days ignored
OPEN_MINUTE = 9*60 + 30
PACE_SECONDS = 90  # between requests: 40 an hour and 960 a day, under the free tier's ~50/hour and 1000/day
CHUNK_DAYS = 5  # trading days per request (5 x 390 rows); a response that stops early is continued, not trusted
NEW_YORK = ZoneInfo('America/New_York')
COLUMNS = ('ts', 'open', 'high', 'low', 'close', 'volume')


def _pyarrow():
    import pyarrow as pa
    import pyarrow.parquet as pq
    return pa, pq


def slot(ts):
    """Minute of the session, 0 for 09:30 through 389 for 15:59."""
    return int(ts[11:13])*60 + int(ts[14:16]) - OPEN_MINUTE


def check_rows(rows):
    days = {r[0][:10] for r in rows}
    if len(days) != 1:
        raise ValueError('a shard holds exactly one session')
    stamps = [r[0] for r in rows]
    if stamps != sorted(set(stamps)) or any(len(s) != 16 or s[10] != 'T' or not 0 <= slot(s) < SESSION for s in stamps):
        raise ValueError('shard timestamps must be unique, ascending YYYY-MM-DDTHH:MM in the regular session')
    for r in rows:
        if len(r) != 6 or any(not isinstance(v, float) or not np.isfinite(v) for v in r[1:5]) or not isinstance(r[5], int) or isinstance(r[5], bool):
            raise ValueError(f'bad shard row {r!r}')


def _shard_path(identity):
    return state()/'minute'/'shards'/identity[:2]/f'{identity}.parquet'


def save_shard(rows):
    """Write one day's rows (once) and return their digest. The file's bytes depend on the pyarrow version; the
    identity is the canonical rows' digest, so it does not."""
    check_rows(rows)
    identity = digest(rows)
    path = _shard_path(identity)
    if path.exists():
        if read_shard(identity) != rows:
            raise ValueError(f'shard hash mismatch: {identity}')
        return identity
    pa, pq = _pyarrow()
    columns = list(zip(*rows))
    table = pa.table({'ts': pa.array(columns[0], pa.string()), **{k: pa.array(columns[i], pa.float64()) for i, k in enumerate(COLUMNS[1:5], 1)},
                      'volume': pa.array(columns[5], pa.int64())})
    buffer = io.BytesIO()
    pq.write_table(table, buffer, compression='zstd')
    atomic(path, buffer.getvalue())
    return identity


def read_shard(identity):
    """Decode a shard and verify its digest; raises ValueError on any mismatch."""
    if len(identity) != 64 or any(c not in '0123456789abcdef' for c in identity):
        raise ValueError('invalid shard id')
    _, pq = _pyarrow()
    try:
        table = pq.read_table(_shard_path(identity))
    except (OSError, ValueError) as exc:
        raise ValueError(f'cannot read shard {identity}: {exc}') from exc
    if table.column_names != list(COLUMNS):
        raise ValueError(f'shard hash mismatch: {identity}')
    rows = [list(r) for r in zip(*(table.column(k).to_pylist() for k in COLUMNS))]
    if digest(rows) != identity:
        raise ValueError(f'shard hash mismatch: {identity}')
    return rows


def _manifest_path(identity):
    return state()/'snapshots'/'minute'/f'{identity}.json.gz'


def is_manifest(identity):
    return _manifest_path(identity).exists()


def save(manifest):
    """Seal a manifest (every shard it names must exist and verify) and point `latest_minute` at it."""
    if manifest.get('freq') != 'minute' or manifest.get('source') != SOURCE:
        raise ValueError('not a minute manifest')
    calendar = manifest.get('calendar')
    if not calendar or calendar != sorted(set(calendar)) or any(not isinstance(d, str) or len(d) != 10 for d in calendar):
        raise ValueError('a minute manifest needs its trading calendar: unique ascending YYYY-MM-DD days')
    outside = [(s, d) for s, e in manifest['symbols'].items() for d in e['days'] if d not in set(calendar)]
    if outside:
        raise ValueError(f'{outside[0][0]} has a shard for {outside[0][1]}, which is not a trading day of the calendar')
    verify(manifest)
    identity = digest(manifest)
    path = _manifest_path(identity)
    if not path.exists():
        atomic(path, gzip.compress(canonical(manifest), mtime=0))
    else:
        load(identity)
    atomic(state()/'latest_minute', identity.encode())
    return identity


def load(identity):
    """The manifest, hash-checked, with every shard it names present. Shard rows are checked against their digests each
    time they are decoded (`panel`, `verify`), so nothing reaches a run unverified."""
    if len(identity) != 64 or any(c not in '0123456789abcdef' for c in identity):
        raise ValueError('invalid snapshot id')
    try:
        manifest = json.loads(gzip.decompress(_manifest_path(identity).read_bytes()))
    except (OSError, ValueError, EOFError) as exc:
        raise ValueError(f'cannot read snapshot {identity}: {exc}') from exc
    if digest(manifest) != identity:
        raise ValueError(f'snapshot hash mismatch: {identity}')
    missing = [d for s in manifest['symbols'].values() for d in s['days'].values() if not _shard_path(d).exists()]
    if missing:
        raise ValueError(f'snapshot {identity} names {len(missing)} missing shard(s), first {missing[0]}')
    return manifest


def verify(manifest):
    """Decode every shard a manifest names and check each digest and its day."""
    for symbol, entry in manifest['symbols'].items():
        for day, identity in entry['days'].items():
            rows = read_shard(identity)
            if rows[0][0][:10] != day:
                raise ValueError(f'{symbol} {day}: shard {identity} holds {rows[0][0][:10]}')
    return True


def latest():
    from .data import DataMissing
    pointer = state()/'latest_minute'
    if not pointer.exists():
        raise DataMissing('no minute snapshot; run desk minute backfill')
    return pointer.read_text().strip()


def sessions(manifest, symbols):
    """Trading days of the calendar from the latest first print among the symbols to the calendar's end. A day on
    which a symbol printed nothing stays a session (the grid flags all its slots), at the end of the calendar too: a
    sealed backfill covers every calendar day of every symbol (printed or confirmed empty), so the calendar is the
    coverage, and a day's sessions never depend on whether a symbol prints later (a cut manifest agrees)."""
    spans = [manifest['symbols'][s]['days'] for s in symbols]
    if not spans or not all(spans):
        return set()
    first = max(min(d) for d in spans)
    return {d for d in manifest['calendar'] if first <= d}


def last_date(manifest, symbols=None):
    covered = sessions(manifest, symbols or list(manifest['symbols']))
    if not covered:
        from .data import DataMissing
        raise DataMissing('minute snapshot has no session where every symbol has printed')
    return max(covered)


def cut(manifest, symbols, last):
    """The manifest as of the close of `last`: later days and dividends removed. Splits are kept whole, as the daily
    snapshot bakes every known split into its prices, so the dividend amounts (in split-adjusted dollars) still match."""
    return {'freq': 'minute', 'source': manifest['source'], 'calendar': [d for d in manifest['calendar'] if d <= last],
            'irx': {k: [x for x in manifest['irx'][k] if x[0] <= last] for k in ('bars', 'dividends', 'splits')},
            'symbols': {s: {'days': {d: i for d, i in manifest['symbols'][s]['days'].items() if d <= last},
                            'dividends': [x for x in manifest['symbols'][s]['dividends'] if x[0] <= last],
                            'splits': manifest['symbols'][s]['splits']} for s in symbols}}


def grid(manifest, symbol, days, index):
    """One symbol on the fixed grid: len(days) x 390 slots of raw prints, split-adjusted here. A slot with no print
    carries the last close forward (open = high = low = close, volume 0) and is flagged untradable; slots before the
    symbol's first print take that print's open. Returns a float64 frame indexed by YYYY-MM-DDTHH:MM."""
    entry = manifest['symbols'][symbol]
    n = len(days) * SESSION
    values = np.full((5, n), np.nan)
    printed = np.zeros(n, dtype=bool)
    for k, day in enumerate(days):
        if day not in entry['days']:
            continue  # a trading day without one IEX print: every slot flagged, the last close carried
        rows = read_shard(entry['days'][day])
        if rows[0][0][:10] != day:
            raise ValueError(f'{symbol} {day}: shard holds {rows[0][0][:10]}')
        at = k*SESSION + np.array([slot(r[0]) for r in rows])
        values[:, at] = np.array([r[1:] for r in rows], dtype=float).T
        printed[at] = True
    # Prices are raw prints: divide by the splits after each day (volume times them), as normalize_tiingo does daily.
    later = np.ones(len(days))
    for ex, ratio in entry['splits']:
        later[np.asarray(days) < ex] *= ratio
    factor = np.repeat(later, SESSION)
    values[:4] /= factor
    values[4] *= factor
    close = pd.Series(values[3]).ffill()
    first_open = values[0][printed][0] if printed.any() else np.nan
    close = close.fillna(first_open).to_numpy()
    for row in range(4):
        values[row] = np.where(printed, values[row], close)
    values[4] = np.where(printed, values[4], 0.)
    df = pd.DataFrame({'open': values[0], 'high': values[1], 'low': values[2], 'close': values[3], 'volume': values[4]}, index=index)
    df.index.name = 'date'
    return df, printed


def stamps(days):
    return pd.Index([f'{d}T{(OPEN_MINUTE+m)//60:02d}:{(OPEN_MINUTE+m) % 60:02d}' for d in days for m in range(SESSION)], dtype=object)


def panel(manifest, symbols, start, end):
    from .data import DataMissing, Panel, adjust, frame
    names = sorted(set(symbols) | {'SPY'})
    try:
        days = sorted(d for d in sessions(manifest, names) if d <= str(end)[:10])
        index, grids = stamps(days), {}
        for s in names:
            grids[s] = grid(manifest, s, days, index)
        irx = frame(manifest['irx'])['close']
    except KeyError as exc:
        raise DataMissing(f'snapshot lacks symbol {exc}') from exc
    if not days or not all(printed.any() for _, printed in grids.values()):
        raise DataMissing(f'no complete data in {start}..{end}')
    # History starts at the first session in which every symbol already has a real print behind every slot: earlier
    # slots could only be filled backwards from a later price, which a signal must never see.
    first = max(int(np.argmax(printed)) for _, printed in grids.values())
    skip = -(-first // SESSION)
    days, index = days[skip:], index[skip*SESSION:]
    if not days:
        raise DataMissing(f'no complete data in {start}..{end}')
    frames = {}
    spy_printed = grids['SPY'][1][skip*SESSION:]
    for s in names:
        df, printed = grids[s][0].iloc[skip*SESSION:].copy(), grids[s][1][skip*SESSION:]
        df = adjust(df, manifest['symbols'][s]['dividends'])
        # A fill needs a print in the fund and in SPY that minute: a benchmark-parked sleeve trades both legs.
        df['tradable'] = (printed & spy_printed).astype(float)
        frames[s] = df
    day_index = pd.Index(days, dtype=object)
    daily = irx.reindex(day_index.union(irx.index)).sort_index().ffill().bfill().reindex(day_index) / 100 / 252 / SESSION
    rf = pd.Series(np.repeat(daily.to_numpy(), SESSION), index=index)
    keep = np.array([d >= str(start)[:10] for d in days]).repeat(SESSION)
    dates = index[keep]
    if not len(dates) or rf.isna().any():
        raise DataMissing(f'no complete data in {start}..{end}')
    return Panel({s: frames[s] for s in symbols}, frames['SPY'], rf, dates, per_year=PER_YEAR, bars_per_session=SESSION)


# ---- backfill ----------------------------------------------------------------------------------------------------

def normalize(rows):
    """Tiingo IEX 1-minute rows -> {day: [[ts, o, h, l, c, v], ...]} in New York minutes, regular session only. A row
    missing a price is a minute without a print (the grid flags it); two different rows for one minute are an error."""
    from .data import DataMissing
    out = {}
    for r in rows:
        if any(r.get(k) is None for k in ('open', 'high', 'low', 'close')):
            continue
        stamp = datetime.fromisoformat(r['date'].replace('Z', '+00:00')).astimezone(NEW_YORK).strftime('%Y-%m-%dT%H:%M')
        if not 0 <= slot(stamp) < SESSION:
            continue
        row = [stamp, *[round(float(r[k]), 4) for k in ('open', 'high', 'low', 'close')], int(r.get('volume') or 0)]
        day = out.setdefault(stamp[:10], {})
        if stamp in day and day[stamp] != row:
            raise DataMissing(f'two different bars for {stamp}')
        day[stamp] = row
    return {d: [v[k] for k in sorted(v)] for d, v in out.items()}


def _working_path():
    return state()/'minute'/'working.json'


def working():
    path = _working_path()
    return json.loads(path.read_text()) if path.exists() else {'symbols': {}}


def _intraday(symbol, first, last, session, token):
    # The key goes in a header, never the URL, so no exception text or log line can carry it.
    response = session.get(f'https://api.tiingo.com/iex/{symbol}/prices',
                           params={'startDate': first, 'endDate': last, 'resampleFreq': '1min',
                                   'columns': 'open,high,low,close,volume'},
                           headers={'User-Agent': 'marketMan-desk/0.1', 'Authorization': f'Token {token}'}, timeout=60)
    response.raise_for_status()
    return response.json()


def _complete(day_rows, batch, day):
    """Whether a response's last returned day can be trusted whole: it ran to 15:59, or the request asked for that one
    day only (one session is at most 390 rows, far below any page cap)."""
    return slot(day_rows[-1][0]) == SESSION - 1 or batch == [day]


def backfill(symbols, start, end, session=None, clock=time, pace=PACE_SECONDS, chunk=CHUNK_DAYS, max_requests=None):
    """Fetch IEX minute bars for `symbols` over the daily snapshot's trading days in [start, end], paced and resumable:
    progress is saved after every request, so an interrupted run (or a refusal) leaves valid state and the next run
    continues where it stopped. Requests are `pace` seconds apart across runs (the last request time is saved too).

    A response is trusted only up to what it proves complete: days before its last returned day, and that day itself
    only if it ran to 15:59 or was asked for alone; the rest is asked again. A response that proves nothing is retried
    one day at a time. When nothing is pending, corporate actions are fetched (checkpointed per symbol) and a manifest of
    exactly the requested symbols is sealed; its id is returned. Returns snapshot None while anything is pending
    (max_requests reached). Raises DataMissing on a refusal, an empty calendar, or a requested symbol with no prints."""
    import requests
    from . import data
    token = os.environ.get('TIINGO_API_KEY')
    if not token:
        raise data.DataMissing('TIINGO_API_KEY is not set')
    session = session or requests.Session()
    daily = data.load(data.latest())
    calendar = [b[0] for b in daily['symbols']['SPY']['bars'] if str(start) <= b[0] <= str(end)]
    if not calendar:
        raise data.DataMissing(f'the daily snapshot has no trading days in {start}..{end}')
    symbols = sorted(set(symbols))
    progress = working()
    requests_made = 0

    def request(fn, *args):
        nonlocal requests_made
        if max_requests is not None and requests_made >= max_requests:
            return None
        last = progress.get('last_request')
        if last is not None:
            wait = pace - (clock.time() - last)
            if wait > 0:
                clock.sleep(wait)
        requests_made += 1
        try:
            return fn(*args)
        except (requests.RequestException, KeyError, TypeError, ValueError) as exc:
            status = getattr(getattr(exc, 'response', None), 'status_code', None)
            detail = f'HTTP {status}' if status else type(exc).__name__ if isinstance(exc, requests.RequestException) else f'{type(exc).__name__}: {exc}'
            raise data.DataMissing(f'tiingo refused after {requests_made} request(s): {detail.replace(token, "<redacted>")}; '
                                   'progress saved, run again to continue') from None
        finally:
            progress['last_request'] = clock.time()
            atomic(_working_path(), canonical(progress))

    for symbol in symbols:
        entry = progress['symbols'].setdefault(symbol, {'days': {}, 'empty': []})
        while True:
            pending = [d for d in calendar if d not in entry['days'] and d not in entry['empty']]
            if not pending:
                break
            batch = pending[:1 if entry.get('narrow') else chunk]
            rows = request(_intraday, symbol, batch[0], batch[-1], session, token)
            if rows is None:
                break
            by_day = normalize(rows)
            last = max(by_day, default=None)
            moved = False
            for day in batch:
                if last is None or day < last or (day == last and _complete(by_day[day], batch, day)):
                    if day in by_day:
                        entry['days'][day] = save_shard(by_day[day])
                    else:
                        entry['empty'].append(day)
                    entry.pop('actions', None)  # new days: corporate actions are fetched again at seal
                    moved = True
            entry['empty'] = sorted(set(entry['empty']))
            entry['narrow'] = not moved  # nothing proven complete: ask the next pending day alone, in a later run too
            atomic(_working_path(), canonical(progress))
    pending = {s: sum(d not in progress['symbols'][s]['days'] and d not in progress['symbols'][s]['empty'] for d in calendar) for s in symbols}
    output = {'requests': requests_made, 'pending': pending, 'snapshot': None}
    if any(pending.values()):
        return output
    missing = [s for s in symbols if not any(d in progress['symbols'][s]['days'] for d in calendar)]
    if missing:
        raise data.DataMissing(f'no IEX prints for {", ".join(missing)} in {start}..{end}; nothing sealed')
    manifest = {'freq': 'minute', 'source': SOURCE, 'calendar': calendar, 'irx': daily['symbols']['^IRX'], 'symbols': {}}
    for symbol in symbols:  # the manifest holds exactly the symbols asked for, over exactly the window asked for
        entry = progress['symbols'][symbol]
        if 'actions' not in entry:
            actions = request(data.tiingo, symbol, session, clock, token)
            if actions is None:
                return output  # out of requests before sealing; fetched actions are kept and the next run seals
            entry['actions'] = {'dividends': actions['dividends'], 'splits': actions['splits']}
            atomic(_working_path(), canonical(progress))
        manifest['symbols'][symbol] = {'days': {d: entry['days'][d] for d in calendar if d in entry['days']}, **entry['actions']}
    output.update(requests=requests_made, snapshot=save(manifest))
    return output


def describe(identity):
    manifest = load(identity)
    return {'snapshot': identity, 'freq': 'minute', 'source': manifest['source'],
            'symbols': {s: {'days': len(e['days']), 'first': min(e['days'], default=None), 'last': max(e['days'], default=None)}
                        for s, e in sorted(manifest['symbols'].items())}}

