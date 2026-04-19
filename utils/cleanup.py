import logging
import os
from pathlib import Path
from typing import Iterable

logger = logging.getLogger(__name__)


def safe_unlink(path: str | os.PathLike | None) -> None:
    """Delete a file, swallowing and logging any errors.

    Cleanup must never mask the original exception in a finally block.
    """
    if path is None:
        return
    try:
        Path(path).unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Failed to delete %s: %s", path, exc)


def safe_unlink_all(paths: Iterable[str | os.PathLike | None]) -> None:
    for path in paths:
        safe_unlink(path)
