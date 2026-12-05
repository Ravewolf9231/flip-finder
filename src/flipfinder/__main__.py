"""`python -m flipfinder` opens the app. With arguments it acts as the command line."""

import sys

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:] or ["gui"]))
