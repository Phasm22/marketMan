from copy import deepcopy
from datetime import datetime, timezone
import gzip
import json
from types import SimpleNamespace

import numpy as np
import pytest
from pydantic import ValidationError

from desk import data, strategy
from desk.common import canonical, state


def yahoo():
    # 2026-12-23, 24, 28 at 09:30 New York (last row is partial).
    stamps = [int(datetime(2026, 12, d, 14, 30, tzinfo=timezone.utc).timestamp()) for d in (23, 24, 28)]
    return {'meta': {'gmtoffset': -18000, 'regularMarketTime': stamps[-1]}, 'timestamp': stamps,
        'indicators': {'quote': [{'open': [100., 102., 103.], 'high': [102., 104., 110.], 'low': [99., 101., 101.], 'close': [101., 103., 109.], 'volume': [10, 20, 30]}], 'adjclose': [{'adjclose': [1, 2, 3]}]},
        'events': {'dividends': {'x': {'date': stamps[1], 'amount': 1.01}}, 'splits': {}}}


def test_normalization_partial_duplicate_null_and_timezone():
    raw = yahoo()
    now = datetime(2026, 12, 28, 20, tzinfo=timezone.utc).timestamp()
    normalized = data.normalize(raw, now)
    assert [r[0] for r in normalized['bars']] == ['2026-12-23', '2026-12-24']
    assert normalized['dividends'] == [['2026-12-24', 1.01]]
    raw['timestamp'].insert(1, raw['timestamp'][0])
    for k, values in raw['indicators']['quote'][0].items():
        values.insert(1, 200 if k != 'volume' else 2)
    normalized = data.normalize(raw, now)
    assert normalized['bars'][0][1] == 200
    raw['indicators']['quote'][0]['open'][1] = None
    assert data.normalize(raw, now)['bars'][0][1] == 100
    assert len(data.normalize(yahoo(), datetime(2026, 12, 28, 21, 30, tzinfo=timezone.utc).timestamp())['bars']) == 3


def test_regular_market_completed_missing():
    raw = yahoo()
    raw['indicators']['quote'][0]['open'][-1] = None
    with pytest.raises(data.DataMissing, match='latest completed session'):
        data.normalize(raw, datetime(2026, 12, 28, 22, tzinfo=timezone.utc).timestamp())


def test_snapshot_hash_and_gzip_are_stable(snapshot):
    first = data.save(snapshot)
    assert data.save(json.loads(json.dumps(snapshot, sort_keys=True))) == first
    assert data.load(first) == snapshot
    path = state()/'snapshots'/f'{first}.json.gz'
    assert path.read_bytes()[4:8] == b'\0\0\0\0'
    changed = deepcopy(snapshot)
    changed['symbols']['AAA']['bars'][0][4] += .01
    assert data.save(changed) != first
    path.write_bytes(gzip.compress(canonical(changed), mtime=0))
    with pytest.raises(ValueError, match='hash mismatch'):
        data.load(first)


def test_adjclose_not_in_snapshot():
    now = datetime(2026, 12, 28, 22, tzinfo=timezone.utc).timestamp()
    raw = yahoo()
    original = data.normalize(raw, now)
    raw['indicators']['adjclose'][0]['adjclose'][0] = 99999
    assert data.normalize(raw, now) == original


def test_dividends_split_and_raw_prices():
    raw = {'bars': [['2020-01-01', 100, 110, 90, 100, 1], ['2020-01-02', 90, 95, 80, 90, 2], ['2020-01-03', 81, 85, 80, 81, 3]],
           'dividends': [['2020-01-02', 10], ['2020-01-03', 9]], 'splits': [['2020-01-02', 2]]}
    df = data.frame(raw)
    np.testing.assert_allclose(df.close, [81, 81, 81])
    np.testing.assert_allclose(df.open, [81, 81, 81])
    assert df.raw_close.tolist() == [100, 90, 81]
    assert df.volume.tolist() == [1, 2, 3]


def test_fetch_fallback_retry_and_symbol_spacing():
    calls, sleeps = [], []
    class Session:
        def get(self, url, **kwargs):
            calls.append((url, kwargs))
            if len(calls) in (1, 2):
                raise data.requests.ConnectionError('synthetic unavailable')
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {'chart': {'result': [yahoo()]}})
    clock = SimpleNamespace(time=lambda: datetime(2026, 12, 28, 22, tzinfo=timezone.utc).timestamp(), sleep=sleeps.append)
    result = data.fetch(['SPY', 'QQQ'], Session(), clock)
    assert set(result['symbols']) == {'SPY', 'QQQ', '^IRX'}
    assert 'query1' in calls[0][0] and 'query2' in calls[1][0]
    assert sorted(sleeps) == [2, 2, 5]  # One backoff, two inter-symbol waits.
    assert calls[0][1]['params']['period1'] == 0
    assert calls[0][1]['params']['events'] == 'div,splits'
    assert calls[0][1]['headers']['User-Agent'] == 'marketMan-desk/0.1'
    class Broken:
        def get(self, *args, **kwargs):
            raise data.requests.Timeout('offline')
    with pytest.raises(data.DataMissing, match='3 retries'):
        data.fetch(['SPY'], Broken(), clock)


@pytest.mark.parametrize('text', ['close.__class__', 'sma(close, 2)', '__import__(1)', 'close[1]', 'close ** 2', 'close > 0; x', 'missing > 0'])
def test_parser_rejects_code(text):
    with pytest.raises(ValueError):
        strategy.parse(text, {'close'})


def test_parser_nan_and_precedence():
    values = {'close': np.array([np.nan, 1, 3, 6.])}
    def ev(expr):
        return strategy.expression(strategy.parse(expr, values), values)
    assert ev('close != 2').tolist() == [False, True, True, True]
    assert ev('not (close > 2) and (close + 1) * 2 >= 4').tolist() == [False, True, False, False]
    assert ev('close / 0 > 2').tolist() == [False]*4
    assert ev('0 < close < 2').tolist() == [False, True, False, False]
    assert ev('close < 2 or close >= 6').tolist() == [False, True, False, True]


def test_schema_and_indicator_numerics(snapshot, spec):
    df = data.frame(snapshot['symbols']['AAA'])
    for fn in ('sma', 'highest', 'lowest'):
        assert strategy.indicator(df, strategy.Indicator(fn=fn, args=[5])).iloc[:4].isna().all()
    import pandas as pd
    sample = pd.DataFrame({'close': [10., 12., 11., 14., 13.]})
    rsi = strategy.indicator(sample, strategy.Indicator(fn='rsi', args=[2]))
    gains = pd.Series([np.nan, 2., 0., 3., 0.]).ewm(alpha=.5, adjust=False).mean()
    losses = pd.Series([np.nan, 0., 1., 0., 1.]).ewm(alpha=.5, adjust=False).mean()
    np.testing.assert_allclose(rsi, 100-100/(1+gains/losses), equal_nan=True)
    assert strategy.Strategy.model_validate(spec.model_dump()).id == spec.id
    with pytest.raises(ValidationError):
        strategy.Strategy.model_validate({**spec.model_dump(), 'unknown': True})
    with pytest.raises(ValidationError):
        strategy.Strategy.model_validate({**spec.model_dump(), 'exits': {}})
    with pytest.raises(ValueError):
        strategy.Strategy.model_validate({**spec.model_dump(), 'indicators': {'x': {'fn': 'sma', 'args': [0]}}})


def test_exact_tie_is_not_decided_by_float_noise():
    from desk.strategy import expression, parse
    close, average = np.array([.3]), np.array([.1 + .2])  # .1 + .2 > .3 in floats
    values = {'close': close, 'avg': average}
    result = {op: bool(expression(parse(f'avg {op} close', values), values)[0]) for op in ('>', '<', '>=', '<=', '==')}
    assert result == {'>': False, '<': False, '>=': True, '<=': True, '==': True}


def test_retry_after_is_honored():
    waits = []
    class Session:
        def get(self, url, **kwargs):
            if 'SPY' in url and len([w for w in waits if w > 2]) == 0:
                response = data.requests.Response()
                response.status_code, response.headers['Retry-After'] = 429, '45'
                return response
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {'chart': {'result': [yahoo()]}})
    clock = SimpleNamespace(time=lambda: datetime(2026, 12, 28, 22, tzinfo=timezone.utc).timestamp(), sleep=waits.append)
    assert set(data.fetch(['SPY'], Session(), clock)['symbols']) == {'SPY', '^IRX'}
    assert waits == [45, 2]


def tiingo_rows(days, closes, split=None, div=None):
    return [{'date': f'{d}T00:00:00.000Z', 'open': c, 'high': c + 1, 'low': c - 1, 'close': c, 'volume': 100,
             'divCash': div[1] if div and div[0] == d else 0.0, 'splitFactor': split[1] if split and split[0] == d else 1.0}
            for d, c in zip(days, closes)]


def test_tiingo_raw_bars_become_split_adjusted():
    now = datetime(2026, 12, 28, 22, tzinfo=timezone.utc).timestamp()
    rows = tiingo_rows(['2026-12-22', '2026-12-23', '2026-12-24'], [200., 101., 102.], split=('2026-12-23', 2.0), div=('2026-12-22', 1.0))
    raw = data.normalize_tiingo(rows + tiingo_rows(['2026-12-29'], [1.]), now)  # 12-29 is after the cutoff
    assert [b[0] for b in raw['bars']] == ['2026-12-22', '2026-12-23', '2026-12-24']
    assert raw['bars'][0][1:] == [100., 100.5, 99.5, 100., 200]
    assert raw['dividends'] == [['2026-12-22', 0.5]] and raw['splits'] == [['2026-12-23', 2.0]]


def refusing(rows, calls):
    class Session:
        def get(self, url, **kwargs):
            calls.append(url)
            if 'tiingo' in url:
                assert kwargs['params']['token'] == 'test-token'
                return SimpleNamespace(raise_for_status=lambda: None, json=lambda: rows)
            if 'SPY' in url:
                return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {'chart': {'result': [yahoo()]}})
            raise data.requests.HTTPError('429 synthetic refusal')
    return Session()


def test_yahoo_refusal_splices_only_new_tiingo_days(monkeypatch):
    monkeypatch.setenv('TIINGO_API_KEY', 'test-token')
    clock = SimpleNamespace(time=lambda: datetime(2026, 12, 28, 22, tzinfo=timezone.utc).timestamp(), sleep=lambda s: None)
    old = {'bars': [['2026-12-22', 50., 51., 49., 50., 7], ['2026-12-23', 52., 53., 51., 52., 8]], 'dividends': [['2026-12-22', .2]], 'splits': []}
    irx = {'bars': [['2026-12-23', 3.6, 3.6, 3.6, 3.6, 0]], 'dividends': [], 'splits': []}
    data.save({'symbols': {'QQQ': old, 'TLT': old, '^IRX': irx}})
    # Tiingo's old prints differ (99 on 12-22) and must not leak into history; 12-23 meets Yahoo exactly.
    calls = []
    rows = tiingo_rows(['2026-12-22', '2026-12-23', '2026-12-24', '2026-12-28'], [99., 52., 53., 54.])
    result = data.fetch(['SPY', 'QQQ', 'TLT'], refusing(rows, calls), clock)
    assert result['sources'] == {'QQQ': 'yahoo+tiingo', 'TLT': 'yahoo+tiingo', '^IRX': 'previous_snapshot'}
    assert result['symbols']['QQQ']['bars'][:2] == old['bars']
    assert [b[0] for b in result['symbols']['QQQ']['bars'][2:]] == ['2026-12-24', '2026-12-28']
    assert result['symbols']['^IRX'] == irx
    yahoo_calls = [c for c in calls if 'yahoo' in c]
    assert sum('QQQ' in c for c in yahoo_calls) == 8 and sum('TLT' in c for c in yahoo_calls) == 2  # backoff only once


def test_splice_refuses_a_bad_seam_or_no_new_day(monkeypatch):
    monkeypatch.setenv('TIINGO_API_KEY', 'test-token')
    clock = SimpleNamespace(time=lambda: datetime(2026, 12, 28, 22, tzinfo=timezone.utc).timestamp(), sleep=lambda s: None)
    old = {'bars': [['2026-12-23', 52., 53., 51., 52., 8]], 'dividends': [], 'splits': []}
    data.save({'symbols': {'QQQ': old, '^IRX': old}})
    with pytest.raises(data.DataMissing, match='does not meet'):
        data.fetch(['SPY', 'QQQ'], refusing(tiingo_rows(['2026-12-23', '2026-12-24'], [55., 56.]), []), clock)
    with pytest.raises(data.DataMissing, match='no session after'):
        data.fetch(['SPY', 'QQQ'], refusing(tiingo_rows(['2026-12-23'], [52.]), []), clock)
    # A split after the last snapshot rescales the kept history instead of breaking the seam.
    spliced = data.splice(old, data.normalize_tiingo(tiingo_rows(['2026-12-23', '2026-12-24'], [52., 26.5], split=('2026-12-24', 2.0)), clock.time()))
    assert spliced['bars'][0][1:] == [26., 26.5, 25.5, 26., 16] and spliced['splits'] == [['2026-12-24', 2.0]]


def test_no_tiingo_key_keeps_the_old_failure(monkeypatch):
    monkeypatch.delenv('TIINGO_API_KEY', raising=False)
    clock = SimpleNamespace(time=lambda: datetime(2026, 12, 28, 22, tzinfo=timezone.utc).timestamp(), sleep=lambda s: None)
    with pytest.raises(data.DataMissing, match='3 retries'):
        data.fetch(['SPY', 'QQQ'], refusing([], []), clock)
