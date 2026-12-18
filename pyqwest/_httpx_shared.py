"""Transport logic shared by the httpx and httpx2 adapters.

This module must not import either library at runtime, so that each adapter
works without the other installed. Library objects are created through an
`ObjectsFactory`, and library classes are only referenced for typing.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Generic, Protocol, TypeVar, cast

from h2.errors import ErrorCodes
from h2.events import StreamReset

from pyqwest import (
    DecodingError,
    Headers,
    ReadError,
    RemoteProtocolError,
    Request,
    Response,
    StreamError,
    StreamErrorCode,
    SyncRequest,
    SyncResponse,
    SyncTransport,
    TooManyRedirects,
    Transport,
    WriteError,
)
from pyqwest._pyqwest import set_sync_timeout

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator

    import httpx
    import httpx2

Req_contra = TypeVar(
    "Req_contra", bound="httpx.Request | httpx2.Request", contravariant=True
)
Resp_co = TypeVar("Resp_co", bound="httpx.Response | httpx2.Response", covariant=True)


class ObjectsFactory(Protocol[Req_contra, Resp_co]):
    """Creates the objects of one library for the shared logic."""

    @property
    def byte_stream(self) -> type[httpx.ByteStream | httpx2.ByteStream]: ...

    @property
    def sync_byte_stream(
        self,
    ) -> type[httpx.SyncByteStream | httpx2.SyncByteStream]: ...

    @property
    def async_byte_stream(
        self,
    ) -> type[httpx.AsyncByteStream | httpx2.AsyncByteStream]: ...

    def async_response(self, response: Response, deadline: float | None) -> Resp_co: ...

    def sync_response(self, response: SyncResponse) -> Resp_co: ...

    def stream_consumed(self) -> Exception: ...

    def too_many_redirects(self, request: Req_contra, msg: str) -> Exception: ...

    def unsupported_protocol(self, request: Req_contra, msg: str) -> Exception: ...

    def connect_timeout(self, request: Req_contra | None, msg: str) -> Exception: ...

    def connect_error(self, request: Req_contra | None, msg: str) -> Exception: ...

    def read_timeout(self, request: Req_contra | None, msg: str) -> Exception: ...

    def local_protocol_error(
        self, request: Req_contra | None, msg: str
    ) -> Exception: ...

    def read_error(self, request: Req_contra | None, msg: str) -> Exception: ...

    def decoding_error(self, request: Req_contra | None, msg: str) -> Exception: ...

    def write_error(self, request: Req_contra | None, msg: str) -> Exception: ...

    def remote_protocol_error(
        self, request: Req_contra | None, msg: str
    ) -> Exception: ...


class AsyncPyqwestTransportMixin(Generic[Req_contra, Resp_co]):
    """Implements the async transport of an adapter."""

    _transport: Transport
    _factory: ObjectsFactory[Req_contra, Resp_co]

    def __init__(
        self, transport: Transport, factory: ObjectsFactory[Req_contra, Resp_co]
    ) -> None:
        self._transport = transport
        self._factory = factory

    async def handle_async_request(self, request: Req_contra) -> Resp_co:
        factory = self._factory
        check_scheme(factory, request)
        timeout = convert_timeout(request.extensions)
        deadline = None
        if timeout is not None:
            deadline = asyncio.get_running_loop().time() + timeout

        try:
            pyqwest_request = Request(
                request.method,
                str(request.url),
                headers=convert_headers(request),
                content=async_request_content(factory, request),
            )
        except ValueError as e:
            raise map_value_error(factory, e, request) from e

        try:
            response = await asyncio.wait_for(
                self._transport.execute(pyqwest_request), remaining_time(deadline)
            )
        except StreamError as e:
            # Must precede RemoteProtocolError, which it subclasses, to keep the
            # richer stream error message.
            raise map_stream_error(factory, e) from e
        except RemoteProtocolError as e:
            raise map_remote_protocol_error(factory, e, request) from e
        except TooManyRedirects as e:
            raise factory.too_many_redirects(request, str(e)) from e
        except ConnectionError as e:
            raise map_connection_error(factory, e, request) from e
        except TimeoutError as e:
            raise map_timeout_error(factory, e, request) from e
        except (ReadError, WriteError) as e:
            raise map_network_error(factory, e, request) from e

        return factory.async_response(response, deadline)


def async_request_content(
    factory: ObjectsFactory[Req_contra, Resp_co], request: Req_contra
) -> bytes | AsyncIterator[bytes]:
    stream = request.stream
    if isinstance(stream, factory.byte_stream):
        # Buffered bytes
        return next(iter(stream))
    return async_request_content_iter(factory, stream)


async def async_request_content_iter(
    factory: ObjectsFactory[Req_contra, Resp_co],
    stream: httpx.AsyncByteStream
    | httpx.SyncByteStream
    | httpx2.AsyncByteStream
    | httpx2.SyncByteStream,
) -> AsyncIterator[bytes]:
    if isinstance(stream, factory.async_byte_stream):
        async with contextlib.aclosing(stream):
            async for chunk in stream:
                yield chunk
    elif isinstance(stream, factory.sync_byte_stream):
        with contextlib.closing(stream):
            stream_iter = iter(stream)
            while True:
                chunk = await asyncio.to_thread(next, stream_iter, None)
                if chunk is None:
                    break
                yield chunk  # ty: ignore[invalid-yield] # seems to be narrowing bug


class AsyncIteratorByteStreamMixin(Generic[Req_contra, Resp_co]):
    """Implements the async response stream of an adapter."""

    def __init__(
        self,
        factory: ObjectsFactory[Req_contra, Resp_co],
        response: Response,
        deadline: float | None = None,
    ) -> None:
        self._factory = factory
        self._response = response
        self._deadline = deadline
        self._is_stream_consumed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        factory = self._factory
        if self._is_stream_consumed:
            raise factory.stream_consumed()
        self._is_stream_consumed = True
        try:
            if self._deadline is None:
                async for chunk in self._response.content:
                    yield bytes(chunk)
            else:
                # Content is read after handle_async_request returns, so the
                # request timeout can only be applied here, not there.
                content = self._response.content
                while True:
                    try:
                        chunk = await asyncio.wait_for(
                            anext(content), remaining_time(self._deadline)
                        )
                    except StopAsyncIteration:
                        break
                    yield bytes(chunk)
        except StreamError as e:
            # Must precede RemoteProtocolError, which it subclasses, to keep the
            # richer stream error message.
            raise map_stream_error(factory, e) from e
        except RemoteProtocolError as e:
            raise map_remote_protocol_error(factory, e) from e
        except ConnectionError as e:
            raise map_connection_error(factory, e) from e
        except TimeoutError as e:
            raise map_timeout_error(factory, e) from e
        except (ReadError, WriteError) as e:
            raise map_network_error(factory, e) from e

    async def aclose(self) -> None:
        await self._response.aclose()


class PyqwestTransportMixin(Generic[Req_contra, Resp_co]):
    """Implements the sync transport of an adapter."""

    _transport: SyncTransport
    _factory: ObjectsFactory[Req_contra, Resp_co]

    def __init__(
        self, transport: SyncTransport, factory: ObjectsFactory[Req_contra, Resp_co]
    ) -> None:
        self._transport = transport
        self._factory = factory

    def handle_request(self, request: Req_contra) -> Resp_co:
        factory = self._factory
        check_scheme(factory, request)
        timeout = convert_timeout(request.extensions)

        try:
            pyqwest_request = SyncRequest(
                request.method,
                str(request.url),
                headers=convert_headers(request),
                content=sync_request_content(factory, request),
            )
        except ValueError as e:
            raise map_value_error(factory, e, request) from e

        timeout_manager = None
        if timeout is not None:
            timeout_manager = set_sync_timeout(timeout)
            timeout_manager.__enter__()

        try:
            response = self._transport.execute_sync(pyqwest_request)
        except StreamError as e:
            # Must precede RemoteProtocolError, which it subclasses, to keep the
            # richer stream error message.
            raise map_stream_error(factory, e) from e
        except RemoteProtocolError as e:
            raise map_remote_protocol_error(factory, e, request) from e
        except TooManyRedirects as e:
            raise factory.too_many_redirects(request, str(e)) from e
        except ConnectionError as e:
            raise map_connection_error(factory, e, request) from e
        except TimeoutError as e:
            raise map_timeout_error(factory, e, request) from e
        except (ReadError, WriteError) as e:
            raise map_network_error(factory, e, request) from e
        finally:
            if timeout_manager is not None:
                timeout_manager.__exit__(None, None, None)

        return factory.sync_response(response)


def sync_request_content(
    factory: ObjectsFactory[Req_contra, Resp_co], request: Req_contra
) -> bytes | Iterator[bytes]:
    stream = request.stream
    if isinstance(stream, factory.byte_stream):
        # Buffered bytes
        return next(iter(stream))
    return sync_request_content_iter(factory, stream)


def sync_request_content_iter(
    factory: ObjectsFactory[Req_contra, Resp_co],
    stream: httpx.AsyncByteStream
    | httpx.SyncByteStream
    | httpx2.AsyncByteStream
    | httpx2.SyncByteStream,
) -> Iterator[bytes]:
    # Some streams, notably MultipartStream, subclass both SyncByteStream and
    # AsyncByteStream, so the sync case must be checked first.
    if isinstance(stream, factory.sync_byte_stream):
        with contextlib.closing(stream):
            yield from stream
    elif isinstance(stream, factory.async_byte_stream):
        msg = "unreachable"
        raise TypeError(msg)


class IteratorByteStreamMixin(Generic[Req_contra, Resp_co]):
    """Implements the sync response stream of an adapter."""

    def __init__(
        self, factory: ObjectsFactory[Req_contra, Resp_co], response: SyncResponse
    ) -> None:
        self._factory = factory
        self._response = response
        self._is_stream_consumed = False

    def __iter__(self) -> Iterator[bytes]:
        factory = self._factory
        if self._is_stream_consumed:
            raise factory.stream_consumed()
        self._is_stream_consumed = True
        try:
            for chunk in self._response.content:
                yield bytes(chunk)
        except StreamError as e:
            # Must precede RemoteProtocolError, which it subclasses, to keep the
            # richer stream error message.
            raise map_stream_error(factory, e) from e
        except RemoteProtocolError as e:
            raise map_remote_protocol_error(factory, e) from e
        except ConnectionError as e:
            raise map_connection_error(factory, e) from e
        except TimeoutError as e:
            raise map_timeout_error(factory, e) from e
        except (ReadError, WriteError) as e:
            raise map_network_error(factory, e) from e

    def close(self) -> None:
        self._response.close()


# Headers that are managed by the transport and should not be forwarded.
TRANSPORT_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-connection",
    "transfer-encoding",
    "upgrade",
}


def convert_headers(request: httpx.Request | httpx2.Request) -> Headers:
    # httpx adds a host header matching the URL to every request, but the
    # transport derives it from the URL itself (:authority on HTTP/2, where a
    # redundant literal host field is rejected by some servers). Only forward
    # host when the user overrode it to a different value. There isn't any
    # way to detect if the user explicitly set the host header at this layer
    # so the best we can do is compare it to the URL.

    # HTTP defines host as case-insensitive
    url_host = request.url.netloc.decode("ascii").lower()
    headers = Headers()
    for name, value in request.headers.multi_items():
        lower_name = name.lower()
        if lower_name in TRANSPORT_HEADERS:
            continue
        if lower_name == "host" and value.lower() == url_host:
            continue
        headers.add(name, value)
    return headers


def check_scheme(
    factory: ObjectsFactory[Req_contra, Resp_co], request: Req_contra
) -> None:
    # The transport only speaks HTTP, and the underlying client reports anything
    # else as a generic client build failure, so reject it here with the same
    # error httpx uses.
    scheme = request.url.scheme
    if scheme not in ("http", "https"):
        msg = (
            f"Request URL has an unsupported protocol '{scheme}://'."
            if scheme
            else "Request URL is missing an 'http://' or 'https://' protocol."
        )
        raise factory.unsupported_protocol(request, msg)


def convert_timeout(extensions: dict) -> float | None:
    httpx_timeout = cast("dict | None", extensions.get("timeout"))
    if httpx_timeout is None:
        return None
    # reqwest does not support setting individual timeout settings per call,
    # only an operation timeout, so we need to approximate that from the httpx
    # timeout dict.
    #
    # The approximation is the larger of the specified read/write timeouts.
    # httpx fills every phase from a single value (`timeout=5` is read=5,
    # write=5), and callers read that as "this request may take 5 seconds", so
    # combining the phases must give back that value rather than a multiple of
    # it. Summing them, as an earlier version did, made every such request wait
    # twice as long as configured. When the phases differ, the larger one is
    # used so that neither is held to less than the caller allowed it alone.
    #
    # httpx uses None to mean "no limit", which is not the same as the phase
    # being unspecified, so an explicit None disables the operation timeout -
    # the bound of an unbounded phase is unbounded. Negative values are
    # treated as zero.
    #
    # Connect is not used: it is applied while establishing the connection,
    # which the transport's own connect_timeout already covers, and it says
    # nothing about how long the rest of the operation may take. Pool is
    # ignored for now.
    operation_timeout = None
    for phase in ("read", "write"):
        if phase not in httpx_timeout:
            continue
        phase_timeout = httpx_timeout[phase]
        if phase_timeout is None:
            return None
        phase_timeout = max(phase_timeout, 0.0)
        if operation_timeout is None or phase_timeout > operation_timeout:
            operation_timeout = phase_timeout
    return operation_timeout


def remaining_time(deadline: float | None) -> float | None:
    if deadline is None:
        return None
    return max(deadline - asyncio.get_running_loop().time(), 0.0)


def map_connection_error(
    factory: ObjectsFactory[Req_contra, Resp_co],
    e: ConnectionError,
    request: Req_contra | None = None,
) -> Exception:
    if isinstance(e, TimeoutError):
        return factory.connect_timeout(request, str(e) or "timed out")
    return factory.connect_error(request, str(e))


def map_timeout_error(
    factory: ObjectsFactory[Req_contra, Resp_co],
    e: BaseException,
    request: Req_contra | None = None,
) -> Exception:
    # Connect timeouts are raised as ConnectTimeout (a ConnectionError) and
    # mapped by map_connection_error. The remaining operation timeout covers
    # read/write without distinguishing which phase expired, so it maps to
    # ReadTimeout to satisfy the httpx.TimeoutException contract.
    return factory.read_timeout(request, str(e) or "timed out")


def map_value_error(
    factory: ObjectsFactory[Req_contra, Resp_co],
    e: ValueError,
    request: Req_contra | None = None,
) -> Exception:
    # The method, URL or headers were rejected while building the request, so
    # nothing was sent. httpx reports malformed requests as LocalProtocolError.
    return factory.local_protocol_error(request, str(e))


def map_network_error(
    factory: ObjectsFactory[Req_contra, Resp_co],
    e: ReadError | WriteError,
    request: Req_contra | None = None,
) -> Exception:
    if isinstance(e, WriteError):
        return factory.write_error(request, str(e))
    if isinstance(e, DecodingError):
        return factory.decoding_error(request, str(e))
    return factory.read_error(request, str(e))


def map_remote_protocol_error(
    factory: ObjectsFactory[Req_contra, Resp_co],
    e: RemoteProtocolError,
    request: Req_contra | None = None,
) -> Exception:
    # The peer sent something that isn't valid HTTP, or cut a message short.
    return factory.remote_protocol_error(request, str(e))


def map_stream_error(
    factory: ObjectsFactory[Req_contra, Resp_co], e: StreamError
) -> Exception:
    match e.code:
        case StreamErrorCode.NO_ERROR:
            code = ErrorCodes.NO_ERROR
        case StreamErrorCode.PROTOCOL_ERROR:
            code = ErrorCodes.PROTOCOL_ERROR
        case StreamErrorCode.INTERNAL_ERROR:
            code = ErrorCodes.INTERNAL_ERROR
        case StreamErrorCode.FLOW_CONTROL_ERROR:
            code = ErrorCodes.FLOW_CONTROL_ERROR
        case StreamErrorCode.SETTINGS_TIMEOUT:
            code = ErrorCodes.SETTINGS_TIMEOUT
        case StreamErrorCode.STREAM_CLOSED:
            code = ErrorCodes.STREAM_CLOSED
        case StreamErrorCode.FRAME_SIZE_ERROR:
            code = ErrorCodes.FRAME_SIZE_ERROR
        case StreamErrorCode.REFUSED_STREAM:
            code = ErrorCodes.REFUSED_STREAM
        case StreamErrorCode.CANCEL:
            code = ErrorCodes.CANCEL
        case StreamErrorCode.COMPRESSION_ERROR:
            code = ErrorCodes.COMPRESSION_ERROR
        case StreamErrorCode.CONNECT_ERROR:
            code = ErrorCodes.CONNECT_ERROR
        case StreamErrorCode.ENHANCE_YOUR_CALM:
            code = ErrorCodes.ENHANCE_YOUR_CALM
        case StreamErrorCode.INADEQUATE_SECURITY:
            code = ErrorCodes.INADEQUATE_SECURITY
        case StreamErrorCode.HTTP_1_1_REQUIRED:
            code = ErrorCodes.HTTP_1_1_REQUIRED
        case _:
            code = ErrorCodes.INTERNAL_ERROR
    return factory.remote_protocol_error(
        None, str(StreamReset(stream_id=-1, error_code=code))
    )
