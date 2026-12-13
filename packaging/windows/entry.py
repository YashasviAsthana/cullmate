"""What cullmate.exe runs: the same command line as everywhere else. A double-click opens the home screen."""

import multiprocessing
import sys


def main() -> int:
    from cullmate.cli import main as cli

    code = cli()
    if code and len(sys.argv) == 1:
        # Started with a double-click: Windows closes the window at once, and the message with it.
        input("\ncullmate could not start. The reason is above. Press Enter to close this window.")
    return code


if __name__ == "__main__":
    multiprocessing.freeze_support()  # the photo readers are child processes of this same exe
    sys.exit(main())
