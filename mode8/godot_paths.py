"""mode8.godot_paths: how Mode 8 writes paths inside the Godot 4 resources it exports.

Every `.tres` / `.tscn` Mode 8 writes refers to its sibling files (atlas PNG, SpriteFrames, shader,
palette strip, StyleBox, font) through an ``[ext_resource path="..."]`` line. Two modes:

* **relative** (the default, ``prefix=None``): the path is written relative to the resource file
  itself, for example ``path="knight_atlas.png"``. Godot 4 resolves a relative ``ext_resource`` path
  against the folder of the file being loaded, so the export folder can be dropped into a project at
  any ``res://`` depth, or moved later, and still loads. Re-saving it in the editor turns the paths
  into absolute ``res://`` ones, which is fine.
* **absolute** (``prefix="res://some/folder"``): the path is ``<prefix>/<path below the export
  root>``, the v1 behavior, for projects that require one fixed location.

Public API (also used by ``autotile``, ``ui``, ``font``, ``recolor``, ``maps``, ``boxes``):

    normalize_prefix(prefix, *, param="godot_res_prefix") -> str | None
    godot_ref(target, *, referrer, prefix=None, root=None) -> str
    check_ref(path, *, param) -> str
    ext_resource(type_, path, id_) -> str
    gd_str(text) -> str
"""
from __future__ import annotations

import os

from .errors import InputError

__all__ = ["RELATIVE", "normalize_prefix", "godot_ref", "check_ref", "ext_resource", "gd_str", "is_relative"]

#: The default ``godot_res_prefix``: write paths relative to the resource that holds them.
RELATIVE = None

_SCHEMES = ("res://", "uid://")


def _bad_chars(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text) or '"' in text or "'" in text or "\\" in text


def gd_str(text: str) -> str:
    """Escape ``text`` for a double-quoted Godot text-resource string."""
    return str(text).replace("\\", "\\\\").replace('"', '\\"')


def normalize_prefix(prefix, *, param: str = "godot_res_prefix") -> str | None:
    """Validate a ``godot_res_prefix`` value.

    ``None``, ``""`` and ``"relative"`` mean relative mode and return ``None``. Anything else must be a
    ``res://`` folder with no quotes, backslashes or control characters; it is returned without a
    trailing slash (``res://`` itself becomes ``res:/`` so ``f"{prefix}/{file}"`` is ``res://file``).
    Raises :class:`InputError` with ``param`` set.
    """
    if prefix is None or prefix == "" or prefix == "relative":
        return None
    if prefix == "res:/":  # already normalized project root
        return prefix
    if not isinstance(prefix, str) or not prefix.startswith("res://"):
        raise InputError(f"{param} must be a folder starting with 'res://' (or omitted for paths relative to "
                         f"each resource), got {prefix!r}", param=param)
    if _bad_chars(prefix):
        raise InputError(f"{param} must not contain quotes, backslashes or control characters", param=param)
    out = prefix.rstrip("/")
    return "res:/" if out == "res:" else out


def is_relative(prefix) -> bool:
    """True when ``prefix`` selects relative mode (see :func:`normalize_prefix`)."""
    return normalize_prefix(prefix) is None


def godot_ref(target, *, referrer, prefix=None, root=None) -> str:
    """The ``ext_resource`` path a resource saved at ``referrer`` should use to point at ``target``.

    ``target`` and ``referrer`` are paths on disk (they need not exist yet). With ``prefix=None`` the
    result is ``target`` relative to ``referrer``'s folder in POSIX form (``"knight_atlas.png"``,
    ``"../shared/font.png"``). With a ``res://`` ``prefix`` it is ``<prefix>/<target relative to
    root>``, where ``root`` (the folder that maps to ``prefix``) defaults to ``referrer``'s folder.
    """
    norm = normalize_prefix(prefix)
    target_abs = os.path.abspath(os.fspath(target))
    if norm is None:
        base = os.path.dirname(os.path.abspath(os.fspath(referrer)))
        rel = os.path.relpath(target_abs, base)
        out = rel.replace(os.sep, "/")
    else:
        base = os.path.abspath(os.fspath(root)) if root is not None else os.path.dirname(os.path.abspath(os.fspath(referrer)))
        rel = os.path.relpath(target_abs, base).replace(os.sep, "/")
        if rel == ".." or rel.startswith("../"):
            raise InputError(f"{os.fspath(target)!r} is outside the export root {base!r}, so it has no path "
                             f"under godot_res_prefix {norm!r}", param="godot_res_prefix")
        out = f"{norm}/{rel}"
    if _bad_chars(out):
        raise InputError(f"file name {out!r} cannot be written into a Godot resource (quotes, backslashes or "
                         f"control characters)", param="out_dir")
    return out


def check_ref(path, *, param: str) -> str:
    """Validate a path string that will be written into an ``ext_resource`` line.

    Accepts ``res://...``, ``uid://...`` or a relative path (``"knight_atlas.png"``, ``"../ui/a.png"``).
    Rejects empty strings, OS-absolute paths, other URL schemes, quotes, backslashes and control
    characters. Returns ``path`` unchanged.
    """
    if not isinstance(path, str) or not path:
        raise InputError(f"{param} must be a res:// path or a path relative to the resource, got {path!r}", param=param)
    if _bad_chars(path):
        raise InputError(f"{param} must not contain quotes, backslashes or control characters", param=param)
    if path.startswith(_SCHEMES):
        if len(path) <= len("res://"):
            raise InputError(f"{param} must name a file, got {path!r}", param=param)
        return path
    if "://" in path or path.startswith("/") or (len(path) > 1 and path[1] == ":"):
        raise InputError(f"{param} must be a res:// path or a path relative to the resource, got {path!r}", param=param)
    return path


def ext_resource(type_: str, path: str, id_: str) -> str:
    """One ``[ext_resource ...]`` line (``path`` is escaped, not validated: call :func:`check_ref` first)."""
    return f'[ext_resource type="{gd_str(type_)}" path="{gd_str(path)}" id="{gd_str(id_)}"]'
