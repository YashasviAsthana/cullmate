"""cullmate: local photo aggregator and selection helper."""

import sys
from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("cullmate")
except PackageNotFoundError:  # running from a source tree without an install
    __version__ = "0.0.0+unknown"


def main() -> None:
    from .cli import main as _main

    sys.exit(_main())
