"""The ``charmlint`` command: what to do when charmlint has the process to itself.

Most runs lint one small charm, so starting and stopping Python takes longer
than the linting. Both of the shortcuts here affect the whole process, which
is why they aren't in :mod:`charmlint._cli`, where a test or another program
calling ``main()`` would get them too.
"""

import gc

# Nothing that charmlint imports or builds needs the cyclic collector, and it
# would otherwise run several times before the first charm is read. So this has
# to come before the other imports.
gc.disable()

import os  # ruff: ignore[E402]
import sys  # ruff: ignore[E402]

from . import _cli  # ruff: ignore[E402]


def cli_entry() -> None:
    """Run the command line, and leave without tidying up.

    A normal exit frees every object one at a time, just before the operating
    system takes back all of the memory at once.
    """
    code = _cli.main()
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except OSError:
        # The reader has gone, as in ``charmlint | head``. Python has its own
        # way to report that, so leave it to a normal exit.
        sys.exit(code)
    os._exit(code)
