"""Put the project's `python/` directory on sys.path for the CLI scripts.

Keeps the scripts runnable straight from a clone (`python scripts/run_flow.py`)
without requiring an editable install or PYTHONPATH fiddling.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
_PACKAGE_ROOT = REPO_ROOT / "python"

if str(_PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(_PACKAGE_ROOT))
