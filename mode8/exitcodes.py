"""mode8.exitcodes: The process exit codes every `mode8` CLI command uses (part of the v1 contract).

======  ================  ==========================================================================
 code    name              meaning
======  ================  ==========================================================================
 0       ``OK``            the command succeeded (its checks, if any, passed)
 1       ``CHECK_FAILED``  the command ran, but a check it reports failed (lint, verify, doctor, ...)
 2       ``USAGE``         bad input: an invalid command line (argparse ``UsageError``; nothing was run)
                           or an invalid user-supplied value (``InputError`` or one of its subclasses:
                           ``NotFoundError`` for a missing input path / project / asset / layer,
                           ``NothingToUndoError`` / ``NothingToRedoError``); stdout carries
                           ``{"ok": false, "error": {"type": "UsageError" | "InputError" | ..., ...}}``
 3       ``RUNTIME``       a runtime / backend error (IO, ComfyUI, ConflictError, ProjectVersionError,
                           LayeredAssetError, unexpected); stdout carries ``{"ok": false, "error": ...}``
                           (or stdout was closed early, e.g. ``mode8 ... | head``: nothing more is written)
======  ================  ==========================================================================
"""
from __future__ import annotations

OK = 0
CHECK_FAILED = 1
USAGE = 2
RUNTIME = 3

EXIT_CODES: dict[str, int] = {"OK": OK, "CHECK_FAILED": CHECK_FAILED, "USAGE": USAGE, "RUNTIME": RUNTIME}

DESCRIPTIONS: dict[str, str] = {
    "OK": 'The command succeeded (and every check it reports passed); stdout holds its JSON report with '
    '"ok": true.',
    "CHECK_FAILED": "The command ran but a check it reports failed (lint, quality-strict, verify, doctor, gen, "
    "inpaint, cast, autotile, ui lint, starter lint, setup download); stdout holds the full JSON report, whose "
    'top-level "pass" is false.',
    "USAGE": "Bad input. Either an invalid command line (argparse usage error; nothing ran): stdout holds "
    '{"ok": false, "error": {"type": "UsageError", "msg", "usage"}} and the human message goes to stderr; or an '
    "invalid user-supplied value (format, palette, name, size, margins, color, scale, pixels_per_unit, emissive "
    "token, template, kind / style, fps, conflicting options, init config conflict, malformed JSON input file): "
    'stdout holds {"ok": false, "error": {"type": "InputError", "msg", ...}}; a missing input path, project, '
    'asset or layer is the InputError subclass NotFoundError ({"type": "NotFoundError", "msg", "path"?}).',
    "RUNTIME": "A runtime or backend error (IO, ComfyUI, ConflictError, ProjectVersionError, LayeredAssetError, "
    'unexpected exceptions); stdout holds {"ok": false, "error": {"type", "msg", ...}}. Also used when stdout '
    "is closed early (e.g. `mode8 ... | head`): output stops silently, with no traceback.",
}

__all__ = ["CHECK_FAILED", "DESCRIPTIONS", "EXIT_CODES", "OK", "RUNTIME", "USAGE"]
