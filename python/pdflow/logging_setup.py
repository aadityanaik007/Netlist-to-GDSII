"""Centralised logging configuration.

Every entry point calls :func:`configure_logging` exactly once. Library modules
never configure logging themselves -- they only ever call
``logging.getLogger(__name__)``.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

_LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)-22s %(message)s"
_DATE_FORMAT = "%H:%M:%S"


def configure_logging(
    verbose: bool = False,
    log_file: Path | None = None,
) -> None:
    """Install a console handler (and optionally a file handler) on the root logger.

    Args:
        verbose: emit DEBUG records instead of INFO.
        log_file: if given, additionally tee all records to this file. Parent
            directories are created as needed.
    """
    level = logging.DEBUG if verbose else logging.INFO

    root = logging.getLogger()
    root.setLevel(level)
    # Idempotent: repeated calls (e.g. from tests) must not stack handlers.
    for handler in list(root.handlers):
        root.removeHandler(handler)

    formatter = logging.Formatter(_LOG_FORMAT, datefmt=_DATE_FORMAT)

    console = logging.StreamHandler(stream=sys.stderr)
    console.setLevel(level)
    console.setFormatter(formatter)
    root.addHandler(console)

    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
