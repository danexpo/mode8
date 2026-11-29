"""mode8._fsio: the one symlink-safe, atomic file writer every Mode 8 exporter uses.

Every output file (atlas PNG / JSON, Godot ``.tres`` / ``.tscn``, GIF, engine files, UI kits, fonts,
Aseprite files, project files) is written to a fresh temp file in the destination directory and then
``os.replace``-d over the destination. ``os.replace`` replaces a symlink (or hard link) at the
destination with the new file instead of writing through it, so an export can never modify a file
outside its output directory, and a reader never sees a half-written file.

Text is encoded here (UTF-8, ``\\n`` line endings, no platform newline translation), so every text
output is byte-identical on every OS. New files get the usual ``0o666 & ~umask`` permissions.
"""
from __future__ import annotations

import contextlib
import io
import os
import uuid
from typing import Any


def write_bytes(path: str | os.PathLike, data: bytes, *, fsync: bool = False) -> str:
    """Atomically write ``data`` to ``path`` (temp file + ``os.replace``); return ``str(path)``.

    A symlink at ``path`` is replaced by a regular file -- its target is never opened or modified.
    The parent directory is created when missing.
    """
    path = os.fspath(path)
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    base = os.path.basename(path)
    while True:
        tmp = os.path.join(parent, f".{base}.{uuid.uuid4().hex[:12]}.tmp")
        try:
            # O_EXCL never follows / reuses an existing name; the mode is filtered by the umask.
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o666)
        except FileExistsError:  # pragma: no cover - 48-bit random collision
            continue
        break
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            if fsync:
                fh.flush()
                os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise
    return path


def write_text(path: str | os.PathLike, text: str, encoding: str = "utf-8") -> str:
    """Atomically write ``text`` with ``\\n`` line endings on every platform; return ``str(path)``."""
    return write_bytes(path, text.encode(encoding))


def write_json(path: str | os.PathLike, obj: Any, *, indent: int | None = 2, **dump_kw: Any) -> str:
    """``json.dumps(obj, indent=indent, **dump_kw) + "\\n"`` written via :func:`write_text`."""
    import json

    return write_text(path, json.dumps(obj, indent=indent, **dump_kw) + "\n")


def save_image(path: str | os.PathLike, im, format: str = "PNG", **save_kw: Any) -> str:
    """Encode a Pillow image in memory (``im.save(buf, format, **save_kw)``) and write it atomically."""
    buf = io.BytesIO()
    im.save(buf, format=format, **save_kw)
    return write_bytes(path, buf.getvalue())


__all__ = ["save_image", "write_bytes", "write_json", "write_text"]
