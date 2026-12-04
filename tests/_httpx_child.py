"""Runs requests through one httpx adapter with the other library unimportable,
for `test_httpx`.

Takes the adapter's library, httpx or httpx2, as an argument and prints the
echoed request content.
"""

from __future__ import annotations

import asyncio
import importlib
import sys
from typing import TYPE_CHECKING

library = sys.argv[1]
# A None entry makes importing the other library raise ModuleNotFoundError.
sys.modules["httpx2" if library == "httpx" else "httpx"] = None  # ty: ignore[invalid-assignment]

from pyqwest.testing import ASGITransport, WSGITransport  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterable
    from wsgiref.types import StartResponse, WSGIEnvironment

    from asgiref.typing import ASGIReceiveCallable, ASGISendCallable, Scope

lib = importlib.import_module(library)
adapter = importlib.import_module(f"pyqwest.{library}")


async def echo_app(
    scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable
) -> None:
    if scope["type"] != "http":
        return
    content = b""
    while True:
        message = await receive()
        if message["type"] == "http.request":
            content += message.get("body", b"")
            if not message.get("more_body", False):
                break
    await send(
        {"type": "http.response.start", "status": 200, "headers": [], "trailers": False}
    )
    await send({"type": "http.response.body", "body": content, "more_body": False})


def sync_echo_app(
    environ: WSGIEnvironment, start_response: StartResponse
) -> Iterable[bytes]:
    start_response("200 OK", [])
    return [environ["wsgi.input"].read()]


async def async_content() -> AsyncIterator[bytes]:
    yield b"hel"
    yield b"lo"


async def main() -> list[str]:
    transport = adapter.AsyncPyqwestTransport(ASGITransport(echo_app))
    async with lib.AsyncClient(transport=transport) as client:
        buffered = await client.post("http://localhost/", content=b"hello")
        streamed = await client.post("http://localhost/", content=async_content())
    return [buffered.text, streamed.text]


def sync_main() -> list[str]:
    transport = adapter.PyqwestTransport(WSGITransport(sync_echo_app))
    with lib.Client(transport=transport) as client:
        buffered = client.post("http://localhost/", content=b"hello")
        streamed = client.post("http://localhost/", content=iter([b"hel", b"lo"]))
    return [buffered.text, streamed.text]


if __name__ == "__main__":
    # Prints a single word only if every request echoed its content.
    print(*set(asyncio.run(main()) + sync_main()))  # noqa: T201
