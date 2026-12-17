from __future__ import annotations

import zlib
from typing import Protocol

from pyqwest._pyqwest import DecodingError, _BrotliDecompressor, _ZstdDecompressor


def get_decompressor(encoding: str | None) -> Decompressor:
    match encoding:
        case "br":
            return _ReportDecodingError(_BrotliDecompressor())
        case "gzip":
            return _ReportDecodingError(GZipDecompressor())
        case "zstd":
            return _ReportDecodingError(_ZstdDecompressor())
        case _:
            return IdentityDecompressor()


class Decompressor(Protocol):
    def feed(self, data: bytes, *, end: bool) -> bytes: ...


class _ReportDecodingError:
    """Raises DecodingError for content the wrapped decompressor rejects."""

    def __init__(self, decompressor: Decompressor) -> None:
        self._decompressor = decompressor

    def feed(self, data: bytes, *, end: bool) -> bytes:
        try:
            return self._decompressor.feed(data, end=end)
        except Exception as e:
            msg = f"Error reading content: {e}"
            raise DecodingError(msg) from e


class GZipDecompressor:
    def __init__(self) -> None:
        self._decompressor = zlib.decompressobj(wbits=zlib.MAX_WBITS | 16)

    def feed(self, data: bytes, *, end: bool) -> bytes:
        decompressed = self._decompressor.decompress(data)
        if end:
            decompressed += self._decompressor.flush()
        return decompressed


class IdentityDecompressor:
    def feed(self, data: bytes, *, end: bool) -> bytes:
        return data
