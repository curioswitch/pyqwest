"""Helpers shared by the httpx and httpx2 adapters that don't depend on either library."""

from __future__ import annotations

import asyncio
from typing import cast

from h2.errors import ErrorCodes
from h2.events import StreamReset

from pyqwest import StreamError, StreamErrorCode

# Headers that are managed by the transport and should not be forwarded.
TRANSPORT_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-connection",
    "transfer-encoding",
    "upgrade",
}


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


def stream_reset_message(e: StreamError) -> str:
    # Format the message the same way httpcore does for a reset stream.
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
    return str(StreamReset(stream_id=-1, error_code=code))
