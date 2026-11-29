"""mode8.errors: The exception classes of the v1 contract and the one error envelope every surface uses.

* :class:`InputError` -- a user-supplied value is invalid (format, palette, name, size, margins, color,
  scale, pixels_per_unit, emissive token, template, kind / style, fps, conflicting options, malformed
  JSON input file, ...). It is a :class:`ValueError`, so ``except ValueError`` keeps working. CLI exit
  code 2, MCP ``error.type == "InputError"``, Studio HTTP 400. Extra keyword arguments become extra
  fields of the error object.
* :class:`NotFoundError` (an :class:`InputError`) -- something the caller named does not exist: an input
  file / directory path, a project, an asset, a layer id, a job. CLI exit 2, Studio HTTP 404, ``error.path``
  for a path. Every user-supplied input path is checked with :func:`require_file` / :func:`require_dir` /
  :func:`require_path`.
* :class:`NothingToUndoError` / :class:`NothingToRedoError` (both :class:`InputError`) -- undo / redo was
  requested but the asset's journal has nothing to undo / redo; extras ``can_undo`` / ``can_redo``. MCP
  ``error.type`` is the class name, Studio HTTP 400.
* :class:`AssetExistsError` (an :class:`InputError`, also a :class:`FileExistsError`) -- creating or
  importing an asset whose name is already taken; extras ``asset``, ``path``. CLI exit code 2, MCP
  ``error.type == "AssetExistsError"``, Studio HTTP 409.
* :class:`ConflictError` -- optimistic-concurrency failure (the file changed since the caller read it).
* :class:`LayeredAssetError` -- a flat-master write was attempted on an asset with a layer stack.
* :class:`ProjectVersionError` -- ``mode8.toml`` declares a project format this Mode 8 cannot read.

:func:`error_payload` turns any exception into ``{"ok": false, "error": {"type", "msg", ...extras}}``,
the shape of every error on CLI stdout, in MCP tool results and in Studio HTTP bodies.
"""
from __future__ import annotations

import json
import numbers
import os
import re
from pathlib import Path
from typing import Any

# The on-disk project format version this Mode 8 writes (mirrored as mode8.project.PROJECT_FORMAT_VERSION).
PROJECT_FORMAT_VERSION = 1


class InputError(ValueError):
    """An invalid user-supplied value. ``extra`` keyword fields are reported inside ``error``."""

    def __init__(self, message: str, **extra: Any):
        super().__init__(message)
        self.extra = extra

    def __reduce__(self):
        return (_rebuild_input_error, (str(self), self.extra))


def _rebuild_input_error(message: str, extra: dict) -> InputError:
    return InputError(message, **extra)


class NotFoundError(InputError):
    """A file, directory, project, asset, layer or job the caller named does not exist (CLI exit 2, HTTP 404)."""

    def __reduce__(self):
        return (_rebuild_extra_error, (type(self), str(self), self.extra))


class NothingToUndoError(InputError):
    """``undo`` with nothing left to undo on the asset (extras ``asset``, ``can_undo``, ``can_redo``)."""

    def __reduce__(self):
        return (_rebuild_extra_error, (type(self), str(self), self.extra))


class NothingToRedoError(InputError):
    """``redo`` with nothing left to redo on the asset (extras ``asset``, ``can_undo``, ``can_redo``)."""

    def __reduce__(self):
        return (_rebuild_extra_error, (type(self), str(self), self.extra))


class AssetExistsError(InputError, FileExistsError):
    """Creating/importing an asset whose name is already taken (extras ``asset``, ``path``; CLI exit 2, HTTP 409).

    Also a :class:`FileExistsError` (what ``Mode8Project.create_asset`` / ``import_to_project`` raised before
    1.0.1), so existing ``except FileExistsError`` handlers keep working.
    """

    def __reduce__(self):
        return (_rebuild_extra_error, (type(self), str(self), self.extra))


def _rebuild_extra_error(cls: type, message: str, extra: dict) -> InputError:
    return cls(message, **extra)


class ConflictError(Exception):
    """Optimistic-concurrency failure: the file changed since the caller read it."""

    def __init__(self, path: str | Path, expected_sha256: str | None, actual_sha256: str | None):
        self.path = str(path)
        self.expected_sha256 = expected_sha256
        self.actual_sha256 = actual_sha256
        super().__init__(
            f"conflict on {self.path}: expected sha256 {expected_sha256}, found {actual_sha256}"
        )

    def __reduce__(self):  # picklable (multiprocessing, concurrent.futures) with every attribute
        return (type(self), (self.path, self.expected_sha256, self.actual_sha256))


class ProjectVersionError(ValueError):
    """``mode8.toml`` declares a project format this Mode 8 cannot read (newer or invalid ``version``).

    ``project_version`` is the declared value, ``supported_version`` is :data:`PROJECT_FORMAT_VERSION`
    and ``path`` the config file, so the CLI / MCP / Studio can report a structured error.
    """

    def __init__(self, message: str, path: str | Path | None = None, project_version: Any = None,
                 supported_version: int = PROJECT_FORMAT_VERSION):
        super().__init__(message)
        self.path = None if path is None else str(path)
        self.project_version = project_version
        self.supported_version = int(supported_version)

    def __reduce__(self):
        return (type(self), (str(self), self.path, self.project_version, self.supported_version))


class LayeredAssetError(ValueError):
    """A flat-master write was attempted on an asset that has a layer stack.

    ``asset`` and ``layer_count`` let callers (Studio, MCP) report a structured
    ``{"layered": true, "asset", "layer_count"}`` error instead of silently dropping layers.
    """

    def __init__(self, message: str, asset: str | None = None, layer_count: int = 0):
        super().__init__(message)
        self.asset = asset
        self.layer_count = int(layer_count)

    def __reduce__(self):
        return (type(self), (str(self), self.asset, self.layer_count))


# Extra fields each structured exception adds to the error object (documented by `mode8 schema`).
ERROR_EXTRAS: dict[str, list[str]] = {
    "InputError": ["param (the offending parameter, when known)",
                   "suggestions (close matches for a mistyped name, flag or choice, best first)",
                   "hint (what to do next, one sentence)",
                   "fields (Studio: the unknown request-body field names)",
                   "<any keyword extras, e.g. path, conflicts for a `mode8 init` config conflict>"],
    "NotFoundError": ["path (a missing file / directory) or asset / layer_id / job_id"],
    "NothingToUndoError": ["asset", "can_undo", "can_redo"],
    "NothingToRedoError": ["asset", "can_undo", "can_redo"],
    "AssetExistsError": ["asset", "path (the project-relative asset directory)"],
    "ConflictError": ["conflict", "path", "expected_sha256", "actual_sha256"],
    "LayeredAssetError": ["layered", "asset", "layer_count", "hint (MCP only: how to proceed)"],
    "ProjectVersionError": ["path", "project_version", "supported_version"],
    "BackendError": ["hint (what to do next)", "start_command (how to start ComfyUI)",
                     "log_path (MODE8_COMFY_LOG, when set)"],
}


# Longest error message / string extra reported verbatim; longer ones (e.g. an echoed multi-megabyte
# request value) are clipped so an error body never mirrors a huge input back.
MAX_ERROR_CHARS = 1000
# Longest echoed value inside a message built with :func:`short`.
MAX_ECHO_CHARS = 200


def clip(text: str, limit: int = MAX_ERROR_CHARS) -> str:
    """`text`, cut to `limit` characters with a ``... (N chars)`` marker when longer."""
    text = str(text)
    if len(text) <= limit:
        return text
    return f"{text[:limit]}... ({len(text)} chars, truncated)"


def short(value: Any, limit: int = MAX_ECHO_CHARS) -> str:
    """``repr(value)`` clipped to `limit` characters, for echoing a user-supplied value in a message."""
    try:
        text = repr(value)
    except Exception:  # noqa: BLE001 - a hostile __repr__ must not mask the real error
        text = f"<{type(value).__name__}>"
    return clip(text, limit)


def _clip_extra(value: Any) -> Any:
    return clip(value) if isinstance(value, str) else value


def error_info(exc: BaseException) -> dict:
    """The ``error`` object for `exc`: ``{"type": <class name>, "msg": <str>, ...extras}``.

    The message (and every string extra) is clipped to :data:`MAX_ERROR_CHARS` characters.
    """
    error: dict = {"type": type(exc).__name__, "msg": clip(str(exc))}
    if isinstance(exc, InputError):
        error.update({k: _clip_extra(v) for k, v in exc.extra.items()})
    if isinstance(exc, ConflictError):
        error.update({"conflict": True, "path": exc.path, "expected_sha256": exc.expected_sha256,
                      "actual_sha256": exc.actual_sha256})
    if isinstance(exc, LayeredAssetError):
        error.update({"layered": True, "asset": exc.asset, "layer_count": exc.layer_count})
    if isinstance(exc, ProjectVersionError):
        error.update({"path": exc.path, "project_version": exc.project_version,
                      "supported_version": exc.supported_version})
    if not isinstance(exc, InputError):
        # A backend error (mode8.gen.BackendError) says what to do next and how to start / inspect the server.
        for attr in ("hint", "start_command", "log_path"):
            value = getattr(exc, attr, None)
            if isinstance(value, str) and value:
                error.setdefault(attr, clip(value))
    return error


def error_payload(exc: BaseException, **top: Any) -> dict:
    """``{"ok": False, **top, "error": error_info(exc)}`` (``top``: e.g. MCP's ``tool`` key)."""
    return {"ok": False, **top, "error": error_info(exc)}


def failure_info(exc: BaseException) -> dict:
    """``{"type", "msg"}`` of a failure *reported inside a success document* (a doctor probe, a job, a
    candidate). Success documents never carry an ``error`` key: that name is reserved for the envelope."""
    return {"type": type(exc).__name__, "msg": clip(str(exc))}


# ------------------------------------------------------------------------------ input checks

def _fspath(path: Any, what: str) -> str:
    if isinstance(path, bool) or not isinstance(path, (str, os.PathLike)):
        raise InputError(f"{what} must be a path string, got {short(path)}")
    text = os.fspath(path)
    if not isinstance(text, str) or not text or "\x00" in text:
        raise InputError(f"invalid {what} {short(path)}")
    return text


def require_file(path: Any, what: str = "input file") -> str:
    """`path` as a string if it is an existing file; otherwise :class:`NotFoundError` (``error.path``)."""
    text = _fspath(path, what)
    if not os.path.isfile(text):
        if os.path.isdir(text):
            raise InputError(f"{what} is a directory, not a file: {clip(text, MAX_ECHO_CHARS)}", path=text)
        raise NotFoundError(f"{what} not found: {clip(text, MAX_ECHO_CHARS)}", path=text)
    return text


def require_dir(path: Any, what: str = "input directory") -> str:
    """`path` as a string if it is an existing directory; otherwise :class:`NotFoundError`."""
    text = _fspath(path, what)
    if not os.path.isdir(text):
        if os.path.exists(text):
            raise InputError(f"{what} is not a directory: {clip(text, MAX_ECHO_CHARS)}", path=text)
        raise NotFoundError(f"{what} not found: {clip(text, MAX_ECHO_CHARS)}", path=text)
    return text


def require_path(path: Any, what: str = "input path") -> str:
    """`path` as a string if it exists (file or directory); otherwise :class:`NotFoundError`."""
    text = _fspath(path, what)
    if not os.path.exists(text):
        raise NotFoundError(f"{what} not found: {clip(text, MAX_ECHO_CHARS)}", path=text)
    return text


def require_output_file(path: Any, what: str = "output file", extensions: tuple[str, ...] = (".png",)) -> str:
    """`path` as a string if it can name an output file of one of `extensions` (case-insensitive): not an
    existing directory, with a matching suffix. Anything else is an :class:`InputError` (``error.path``)."""
    text = _fspath(path, what)
    if os.path.isdir(text):
        raise InputError(f"{what} is a directory, expected a {'/'.join(extensions)} file: "
                         f"{clip(text, MAX_ECHO_CHARS)}", path=text)
    if not text.lower().endswith(tuple(e.lower() for e in extensions)):
        raise InputError(f"{what} must end in {' or '.join(extensions)}: {clip(text, MAX_ECHO_CHARS)}", path=text)
    return text


def as_input_error(exc: BaseException) -> BaseException:
    """Map an exception that can only mean "the user's input file is unreadable" onto :class:`InputError`:
    Pillow's ``UnidentifiedImageError`` (not an image) and ``DecompressionBombError`` (absurd dimensions).
    Every other exception is returned unchanged."""
    try:
        from PIL import Image, UnidentifiedImageError
    except ImportError:  # pragma: no cover - Pillow is a core dependency
        return exc
    if isinstance(exc, UnidentifiedImageError):
        return InputError(f"not a readable image: {exc}")
    if isinstance(exc, Image.DecompressionBombError):
        return InputError(f"image too large to decode safely: {exc}")
    return exc


def load_json_file(path: Any, what: str = "JSON file") -> Any:
    """Parse a user-supplied JSON file: missing -> :class:`NotFoundError`, malformed -> :class:`InputError`."""
    text = require_file(path, what)
    try:
        with open(text, encoding="utf-8") as fh:
            return json.load(fh)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:  # JSONDecodeError is a ValueError
        raise InputError(f"{what} {clip(text, MAX_ECHO_CHARS)} is not valid JSON: {exc}", path=text) from None


def as_int(value: Any, what: str, minimum: int | None = None, maximum: int | None = None) -> int:
    """`value` as an int (an int, or an integral float such as ``2.0``; bools and strings are refused),
    range-checked; anything else is an :class:`InputError` naming `what` (also as ``error.param``)."""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, numbers.Integral):
        raise InputError(f"{what} must be an integer, got {short(value)}", param=what)
    if minimum is not None and value < minimum or maximum is not None and value > maximum:
        lo = "" if minimum is None else str(minimum)
        hi = "" if maximum is None else str(maximum)
        raise InputError(f"{what} must be within {lo}..{hi}, got {value}", param=what)
    return int(value)


def suggest(value: Any, choices: Any, limit: int = 3, cutoff: float = 0.6) -> list[str]:
    """Up to `limit` of `choices` that `value` was probably meant to be, best first (``[]`` when none is close).

    A case-insensitive exact match wins; then names that start with `value` (``knight`` -> ``knight_right``,
    ``knight_left``); then :func:`difflib.get_close_matches` (``knigth_right`` -> ``knight_right``). Leading
    dashes are ignored on both sides, so ``--sise`` suggests ``--size``.
    """
    import difflib

    if not isinstance(value, str) or not value.strip():
        return []
    names = [str(c) for c in choices]
    key = value.strip().lstrip("-").lower()
    if not key:
        return []
    bare = {n: n.lstrip("-").lower() for n in names}
    exact = [n for n in names if bare[n] == key]
    if exact:
        return exact[:limit]
    out: list[str] = []
    if len(key) >= 3:
        out = [n for n in names if bare[n].startswith(key)]
        if len(out) > limit:
            out = []  # too ambiguous to be a suggestion (e.g. "nes" for every nes_* palette)
    by_bare: dict[str, list[str]] = {}
    for n in names:
        by_bare.setdefault(bare[n], []).append(n)
    scored = []
    for cand in by_bare:
        sm = difflib.SequenceMatcher(None, key, cand)
        if sm.real_quick_ratio() >= cutoff and sm.quick_ratio() >= cutoff and sm.ratio() >= cutoff:
            scored.append((sm.ratio(), cand))
    scored.sort(key=lambda t: (-t[0], t[1]))
    best = scored[0][0] if scored else 0.0
    for ratio, cand in scored:
        if ratio < best - 0.15:  # a clearly worse match next to a good one is noise (knigth_right: not mech_right)
            break
        for n in by_bare[cand]:
            if n not in out:
                out.append(n)
    return out[:limit]


OUTPUT_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")


def validate_output_name(name: Any, what: str = "name", param: str | None = None) -> str:
    """The one validator of every output base name / prefix / suffix (``--name``, ``--prefix``): 1-128 of
    ``[A-Za-z0-9_.-]``, starting alphanumeric, no ``..`` (so it can never leave its output directory).

    The error's ``param`` is `param`, else the last word of `what` (``"--prefix"`` / ``"fx prefix"`` -> ``prefix``)."""
    if not isinstance(name, str) or ".." in name or OUTPUT_NAME_RE.fullmatch(name) is None:
        raise InputError(f"invalid {what} {short(name)}: use 1-128 letters, digits, '_', '-' or '.', starting "
                         "alphanumeric, without '..'",
                         param=param or what.lstrip("-").split()[-1].replace("-", "_"))
    return name


__all__ = [
    "ERROR_EXTRAS",
    "AssetExistsError",
    "ConflictError",
    "InputError",
    "LayeredAssetError",
    "NotFoundError",
    "NothingToRedoError",
    "NothingToUndoError",
    "ProjectVersionError",
    "as_input_error",
    "as_int",
    "clip",
    "error_info",
    "error_payload",
    "failure_info",
    "load_json_file",
    "require_dir",
    "require_file",
    "require_output_file",
    "require_path",
    "short",
    "suggest",
    "validate_output_name",
]
