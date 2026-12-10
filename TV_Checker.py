"""Shortcut entry point: `python TV_Checker.py [folder]`.

Equivalent to `python -m tv_checker run [folder]`. See README.md for all options.
"""

import sys

from tv_checker.cli import main

if __name__ == "__main__":
    sys.exit(main())
