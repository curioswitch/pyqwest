from __future__ import annotations

import gzip
from typing import TYPE_CHECKING, cast

import brotli
import zstd  # ty: ignore[import-not-found] # ty misses this for some reason

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from wsgiref.types import ErrorStream as WSGIErrorStream
    from wsgiref.types import InputStream as WSGIInputStream
    from wsgiref.types import StartResponse, WSGIEnvironment


def _echo(environ: WSGIEnvironment, start_response: StartResponse) -> Iterable[bytes]:
    send_trailers: Callable[[list[tuple[str, str]]], None] = environ[
        "wsgi.ext.http.send_trailers"
    ]

    headers = []
    for key, value in environ.items():
        if key.startswith("HTTP_"):
            for v in str(value).split(","):
                headers.append((f"x-echo-{key[5:].replace('_', '-').lower()}", v))  # noqa: PERF401
    if ct := environ.get("CONTENT_TYPE"):
        headers.append(("x-echo-content-type", ct))
        headers.append(("content-type", ct))
    if qs := environ.get("QUERY_STRING"):
        headers.append(("x-echo-query-string", qs))
    if method := environ.get("REQUEST_METHOD"):
        headers.append(("x-echo-method", method))
    if client_cert_name := environ.get("wsgi.ext.tls.client_cert_name"):
        headers.append(("x-echo-tls-client-name", client_cert_name))

    start_response("200 OK", headers)(b"")

    if environ.get("HTTP_X_ERROR_RESPONSE"):
        msg = "Error before body"
        raise RuntimeError(msg)

    request_body = cast("WSGIInputStream", environ["wsgi.input"])
    while True:
        body = request_body.read(1024)
        if body == b"reset me":
            msg = "Error mid-stream"
            raise RuntimeError(msg)
        if not body:
            break
        yield body

    send_trailers([("x-echo-trailer", "last info")])


def _nihongo(
    environ: WSGIEnvironment, start_response: StartResponse
) -> Iterable[bytes]:
    query_string = environ["QUERY_STRING"].encode("latin-1").decode("utf-8")
    start_response("200 OK", [("x-echo-query-string", query_string)])
    yield b""


def _content_encoding(
    environ: WSGIEnvironment, start_response: StartResponse
) -> Iterable[bytes]:
    encoding = environ.get("HTTP_ACCEPT_ENCODING", "")
    start_response("200 OK", [("content-encoding", encoding)])
    content = b"Hello World!!!!!"
    match encoding:
        case "br":
            content = brotli.compress(content)
        case "gzip":
            content = gzip.compress(content)
        case "zstd":
            content = zstd.compress(content)
    if environ.get("QUERY_STRING") == "corrupt":
        # Keep the start of the stream, then send bytes it cannot continue with.
        content = content[:10] + b"\xff\xff\xff\xff"
    return [content]


def _read_all(
    environ: WSGIEnvironment, start_response: StartResponse
) -> Iterable[bytes]:
    request_body = cast("WSGIInputStream", environ["wsgi.input"]).read()
    start_response("200 OK", [])
    yield bytes(request_body)


def _read_all_catch(
    environ: WSGIEnvironment, start_response: StartResponse
) -> Iterable[bytes]:
    try:
        request_body = cast("WSGIInputStream", environ["wsgi.input"]).read()
    except Exception as e:
        request_body = str(e).encode()
    start_response("200 OK", [])
    return [request_body]


def _set_cookie(
    _environ: WSGIEnvironment, start_response: StartResponse
) -> Iterable[bytes]:
    start_response("200 OK", [("set-cookie", "testcookie=hello")])
    return [b""]


def _get_cookie(
    environ: WSGIEnvironment, start_response: StartResponse
) -> Iterable[bytes]:
    cookie = environ.get("HTTP_COOKIE", "")
    start_response("200 OK", [])
    return [cookie.encode()]


def _error_stream(
    environ: WSGIEnvironment, start_response: StartResponse
) -> Iterable[bytes]:
    error_stream: WSGIErrorStream = environ["wsgi.errors"]
    print("This is an error message", file=error_stream)
    start_response("200 OK", [])
    return [b""]


def app(environ: WSGIEnvironment, start_response: StartResponse) -> Iterable[bytes]:
    path = cast("str", environ["PATH_INFO"]).encode("latin-1").decode("utf-8")
    match path:
        case "/echo":
            return _echo(environ, start_response)
        case "/日本語 英語":
            return _nihongo(environ, start_response)
        case "/content-encoding":
            return _content_encoding(environ, start_response)
        case "/read_all":
            return _read_all(environ, start_response)
        case "/read_all_catch":
            return _read_all_catch(environ, start_response)
        case "/set-cookie":
            return _set_cookie(environ, start_response)
        case "/get-cookie":
            return _get_cookie(environ, start_response)
        case "/no_start":
            return []
        case "/error_stream":
            return _error_stream(environ, start_response)
        case _:
            start_response("404 Not Found", [("content-type", "text/plain")])
            return [b"Not Found"]
