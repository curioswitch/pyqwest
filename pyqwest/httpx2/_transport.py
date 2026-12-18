from __future__ import annotations

from typing import TYPE_CHECKING

import httpx2

from pyqwest._httpx_shared import (
    AsyncIteratorByteStreamMixin,
    AsyncPyqwestTransportMixin,
    IteratorByteStreamMixin,
    PyqwestTransportMixin,
)

if TYPE_CHECKING:
    from pyqwest import Response, SyncResponse, SyncTransport, Transport


class ObjectsFactory:
    byte_stream = httpx2.ByteStream
    sync_byte_stream = httpx2.SyncByteStream
    async_byte_stream = httpx2.AsyncByteStream

    def async_response(
        self, response: Response, deadline: float | None
    ) -> httpx2.Response:
        def get_trailers() -> httpx2.Headers:
            return httpx2.Headers(tuple(response.trailers.items()))

        return httpx2.Response(
            status_code=response.status,
            headers=httpx2.Headers(tuple(response.headers.items())),
            stream=AsyncIteratorByteStream(self, response, deadline),
            extensions={"get_trailers": get_trailers},
        )

    def sync_response(self, response: SyncResponse) -> httpx2.Response:
        def get_trailers() -> httpx2.Headers:
            return httpx2.Headers(tuple(response.trailers.items()))

        return httpx2.Response(
            status_code=response.status,
            headers=httpx2.Headers(tuple(response.headers.items())),
            stream=IteratorByteStream(self, response),
            extensions={"get_trailers": get_trailers},
        )

    def stream_consumed(self) -> Exception:
        return httpx2.StreamConsumed()

    def too_many_redirects(self, request: httpx2.Request, msg: str) -> Exception:
        return httpx2.TooManyRedirects(msg, request=request)

    def unsupported_protocol(self, request: httpx2.Request, msg: str) -> Exception:
        return httpx2.UnsupportedProtocol(msg, request=request)

    def connect_timeout(self, request: httpx2.Request | None, msg: str) -> Exception:
        return httpx2.ConnectTimeout(msg, request=request)

    def connect_error(self, request: httpx2.Request | None, msg: str) -> Exception:
        return httpx2.ConnectError(msg, request=request)

    def read_timeout(self, request: httpx2.Request | None, msg: str) -> Exception:
        return httpx2.ReadTimeout(msg, request=request)

    def local_protocol_error(
        self, request: httpx2.Request | None, msg: str
    ) -> Exception:
        return httpx2.LocalProtocolError(msg, request=request)

    def read_error(self, request: httpx2.Request | None, msg: str) -> Exception:
        return httpx2.ReadError(msg, request=request)

    def decoding_error(self, request: httpx2.Request | None, msg: str) -> Exception:
        return httpx2.DecodingError(msg, request=request)

    def write_error(self, request: httpx2.Request | None, msg: str) -> Exception:
        return httpx2.WriteError(msg, request=request)

    def remote_protocol_error(
        self, request: httpx2.Request | None, msg: str
    ) -> Exception:
        return httpx2.RemoteProtocolError(msg, request=request)


class AsyncPyqwestTransport(
    AsyncPyqwestTransportMixin[httpx2.Request, httpx2.Response],
    httpx2.AsyncBaseTransport,
):
    """An httpx2 transport implementation that delegates to pyqwest.

    This can be used with any existing code using httpx2.AsyncClient, and will enable
    use of bidirectional streaming and response trailers.

    By default, [pyqwest.HTTPTransport][] follows redirects internally. To have
    httpx2 handle it instead, for example to set `response.history`, configure
    the pyqwest transport with `follow_redirects=False`.

    httpx2's per-phase timeouts are approximated, not honored individually: the
    underlying transport supports a single operation timeout, which is taken as
    the larger of the `read` and `write` timeouts, so `timeout=5` bounds the
    whole request to 5 seconds. A phase explicitly set to `None` means no limit
    and disables the operation timeout. The `connect` timeout is configured on
    the pyqwest transport instead, and `pool` is ignored.
    """

    def __init__(self, transport: Transport) -> None:
        """Creates a new AsyncPyQwestTransport.

        Args:
            transport: The pyqwest transport to delegate requests to.
        """
        AsyncPyqwestTransportMixin.__init__(self, transport, factory=ObjectsFactory())


class AsyncIteratorByteStream(
    AsyncIteratorByteStreamMixin[httpx2.Request, httpx2.Response],
    httpx2.AsyncByteStream,
):
    pass


class PyqwestTransport(
    PyqwestTransportMixin[httpx2.Request, httpx2.Response], httpx2.BaseTransport
):
    """An httpx2 transport implementation that delegates to pyqwest.

    This can be used with any existing code using httpx2.Client, and will enable
    use of bidirectional streaming and response trailers.

    By default, [pyqwest.SyncHTTPTransport][] follows redirects internally. To have
    httpx2 handle it instead, for example to set `response.history`, configure
    the pyqwest transport with `follow_redirects=False`.

    httpx2's per-phase timeouts are approximated, not honored individually: the
    underlying transport supports a single operation timeout, which is taken as
    the larger of the `read` and `write` timeouts, so `timeout=5` bounds the
    whole request to 5 seconds. A phase explicitly set to `None` means no limit
    and disables the operation timeout. The `connect` timeout is configured on
    the pyqwest transport instead, and `pool` is ignored.
    """

    def __init__(self, transport: SyncTransport) -> None:
        """Creates a new PyQwestTransport.

        Args:
            transport: The pyqwest transport to delegate requests to.
        """
        PyqwestTransportMixin.__init__(self, transport, factory=ObjectsFactory())


class IteratorByteStream(
    IteratorByteStreamMixin[httpx2.Request, httpx2.Response], httpx2.SyncByteStream
):
    pass
