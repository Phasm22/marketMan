"""Paper-only trading desk. Design: docs/desk/SPEC.md."""
import sys

# Importing or running the desk must not create caches in the checkout.
sys.dont_write_bytecode = True
__version__ = '0.1.0'
