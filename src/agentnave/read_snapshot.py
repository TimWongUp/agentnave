"""Share small settings-file reads within one seat-selection request.

A seat pick reads the same App files (seats, members, accounts, quota, health, T3 caches) once
for each seat or candidate. Inside a `shared_reads` scope each file is read from disk at most
once per reader; the snapshot is dropped as the scope ends, so nothing outlives the request.
Readers only share raw text, so every caller still parses its own fresh copy.
"""

from __future__ import annotations

import functools
import inspect
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast


@dataclass
class _Snapshot:
    reads: dict[tuple[Callable[[Path], object], Path], object] = field(default_factory=lambda: {})
    open: bool = True


_CURRENT: ContextVar[_Snapshot | None] = ContextVar("agentnave_read_snapshot", default=None)


@contextmanager
def shared_reads() -> Generator[None]:
    """Share reads until the outermost scope ends; nested scopes join it."""
    current = _CURRENT.get()
    if current is not None and current.open:
        yield
        return
    snapshot = _Snapshot()
    token = _CURRENT.set(snapshot)
    try:
        yield
    finally:
        # A task created inside the scope copies the context; closing keeps it off the snapshot.
        snapshot.open = False
        snapshot.reads.clear()
        _CURRENT.reset(token)


def scoped[**P, R](function: Callable[P, R]) -> Callable[P, R]:
    """Run a sync or async request entry point inside shared_reads."""
    if inspect.iscoroutinefunction(function):
        call = cast(Callable[P, Awaitable[object]], function)

        @functools.wraps(function)
        async def run_async(*args: P.args, **kwargs: P.kwargs) -> object:
            with shared_reads():
                return await call(*args, **kwargs)

        return cast(Callable[P, R], run_async)

    @functools.wraps(function)
    def run(*args: P.args, **kwargs: P.kwargs) -> R:
        with shared_reads():
            return function(*args, **kwargs)

    return run


def read_utf8(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def shared[T](path: Path, read: Callable[[Path], T]) -> T:
    """read(path), at most once per scope; a failure is raised again on each later call."""
    snapshot = _CURRENT.get()
    if snapshot is None or not snapshot.open:
        return read(path)
    key = (cast(Callable[[Path], object], read), path)
    if key not in snapshot.reads:
        try:
            snapshot.reads[key] = read(path)
        except (OSError, ValueError) as exc:
            snapshot.reads[key] = exc
    found = snapshot.reads[key]
    if isinstance(found, (OSError, ValueError)):
        raise found.with_traceback(None)
    return cast(T, found)
