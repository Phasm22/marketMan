import numpy as np
import pandas as pd
import pytest

from desk import data, goals, strategy


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv('DESK_STATE', str(tmp_path/'state'))


def synthetic(T=1000, symbols=('AAA', 'BBB', 'SPY'), seed=183, volatility=.006):
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range('2000-01-03', periods=T).strftime('%Y-%m-%d').tolist()
    snapshot = {'symbols': {}}
    for symbol in symbols:
        overnight = rng.normal(.00005, volatility/2, T)
        intraday = rng.normal(.0001, volatility, T)
        close = 100 * np.exp(np.cumsum(overnight+intraday))
        opens = close / np.exp(intraday)
        bars = [[day, round(o, 4), round(max(o, c)*1.005, 4), round(min(o, c)*.995, 4), round(c, 4), 100000+i] for i, (day, o, c) in enumerate(zip(dates, opens, close))]
        snapshot['symbols'][symbol] = {'bars': bars, 'dividends': [], 'splits': []}
    snapshot['symbols']['^IRX'] = {'bars': [[d, 3., 3., 3., 3., 0] for d in dates], 'dividends': [], 'splits': []}
    return snapshot


@pytest.fixture
def snapshot():
    return synthetic()


@pytest.fixture
def spec():
    return strategy.Strategy.model_validate({'name': 'fixture', 'universe': [{'symbol': 'AAA', 'reason': 'synthetic'}],
        'indicators': {}, 'entry': 'close > 0', 'exits': {'max_days': 4}})


@pytest.fixture
def goal(tmp_path, spec):
    path = tmp_path/'strategy.yaml'
    import yaml
    path.write_text(yaml.safe_dump(spec.model_dump()))
    return goals.Goal.model_validate({'id': 'G-test', 'title': 'Test', 'hypothesis': 'A testable claim', 'strategy': str(path),
        'claimed_edge_bps': 20, 'idle': 'cash', 'cost_bps': 5, 'trial_budget': 2,
        'windows': {'in_sample': ['2000-01-03', '2001-12-31'], 'holdout': ['2002-01-01', '2003-10-31']}})


@pytest.fixture
def panel(snapshot):
    dates = snapshot['symbols']['SPY']['bars']
    return data.panel(snapshot, ['AAA', 'BBB'], dates[0][0], dates[-1][0])
