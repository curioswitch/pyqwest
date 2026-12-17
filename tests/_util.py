from __future__ import annotations

import contextlib
import socket
import struct
import subprocess
import sys
import threading
import traceback
from collections.abc import AsyncIterator, Awaitable, Callable, Generator, Iterator
from pathlib import Path
from queue import Empty, Queue
from typing import Self

import anyio
import outcome
import pytest
import trio


async def hanging_body() -> AsyncIterator[bytes]:
    """A request body that never yields a chunk."""
    await anyio.Event().wait()
    yield b""


@contextlib.contextmanager
def raw_server(response: bytes, *, reset: bool = False) -> Generator[str]:
    """Serves `response` verbatim to a single request, then closes the connection.

    Passing `reset` closes with an RST rather than a FIN, which is the
    difference between a truncated response being a protocol violation and
    being a broken connection.
    """

    def handle(conn: socket.socket) -> None:
        conn.recv(65536)
        conn.sendall(response)
        if reset:
            # SO_LINGER with a zero timeout makes close() send RST rather
            # than FIN, so the peer sees a connection reset.
            conn.setsockopt(
                socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
            )

    with one_connection_server(handle) as url:
        yield url


@contextlib.contextmanager
def one_connection_server(handle: Callable[[socket.socket], None]) -> Generator[str]:
    """Runs `handle` on the first connection to a local port, then closes it."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]

    def serve() -> None:
        with listener, contextlib.closing(listener.accept()[0]) as conn:
            handle(conn)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}/"
    finally:
        thread.join(timeout=5)


# Responses that violate HTTP framing in some way. Each is served by
# `raw_server`, followed by a clean FIN.
NO_RESPONSE = b""
"""The server accepts the request then disconnects without responding."""

MALFORMED_STATUS_LINE = b"HTTP/1.1 boom\r\n\r\n"
"""The status line names a status that is not a number."""

GARBAGE_RESPONSE = b"this is not http\r\n\r\n"
"""Not an HTTP response at all."""

BAD_CHUNKED_FRAMING = (
    b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nZZZZ\r\nhello\r\n"
)
"""The chunk size is not hexadecimal."""

TRUNCATED_RESPONSE = b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\npartial"
"""Promises more body than is sent, so the close truncates the response."""

TRUNCATED_CHUNKED_RESPONSE = (
    b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nhello\r\n"
)
"""Ends without the terminating zero-length chunk."""

CORRUPT_GZIP_RESPONSE = (
    b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: 14\r\n\r\n"
    b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\x03\xff\xff\xff\xff"
)
"""A gzip header followed by a deflate block of the reserved type."""


class SyncRequestBody(Iterator[bytes]):
    _queue: Queue[bytes | None]

    def __init__(self) -> None:
        self._queue = Queue()
        self._closed = False
        self._pending_read = False

    def __iter__(self) -> Self:
        return self

    def __next__(self) -> bytes:
        if self._closed:
            raise StopIteration
        while True:
            self._pending_read = True
            try:
                item = self._queue.get(timeout=0.01)
                break
            except Empty:
                if self._closed:
                    item = None
                    break
        self._pending_read = False

        if item is None:
            raise StopIteration
        return item

    def put(self, item: bytes) -> None:
        self._queue.put(item)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._queue.put(None)


def run_child(script: str, *args: str, prints: str) -> None:
    """Runs `script` from this directory in a fresh interpreter.

    Fails unless it exits cleanly after printing only `prints`.
    """
    __tracebackhide__ = True
    proc = subprocess.run(  # noqa: S603
        [sys.executable, "-X", "faulthandler", Path(__file__).with_name(script), *args],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=60,
        check=False,
    )
    if proc.returncode != 0 or proc.stdout.split() != [prints]:
        pytest.fail(f"exit {proc.returncode}\nstdout: {proc.stdout!r}\n{proc.stderr}")


RUN_TIMEOUT = 30


def run_trio(main: Callable[..., Awaitable[object]], *args: object) -> object:
    """`trio.run(main, *args)`, failing with the run's stack instead of hanging
    if it never ends.
    """
    __tracebackhide__ = True
    result: list[outcome.Outcome[object]] = []
    thread = threading.Thread(
        target=lambda: result.append(outcome.capture(trio.run, main, *args)),
        daemon=True,
    )
    thread.start()
    thread.join(timeout=RUN_TIMEOUT)
    if not result:
        frame = sys._current_frames().get(thread.ident or 0)  # noqa: SLF001
        stack = "".join(traceback.format_stack(frame)) if frame else ""
        pytest.fail(f"trio run did not finish within {RUN_TIMEOUT} seconds\n{stack}")
    return result[0].unwrap()
