"""One MT5 connection per process, shared safely.

The MetaTrader5 Python package holds a single global connection per process. The autopilot
(trading terminal) and the terminal monitor (reads other terminals) run in the same GUI process,
so every user of the connection takes ``MT5_LOCK`` for its whole job, and the monitor always shuts
the connection down afterwards (the autopilot reconnects at the start of each cycle anyway).
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Iterator

MT5_LOCK = threading.RLock()


@contextmanager
def terminal_session(path: str, timeout_ms: int = 20_000) -> Iterator[object]:
    """Attach to an already running terminal at ``path`` (read-only use), then detach.

    Raises RuntimeError if the terminal cannot be attached. Never used to send orders.
    """
    import MetaTrader5 as mt5

    with MT5_LOCK:
        mt5.shutdown()
        if not mt5.initialize(path=path, timeout=timeout_ms):
            err = mt5.last_error()
            mt5.shutdown()
            raise RuntimeError(f"cannot attach to {path}: {err}")
        try:
            yield mt5
        finally:
            mt5.shutdown()
