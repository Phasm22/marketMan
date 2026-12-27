# Pressure test, 2026-12-27

Throwaway scripts that attacked the first version of the bars, kept so the numbers in `../SPEC.md` can be checked.
They share no code with `desk/`; `5_crosscheck_engine.py` uses that to compare the two implementations trade by trade.

```bash
mkdir data data2
python docs/desk/pressure/fetch.py data SPY QQQ IWM TLT GLD EFA XLE XLF XLK NVDA AAPL MSFT %5EIRX
python docs/desk/pressure/fetch.py data2 SPY QQQ     # a second fetch, for the hash test
python docs/desk/pressure/2_bar_calibration.py       # run from the folder that holds data/
```

G-002 is only ever scored on 2014-2021 here. Its holdout (2022 on) was left for the desk.
