"""Entry script of the standalone executable."""

import os
import sys

from bbtui.__main__ import main

# On Linux the bootloader points LD_LIBRARY_PATH at the bundled libraries. Restore the
# caller's value so that git and ssh load the system's own libraries.
original = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
if original is not None:
    os.environ["LD_LIBRARY_PATH"] = original
elif sys.platform == "linux":
    os.environ.pop("LD_LIBRARY_PATH", None)

sys.exit(main())
