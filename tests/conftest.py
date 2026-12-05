"""Shell tests that run the CLI with a trimmed environment still find Python 3.12 or newer.

The CLI looks for an interpreter itself (src/shell/lib/common.sh) on PATH, and a
trimmed PATH has none of 3.12 or newer. The test run already has one, so every
child process that gets an explicit environment is handed it, unless a test
sets its own.
"""

import os
import subprocess
import sys

os.environ.setdefault("TRACKMANIA_MAC_PYTHON", sys.executable)

PYTHON = os.environ["TRACKMANIA_MAC_PYTHON"]
_popen_init = subprocess.Popen.__init__


def _popen_init_with_python(self, *args, **kwargs):
    env = kwargs.get("env")
    if env is not None and "TRACKMANIA_MAC_PYTHON" not in env:
        kwargs["env"] = dict(env, TRACKMANIA_MAC_PYTHON=PYTHON)
    _popen_init(self, *args, **kwargs)


subprocess.Popen.__init__ = _popen_init_with_python  # type: ignore[method-assign]
