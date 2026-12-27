"""`desk` command line. Subcommands arrive card by card (docs/desk/SPEC.md, Build plan)."""

from __future__ import annotations

import argparse
import sys

from . import __version__


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="desk", description="Paper-only trading desk")
    parser.add_argument("--version", action="version", version=f"desk {__version__}")
    parser.parse_args(argv)
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
