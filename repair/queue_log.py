"""Console events for the report queue and its worker."""

import json
import logging
from threading import Lock


_logger = logging.getLogger("repair.queue")
_configure_lock = Lock()


def configure_queue_logging() -> None:
    """Enable queue events without changing the application's root logger."""
    with _configure_lock:
        _logger.setLevel(logging.INFO)
        if not _logger.hasHandlers():
            handler = logging.StreamHandler()
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            _logger.addHandler(handler)


def queue_event(event: str, **fields: object) -> None:
    if _logger.isEnabledFor(logging.INFO):
        _logger.info("%s %s", event, json.dumps(fields, ensure_ascii=True, separators=(",", ":")))
