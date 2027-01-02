# Coder rules

## behavior-bug

Trace each diagnosis to the inputs the code uses, distinguishing the cash book passed to `null()` by `desk/evaluate.py`’s `assess()` from idle sleeves parked in SPY by `desk/engine.py`’s `simulate()` in benchmark mode.

Source: PR #12

## docs-accuracy

Check documentation against current sources, using simulated power in `desk/evaluate.py`’s `power()` for current behavior and matching copied generated artifacts byte for byte.

Source: PR #9, PR #12

## spec-mismatch

Specify inputs and decisions precisely enough to reproduce each signal, fill or gate and to verify what the seat sees in `quant/seat.py`’s `brief()`.

Source: PR #9, PR #10, PR #12

## unsupported-claim

Cite a reviewer-accessible source that supports each exact figure, hash or attributed requirement at the stated precision and in the original context.

Source: PR #12
