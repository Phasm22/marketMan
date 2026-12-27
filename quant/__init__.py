"""Quant seat: a cloud model proposes the next strategy version for one goal.

It lives outside desk/ on purpose: the engine hash covers desk/*.py only, so the seat can change without touching
how anything is scored. It sees in-sample results only, writes nothing but a strategy file and a ledger iterate,
and stops when the goal's trial budget does.
"""
