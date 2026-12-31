# Pressure test, 2026-12-27

Throwaway scripts that attacked the first version of the bars, kept so the numbers in `../SPEC.md` can be checked.
Scripts 1-4 share no code with `desk/`. Scripts 5 and 6 import it: `5_crosscheck_engine.py` imports four `desk` modules and opens the latest desk snapshot, to compare the engine with the prototype trade by trade; `6_power_gate.py` imports the engine and gate code and runs on synthetic data in a temporary state directory.

```bash
mkdir data data2
python docs/desk/pressure/fetch.py data SPY QQQ IWM TLT GLD EFA XLE XLF XLK NVDA AAPL MSFT %5EIRX
python docs/desk/pressure/fetch.py data2 SPY QQQ     # a second fetch, for the hash test
python docs/desk/pressure/2_bar_calibration.py       # run from the folder that holds data/
```

`python docs/desk/pressure/6_power_gate.py [--trials N]` needs no data folder: it builds synthetic snapshots with planted edges and measures the draft power gate's pass rate and the holdout test's power (SPEC-power.md).

G-002 is only ever scored on 2014-2021 here. Its holdout (2022 on) was left for the desk.
