"""Strict strategy schema, a small expression parser, and causal indicators."""
import re
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_serializer, model_validator
import yaml

from .common import digest


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)


class Symbol(Strict):
    symbol: str = Field(min_length=1, pattern=r'^[A-Z0-9.^=-]+$')
    reason: str = Field(min_length=1)
    hindsight: bool = False


class Indicator(Strict):
    fn: Literal['sma', 'ema', 'rsi', 'atr', 'highest', 'lowest', 'ret', 'volume_z']
    args: list[str | int | float] = Field(default_factory=list)


class Exits(Strict):
    signal: str | None = None
    target: float | None = Field(default=None, gt=0)
    stop: float | None = Field(default=None, gt=0, lt=1)
    atr_trail: float | None = Field(default=None, gt=0)
    max_days: int | None = Field(default=None, ge=1)

    @model_validator(mode='after')
    def present(self):
        if not any(v is not None for v in self.model_dump().values()):
            raise ValueError('at least one exit is required')
        return self


class Rotation(Strict):
    """Cross-sectional top-N rotation: rank the universe by trailing return at each rebalance close."""
    lookback: int = Field(ge=1)
    top: int = Field(ge=1)
    rebalance_days: int = Field(ge=1)
    floor: float = 0.0


class Strategy(Strict):
    name: str = Field(min_length=1)
    universe: list[Symbol] = Field(min_length=1)
    indicators: dict[str, Indicator] = Field(default_factory=dict)
    entry: str | None = None
    exits: Exits | None = None
    rotation: Rotation | None = None

    @model_serializer(mode='wrap')
    def _omit_absent(self, handler):
        # Legacy strategies must dump (and so hash and replay) exactly as before rotation existed.
        data = handler(self)
        for key in ('entry', 'exits', 'rotation'):
            if data.get(key) is None:
                data.pop(key, None)
        return data

    @model_validator(mode='before')
    @classmethod
    def keys_absent_with_rotation(cls, values):
        # `entry: null` / `exits: null` are not "omitted": with rotation the keys themselves must be absent.
        if isinstance(values, dict) and values.get('rotation') is not None:
            present = [k for k in ('entry', 'exits') if k in values]
            if present:
                raise ValueError(f'rotation replaces entry and exits: omit the key(s) {present}, even as null')
        return values

    @model_validator(mode='after')
    def valid(self):
        if len({s.symbol for s in self.universe}) != len(self.universe):
            raise ValueError('duplicate universe symbol')
        names = set(self.indicators) | {'open', 'high', 'low', 'close', 'volume'}
        if any(not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*', n) or n in {'open', 'high', 'low', 'close', 'volume', 'and', 'or', 'not'} for n in self.indicators):
            raise ValueError('invalid or reserved indicator name')
        if self.rotation is not None:
            if self.entry is not None or self.exits is not None:
                raise ValueError('rotation replaces entry and exits: omit them')
            if len(self.universe) <= self.rotation.top:
                raise ValueError('rotation universe must have more than top symbols')
        elif self.entry is None or self.exits is None:
            raise ValueError('entry and exits are required without rotation')
        if self.entry is not None:
            parse(self.entry, names)
        if self.exits is not None and self.exits.signal:
            parse(self.exits.signal, names)
        for item in self.indicators.values():
            arguments(item)
        return self

    @property
    def id(self):
        return 'S-' + digest(self.model_dump())[:8]

    @property
    def symbols(self):
        return [s.symbol for s in self.universe]


def load(path):
    return Strategy.model_validate(yaml.safe_load(Path(path).read_text()))


class Parser:
    def __init__(self, text, names):
        self.tokens = []
        while text.strip():
            match = re.match(r'\s*(\d+(?:\.\d*)?(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?|[A-Za-z_][A-Za-z_0-9]*|<=|>=|==|!=|[()+*/<>-])', text)
            if not match:
                raise ValueError(f'invalid expression near {text[:30]!r}')
            self.tokens.append(match[1])
            text = text[match.end():]
        self.tokens.append('END')
        self.i, self.names = 0, names

    def take(self, token):
        if self.tokens[self.i] == token:
            self.i += 1
            return True
        return False

    def level(self, n=0):
        levels = [('or',), ('and',), ('<', '>', '<=', '>=', '==', '!='), ('+', '-'), ('*', '/')]
        if n == 2 and self.take('not'):
            return ('not', self.level(2))
        if n == 2:
            left, result = self.level(3), None
            while self.tokens[self.i] in levels[2]:
                op = self.tokens[self.i]
                self.i += 1
                right = self.level(3)
                term = (op, left, right)
                result = ('and', result, term) if result is not None else term
                left = right
            return result if result is not None else left
        if n < len(levels):
            left = self.level(n + 1)
            while self.tokens[self.i] in levels[n]:
                op = self.tokens[self.i]
                self.i += 1
                left = (op, left, self.level(n + 1))
            return left
        if self.take('-'):
            return ('neg', self.level(n))
        if self.take('+'):
            return self.level(n)
        if self.take('('):
            value = self.level()
            if not self.take(')'):
                raise ValueError('missing closing parenthesis')
            return value
        token = self.tokens[self.i]
        self.i += 1
        if token in self.names:
            return ('name', token)
        try:
            value = float(token)
            if not np.isfinite(value):
                raise ValueError()
            return ('number', value)
        except ValueError:
            raise ValueError(f'unknown expression name {token!r}') from None


def parse(text, names):
    parser = Parser(text, names)
    tree = parser.level()
    if parser.tokens[parser.i] != 'END':
        raise ValueError(f'unexpected token {parser.tokens[parser.i]!r}')
    return tree


def truth(value):
    return np.isfinite(value) & (np.asarray(value) != 0)


def expression(tree, values):
    op, *children = tree
    if op == 'name':
        return values[children[0]]
    if op == 'number':
        return children[0]
    a = expression(children[0], values)
    if op == 'not':
        return ~truth(a)
    if op == 'neg':
        return -a
    b = expression(children[1], values)
    with np.errstate(all='ignore'):
        if op in ('<', '>', '<=', '>=', '==', '!='):
            compare = {'<': np.less, '>': np.greater, '<=': np.less_equal, '>=': np.greater_equal, '==': np.equal, '!=': np.not_equal}[op]
            # A close exactly on its average is a tie; float noise must not decide a trade.
            tie = np.isclose(a, b, rtol=1e-9, atol=1e-12)
            return np.isfinite(a) & np.isfinite(b) & np.where(tie, op in ('<=', '>=', '=='), compare(a, b))
        if op == 'and':
            return truth(a) & truth(b)
        if op == 'or':
            return truth(a) | truth(b)
        return {'+': np.add, '-': np.subtract, '*': np.multiply, '/': np.divide}[op](a, b)


def arguments(indicator):
    args = indicator.args
    source = 'volume' if indicator.fn == 'volume_z' else 'close'
    if args and isinstance(args[0], str):
        source, args = args[0], args[1:]
    if source not in {'open', 'high', 'low', 'close', 'volume'} or len(args) != 1 or isinstance(args[0], bool) or int(args[0]) != args[0] or args[0] <= 0:
        raise ValueError('indicator args must be [positive period] or [OHLCV source, positive period]')
    return source, int(args[0])


def indicator(df, spec):
    source, n = arguments(spec)
    x, fn = df[source], spec.fn
    if fn == 'sma':
        return x.rolling(n).mean()
    if fn == 'ema':
        return x.ewm(span=n, adjust=False).mean()
    if fn == 'rsi':
        delta = x.diff()
        up = delta.clip(lower=0).ewm(alpha=1/n, adjust=False).mean()
        down = (-delta.clip(upper=0)).ewm(alpha=1/n, adjust=False).mean()
        return (100 - 100 / (1 + up / down)).where((up + down) != 0, 50)
    if fn == 'atr':
        tr = pd.concat([df.high - df.low, (df.high - df.close.shift()).abs(), (df.low - df.close.shift()).abs()], axis=1).max(axis=1)
        return tr.ewm(alpha=1/n, adjust=False).mean()
    if fn == 'highest':
        return x.rolling(n).max()
    if fn == 'lowest':
        return x.rolling(n).min()
    if fn == 'ret':
        return x / x.shift(n) - 1
    return (x - x.rolling(n).mean()) / x.rolling(n).std(ddof=0)


def trailing_return(df, lookback):
    """`ret(lookback)` of the as-of close, exactly as `signals` evaluates the `ret` indicator (NaN before `lookback` sessions)."""
    scale = df['asof_factor'].to_numpy() if 'asof_factor' in df else np.ones(len(df))
    causal = df.copy()
    causal['close'] = df.get('raw_close', df['close']).to_numpy() / scale
    return indicator(causal, Indicator(fn='ret', args=[int(lookback)])).to_numpy()


def signals(df, strategy):
    values = {name: df[name].to_numpy() for name in ('open', 'high', 'low', 'close', 'volume')}
    # Forward-adjusted inputs depend only on dividends already ex on that date.
    # Put degree-one indicators back in the decision date's price units. This
    # matches an as-of back adjustment without letting future events rescale it.
    scale = df['asof_factor'].to_numpy() if 'asof_factor' in df else np.ones(len(df))
    causal = df.copy()
    for name in ('open', 'high', 'low', 'close'):
        values[name] = df.get('raw_' + name, df[name]).to_numpy()
        causal[name] = values[name] / scale
    for name, spec in strategy.indicators.items():
        value = indicator(causal, spec).to_numpy()
        source, _ = arguments(spec)
        if spec.fn == 'atr' or (source != 'volume' and spec.fn in ('sma', 'ema', 'highest', 'lowest')):
            value = value * scale
        values[name] = value
    def evaluate(text):
        result = truth(expression(parse(text, values), values)) if text else False
        return np.broadcast_to(result, len(df)).copy()
    return evaluate(strategy.entry), evaluate(strategy.exits.signal)
