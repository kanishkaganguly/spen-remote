"""Allow running via `python3 -m spen_remote`."""

import sys

from .main import main

if __name__ == "__main__":
    sys.exit(main())
