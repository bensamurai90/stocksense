"""A small thread-safe TTL cache for blocking upstream calls.

The data functions run in worker threads (via asyncio.to_thread), so the cache
has to be safe across threads. Failed calls (exceptions) are never cached.
"""

from __future__ import annotations

import functools
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any, TypeVar

F = TypeVar("F", bound=Callable[..., Any])


def ttl_cache(seconds: int, maxsize: int = 256) -> Callable[[F], F]:
    def decorator(func: F) -> F:
        store: OrderedDict[tuple, tuple[float, Any]] = OrderedDict()
        lock = threading.Lock()

        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            key = (args, tuple(sorted(kwargs.items())))
            now = time.monotonic()
            with lock:
                hit = store.get(key)
                if hit is not None and now - hit[0] < seconds:
                    store.move_to_end(key)
                    return hit[1]
            value = func(*args, **kwargs)
            with lock:
                store[key] = (time.monotonic(), value)
                store.move_to_end(key)
                while len(store) > maxsize:
                    store.popitem(last=False)
            return value

        def cache_clear() -> None:
            with lock:
                store.clear()

        def peek(*args: Any, **kwargs: Any) -> tuple[bool, Any]:
            """(True, value) if a fresh cached value exists, else (False, None). Never calls func."""
            key = (args, tuple(sorted(kwargs.items())))
            with lock:
                hit = store.get(key)
                if hit is not None and time.monotonic() - hit[0] < seconds:
                    return True, hit[1]
            return False, None

        wrapper.cache_clear = cache_clear  # type: ignore[attr-defined]
        wrapper.peek = peek  # type: ignore[attr-defined]
        return wrapper  # type: ignore[return-value]

    return decorator
