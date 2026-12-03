"""Test package bootstrap.

The application resolves its data directory at import time, and several API
tests exercise real upload and indexing paths. Point the data directory at a
throwaway location *before* any app module is imported so a test run never writes
into the source tree. The directory is removed when the interpreter exits.

Run the suite with the backend directory as the top-level directory so this
module is imported first::

    python -m unittest discover -s tests -t .
"""

import atexit
import os
import shutil
import tempfile
from pathlib import Path

if not os.environ.get("COMPLIANCE_DATA_DIR"):
    _directory = Path(tempfile.mkdtemp(prefix="compliance-tests-"))
    os.environ["COMPLIANCE_DATA_DIR"] = str(_directory)
    atexit.register(shutil.rmtree, _directory, True)
