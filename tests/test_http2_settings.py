from __future__ import annotations

import contextlib
import time

import anyio
import pytest

from pyqwest import (
    HTTP2Settings,
    HTTPTransport,
    HTTPVersion,
    Request,
    SyncHTTPTransport,
    SyncRequest,
)

pytestmark = [
    pytest.mark.parametrize("http_scheme", ["http"], indirect=True),
    pytest.mark.parametrize("http_version", ["h2"], indirect=True),
]

LARGE_BODY_SIZE = 8 * 1024 * 1024


# Response data the application has not read holds the connection's flow
# control window, so unread responses must not be able to fill it and stall
# every other stream on the connection. The large responses are not read at
# all, since reading releases window that the server may then spend on either
# stream.
@pytest.mark.anyio
async def test_unread_responses_do_not_block_connection(url: str) -> None:
    async with (
        HTTPTransport(http_version=HTTPVersion.HTTP2) as transport,
        contextlib.AsyncExitStack() as stack,
    ):
        for _ in range(3):
            res = await transport.execute(
                Request("GET", f"{url}/bytes?size={LARGE_BODY_SIZE}")
            )
            stack.push_async_callback(res.aclose)
            assert res.status == 200
        # Let the server fill the windows of the unread responses.
        await anyio.sleep(0.5)

        with anyio.fail_after(5):
            async with await transport.execute(
                Request("GET", f"{url}/bytes?size=1024")
            ) as res:
                content = b"".join([chunk async for chunk in res.content])
        assert len(content) == 1024


def test_sync_unread_responses_do_not_block_connection(url: str) -> None:
    with (
        SyncHTTPTransport(http_version=HTTPVersion.HTTP2, timeout=5) as transport,
        contextlib.ExitStack() as stack,
    ):
        for _ in range(3):
            res = stack.enter_context(
                transport.execute_sync(
                    SyncRequest("GET", f"{url}/bytes?size={LARGE_BODY_SIZE}")
                )
            )
            assert res.status == 200
        # Let the server fill the windows of the unread responses.
        time.sleep(0.5)

        with transport.execute_sync(
            SyncRequest("GET", f"{url}/bytes?size=1024")
        ) as res:
            content = b"".join(res.content)
        assert len(content) == 1024


# A connection window no larger than the stream window lets a single unread
# response hold the whole connection, which shows the settings are applied.
@pytest.mark.anyio
async def test_connection_window_size(url: str) -> None:
    settings = HTTP2Settings(
        stream_window_size=1024 * 1024, connection_window_size=1024 * 1024
    )
    async with (
        HTTPTransport(
            http_version=HTTPVersion.HTTP2, http2_settings=settings
        ) as transport,
        await transport.execute(
            Request("GET", f"{url}/bytes?size={LARGE_BODY_SIZE}")
        ) as res,
    ):
        assert res.status == 200
        await anyio.sleep(0.5)

        with anyio.move_on_after(1) as scope:
            async with await transport.execute(
                Request("GET", f"{url}/bytes?size=1024")
            ) as blocked:
                async for _ in blocked.content:
                    pass
        assert scope.cancelled_caught


def test_sync_connection_window_size(url: str) -> None:
    settings = HTTP2Settings(
        stream_window_size=1024 * 1024, connection_window_size=1024 * 1024
    )
    with (
        SyncHTTPTransport(
            http_version=HTTPVersion.HTTP2, http2_settings=settings, timeout=2
        ) as transport,
        transport.execute_sync(
            SyncRequest("GET", f"{url}/bytes?size={LARGE_BODY_SIZE}")
        ) as res,
    ):
        assert res.status == 200
        time.sleep(0.5)

        with (
            pytest.raises(TimeoutError),
            transport.execute_sync(
                SyncRequest("GET", f"{url}/bytes?size=1024")
            ) as blocked,
        ):
            b"".join(blocked.content)
