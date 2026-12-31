# marketMan → desk

A paper-only trading desk. Each goal is a hypothesis that has to answer two questions after costs: do its entries beat
random timing on the same symbols, and is it worth leaving an index fund for? Several goals run at once, and every number
traces to a run id that `desk replay` reproduces. The evaluator has to pass its own controls before any verdict counts.
No live broker, no real orders.

Design: [docs/desk/SPEC.md](docs/desk/SPEC.md). The 2025 signal generator lives in [legacy/](legacy/).

```bash
pip install -e ".[dev]"
pytest
desk snapshot take && desk calibrate
desk snapshot take --symbols XLU EWJ   # stage extra symbols for a goal not yet written (adds to the goals' set)
desk goal run G-002
desk status
desk-quant brief G-004   # what the quant seat would see next (in-sample results only)
```

The quant seat (`quant/`) proposes the next strategy version for goals listed in `quant/config.yaml`, under each
goal's trial budget. It sits outside the engine hash and cannot change how anything is scored.

MIT licensed.
