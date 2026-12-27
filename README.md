# marketMan → desk

A paper-only trading desk. Each goal is a hypothesis scored against what it has to beat: buy and hold, an
exposure-matched hold, a matched random-entry null, drawdown and an overfit guard, all after costs. Several goals
run at once, each with its own ledger of runs, and every number traces back to a run id that `desk replay`
reproduces. No live broker, no real orders.

Design: [docs/desk/SPEC.md](docs/desk/SPEC.md). The 2025 signal generator lives in [legacy/](legacy/).

```bash
pip install -e ".[dev]"
pytest
desk --help
```

MIT licensed.
