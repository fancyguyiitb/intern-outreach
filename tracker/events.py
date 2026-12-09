"""Change notifications for the live UI (Server-Sent Events).

Anything that changes data calls bump(); every open browser tab is told at once and refetches.
Job log lines call bump_job(), which only refreshes the activity panel.
"""
from __future__ import annotations

import threading

_cond = threading.Condition()
_state = {"data": 0, "job": 0}


def bump() -> None:
    with _cond:
        _state["data"] += 1
        _cond.notify_all()


def bump_job() -> None:
    with _cond:
        _state["job"] += 1
        _cond.notify_all()


def snapshot() -> dict:
    with _cond:
        return dict(_state)


def wait(last: dict, timeout: float = 15.0) -> dict:
    """Block until something changed since `last` (or timeout). Returns the new state."""
    with _cond:
        _cond.wait_for(lambda: _state != last, timeout=timeout)
        return dict(_state)
