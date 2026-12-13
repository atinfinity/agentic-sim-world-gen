"""Progress lines for a long command: off unless a command turns it on, so MCP and library calls print nothing.
Lines go to stderr; stdout stays what the command prints."""
from __future__ import annotations

import contextlib
import sys
from collections.abc import Iterator

_on = False


@contextlib.contextmanager
def enabled(on: bool = True) -> Iterator[None]:
    global _on
    prev, _on = _on, on
    try:
        yield
    finally:
        _on = prev


def say(msg: str) -> None:
    if _on:
        print(msg, file=sys.stderr, flush=True)


def stage(n: int, total: int, what: str) -> None:
    say(f"[{n}/{total}] {what}")


def item(i: int, total: int, name: str) -> None:
    say(f"  ({i}/{total}) {name}")
