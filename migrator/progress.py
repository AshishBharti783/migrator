"""In-memory progress + log state, shared between the background migration
thread and the web server's status/SSE endpoints. Single-process, single
admin use — no need for Redis/etc.
"""

from __future__ import annotations

import logging
import queue
import threading
import time

_lock = threading.Lock()
_state = {
    "running": False,
    "started_at": None,
    "finished_at": None,
    "current_user": None,
    "users_total": 0,
    "users_done": 0,
    "fatal_error": None,
}

_log_queue: "queue.Queue[str]" = queue.Queue(maxsize=5000)
_log_history: list[str] = []
_LOG_HISTORY_LIMIT = 1000


class QueueLogHandler(logging.Handler):
    def emit(self, record):
        msg = self.format(record)
        with _lock:
            _log_history.append(msg)
            if len(_log_history) > _LOG_HISTORY_LIMIT:
                del _log_history[: len(_log_history) - _LOG_HISTORY_LIMIT]
        try:
            _log_queue.put_nowait(msg)
        except queue.Full:
            pass


def install_log_handler():
    handler = QueueLogHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
    logging.getLogger("migrator").addHandler(handler)


def get_state() -> dict:
    with _lock:
        return dict(_state)


def update_state(**kwargs):
    with _lock:
        _state.update(kwargs)


def reset_state(users_total: int):
    with _lock:
        _state.update(
            running=True,
            started_at=time.time(),
            finished_at=None,
            current_user=None,
            users_total=users_total,
            users_done=0,
            fatal_error=None,
        )
    with _lock:
        _log_history.clear()


def get_log_history() -> list[str]:
    with _lock:
        return list(_log_history)


def log_stream():
    """Generator yielding new log lines as they arrive (for SSE)."""
    while True:
        try:
            line = _log_queue.get(timeout=1.0)
            yield line
        except queue.Empty:
            yield None
