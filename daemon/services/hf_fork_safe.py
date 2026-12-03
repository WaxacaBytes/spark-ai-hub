"""Keep huggingface_hub from freezing the Hub when it starts a program.

huggingface_hub closes its shared HTTP client in every forked child, and that
close takes the connection pool's lock. uvloop starts programs with a plain
fork, so if another thread is talking to Hugging Face at that instant, the
child waits forever for a lock nobody in it can release, and the event loop
waits forever for the child (2026-12-02: the whole Hub stopped answering).
The child is about to become another program: it has nothing to close.
"""
from __future__ import annotations

import os


def install() -> None:
    from huggingface_hub.utils import _http

    def factory():
        client = _http.default_client_factory()
        owner, close = os.getpid(), client.close
        client.close = lambda: close() if os.getpid() == owner else None
        return client

    _http.set_client_factory(factory)
