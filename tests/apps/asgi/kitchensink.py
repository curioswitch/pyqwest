from __future__ import annotations

import gzip
from typing import TYPE_CHECKING, cast

import brotli
import zstd  # ty: ignore[import-not-found] # ty misses this for some reason

if TYPE_CHECKING:
    from asgiref.typing import ASGIReceiveCallable, ASGISendCallable, HTTPScope, Scope


async def _echo(
    scope: HTTPScope, receive: ASGIReceiveCallable, send: ASGISendCallable
) -> None:
    echoed_headers = [
        (f"x-echo-{name.decode()}".encode(), value) for name, value in scope["headers"]
    ]
    echoed_headers.append((b"x-echo-query-string", scope["query_string"]))
    echoed_headers.append((b"x-echo-method", scope["method"].encode()))
    headers_dict = dict(scope["headers"])
    if content_type := headers_dict.get(b"content-type", b""):
        echoed_headers.append((b"content-type", content_type))

    if (extensions := scope["extensions"]) and (
        tls := cast("dict | None", extensions.get("tls"))
    ):
        echoed_headers.append(
            (b"x-echo-tls-client-name", str(tls.get("client_cert_name", "")).encode())
        )

    status = 200
    if st := headers_dict.get(b"x-response-status"):
        status = int(st.decode())

    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": echoed_headers,
            "trailers": True,
        }
    )
    # ASGI requires a body message before sending headers.
    await send({"type": "http.response.body", "body": b"", "more_body": True})
    if headers_dict.get(b"x-error-response"):
        msg = "Error before body"
        raise RuntimeError(msg)
    while True:
        message = await receive()
        match message["type"]:
            case "http.disconnect":
                return
            case "http.request":
                body = message["body"]
                if body == b"reset me":
                    msg = "Error mid-stream"
                    raise RuntimeError(msg)
                if body:
                    await send(
                        {
                            "type": "http.response.body",
                            "body": message["body"],
                            "more_body": True,
                        }
                    )
                if not message["more_body"]:
                    break
    await send({"type": "http.response.body", "body": b"", "more_body": False})
    await send(
        {
            "type": "http.response.trailers",
            "headers": [(b"x-echo-trailer", b"last info")],
            "more_trailers": False,
        }
    )


async def _nihongo(
    scope: HTTPScope, _receive: ASGIReceiveCallable, send: ASGISendCallable
) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": ((b"x-echo-query-string", scope["query_string"]),),
            "trailers": False,
        }
    )
    await send({"type": "http.response.body", "body": b"", "more_body": False})


async def _content_encoding(
    scope: HTTPScope, _receive: ASGIReceiveCallable, send: ASGISendCallable
) -> None:
    encoding = dict(scope["headers"]).get(b"accept-encoding", b"").decode()
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": ((b"content-encoding", encoding.encode()),),
            "trailers": False,
        }
    )
    content = b"Hello World!!!!!"
    match encoding:
        case "br":
            content = brotli.compress(content)
        case "gzip":
            content = gzip.compress(content)
        case "zstd":
            content = zstd.compress(content)
    if scope["query_string"] == b"corrupt":
        # Keep the start of the stream, then send bytes it cannot continue with.
        content = content[:10] + b"\xff\xff\xff\xff"
    await send({"type": "http.response.body", "body": content, "more_body": False})


async def _read_all(
    _scope: HTTPScope, _receive: ASGIReceiveCallable, send: ASGISendCallable
) -> None:
    buf = bytearray()
    while True:
        message = await _receive()
        match message["type"]:
            case "http.disconnect":
                return
            case "http.request":
                body = message["body"]
                if body:
                    buf.extend(body)
                if not message["more_body"]:
                    break
    await send(
        {"type": "http.response.start", "status": 200, "headers": (), "trailers": False}
    )
    await send({"type": "http.response.body", "body": bytes(buf), "more_body": False})


async def _read_all_catch(
    _scope: HTTPScope, receive: ASGIReceiveCallable, send: ASGISendCallable
) -> None:
    buf = bytearray()
    try:
        while True:
            message = await receive()
            match message["type"]:
                case "http.disconnect":
                    break
                case "http.request":
                    buf.extend(message["body"])
                    if not message["more_body"]:
                        break
    except Exception as e:
        buf.extend(str(e).encode())
    await send(
        {"type": "http.response.start", "status": 200, "headers": (), "trailers": False}
    )
    await send({"type": "http.response.body", "body": bytes(buf), "more_body": False})


async def _set_cookie(
    _scope: HTTPScope, _receive: ASGIReceiveCallable, send: ASGISendCallable
) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"set-cookie", b"testcookie=hello")],
            "trailers": False,
        }
    )
    await send({"type": "http.response.body", "body": b"", "more_body": False})


async def _get_cookie(
    scope: HTTPScope, _receive: ASGIReceiveCallable, send: ASGISendCallable
) -> None:
    headers_dict = dict(scope["headers"])
    cookie = headers_dict.get(b"cookie", b"")
    await send(
        {"type": "http.response.start", "status": 200, "headers": [], "trailers": False}
    )
    await send({"type": "http.response.body", "body": cookie, "more_body": False})


async def _redirect(
    scope: HTTPScope, _receive: ASGIReceiveCallable, send: ASGISendCallable
) -> None:
    # /redirect?n=3 redirects to /redirect?n=2 and so on until finally
    # redirecting to /echo.
    query = scope["query_string"].decode()
    remaining = int(query.removeprefix("n=")) if query.startswith("n=") else 1
    location = f"/redirect?n={remaining - 1}" if remaining > 1 else "/echo"
    await send(
        {
            "type": "http.response.start",
            "status": 302,
            "headers": [(b"location", location.encode())],
            "trailers": False,
        }
    )
    await send({"type": "http.response.body", "body": b"", "more_body": False})


async def _bytes(
    scope: HTTPScope, _receive: ASGIReceiveCallable, send: ASGISendCallable
) -> None:
    # /bytes?size=N responds with N zero bytes, sent in 64 KiB chunks.
    query = scope["query_string"].decode()
    remaining = int(query.removeprefix("size=")) if query.startswith("size=") else 0
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-length", str(remaining).encode())],
            "trailers": False,
        }
    )
    chunk = bytes(65536)
    while remaining > 0:
        size = min(remaining, len(chunk))
        remaining -= size
        await send(
            {
                "type": "http.response.body",
                "body": chunk[:size],
                "more_body": remaining > 0,
            }
        )


async def app(
    scope: Scope, receive: ASGIReceiveCallable, send: ASGISendCallable
) -> None:
    assert scope["type"] == "http"  # noqa: S101
    match scope["path"]:
        case "/echo":
            await _echo(scope, receive, send)
        case "/日本語 英語":
            await _nihongo(scope, receive, send)
        case "/content-encoding":
            await _content_encoding(scope, receive, send)
        case "/read_all":
            await _read_all(scope, receive, send)
        case "/read_all_catch":
            await _read_all_catch(scope, receive, send)
        case "/set-cookie":
            await _set_cookie(scope, receive, send)
        case "/get-cookie":
            await _get_cookie(scope, receive, send)
        case "/redirect":
            await _redirect(scope, receive, send)
        case "/bytes":
            await _bytes(scope, receive, send)
        case _:
            await send(
                {
                    "type": "http.response.start",
                    "status": 404,
                    "headers": [(b"content-type", b"text/plain")],
                    "trailers": False,
                }
            )
            await send(
                {"type": "http.response.body", "body": b"Not Found", "more_body": False}
            )
