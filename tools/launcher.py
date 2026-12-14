"""Entry point used when freezing the app into an executable."""

import sys

from acpatches.gui.app import main

if __name__ == "__main__":
    sys.exit(main())
