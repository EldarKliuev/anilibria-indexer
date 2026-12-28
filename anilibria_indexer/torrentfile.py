"""Reads the file list of a .torrent (BitTorrent v1) file."""

from typing import NamedTuple


class File(NamedTuple):
    index: int  # position in the torrent, as used by qBittorrent
    path: str  # slash-separated, without the torrent name directory
    length: int


def files(data: bytes) -> list[File]:
    """Files of a .torrent in their original order; ValueError when it is malformed."""
    try:
        info = _decode(data, 0)[0][b"info"]
        if b"files" not in info:
            return [File(0, _text(info[b"name"]), info[b"length"])]
        return [
            File(i, "/".join(map(_text, f[b"path"])), f[b"length"])
            for i, f in enumerate(info[b"files"])
        ]
    except (LookupError, TypeError, AttributeError, RecursionError) as e:
        raise ValueError(f"malformed torrent: {e!r}") from e


def _text(raw: bytes) -> str:
    return raw.decode("utf-8", "replace")


def _decode(data: bytes, pos: int):
    """Decodes one bencoded value; returns it with the position after it."""
    kind = data[pos : pos + 1]
    if kind == b"i":
        end = data.index(b"e", pos)
        return int(data[pos + 1 : end]), end + 1
    if kind in (b"l", b"d"):
        values = []
        pos += 1
        while data[pos] != ord("e"):
            value, pos = _decode(data, pos)
            values.append(value)
        if kind == b"d":
            return dict(zip(values[::2], values[1::2], strict=True)), pos + 1
        return values, pos + 1
    if kind.isdigit():
        colon = data.index(b":", pos)
        end = colon + 1 + int(data[pos:colon])
        if end > len(data):
            raise ValueError("bencode: string is cut off")
        return data[colon + 1 : end], end
    raise ValueError(f"bencode: unexpected byte {kind!r} at {pos}")
