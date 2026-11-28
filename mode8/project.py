"""File-backed Mode 8 project format: provenance, operation journal, sparse overrides.

A project is a plain directory that is git-diffable and equally easy for a GUI,
a CLI, or an agent to read and write::

    <project_root>/
      mode8.toml                  # project config (flat TOML, see init_project)
      palettes/                   # optional local .gpl palettes
      assets/<asset_name>/
        master.png                # canonical RGBA sprite PNG (always engine-ready)
        master.m8.json            # provenance sidecar
        draft.png                 # optional 1x pose draft
        parts.png                 # optional indexed part-label map
        pins.png                  # optional pin mask (alpha >= 128 = hand-painted, pinned)
        rig.json                  # optional custom rig spec
        layers/layers.json        # optional layer stack {"version": 1, "layers": [...]} + layers/<id>.png
        frames/<frame>.png        # derived rig output (with overrides composed in)
        overrides/<frame>.png     # sparse per-frame hand edits (see below)
      .mode8/
        candidates/<job_id>/      # retained generation candidates
        history.jsonl             # append-only operation journal
        snapshots/<sha256>.<ext>  # content-addressed file snapshots for undo/redo

Layer stacks
------------
When ``layers/layers.json`` exists the asset is *layered*: ``master.png`` always
equals the flattened stack (bottom -> top, honoring ``visible`` / ``opacity``) and
every layer operation (:meth:`Mode8Project.add_layer`, ``save_layer``,
``merge_layer_down``, ``wrap_shift`` ...) is one journal entry, so a single undo
reverts the layer files, ``layers.json`` and the re-flattened master together.
Flat writes via :meth:`Mode8Project.save_master` are refused on layered assets
(:class:`LayeredAssetError`) unless ``on_layers="flatten"`` drops the stack.

Override PNG convention (lossless, standard 8-bit RGBA)
-------------------------------------------------------
Each pixel of ``overrides/<frame>.png`` means:

* ``alpha == 0``   -> **inherit**: use the rig output pixel unchanged.
* ``alpha == 1``   -> **erase**: force the pixel to fully transparent ``(0, 0, 0, 0)``
  (RGB of an erase pixel is ignored; writers emit ``(0, 0, 0, 1)``).
* ``alpha >= 2``   -> **paint**: replace the rig pixel with the override RGBA
  verbatim (``alpha == 255`` is the normal opaque pixel-art case).

Edited pixels with alpha 0 or 1 are both treated as "transparent"; every
other RGBA value round-trips exactly. Two fully transparent pixels compare
equal regardless of their RGB.

Journal and undo/redo
---------------------
Every mutating operation is a transaction that snapshots each touched file
(before and after) into ``.mode8/snapshots`` and records the exact sidecar keys
it changed. Undo/redo are themselves journaled operations (``op == "undo"`` /
``"redo"`` with ``meta.undoes`` / ``meta.redoes``), so history is never
rewritten and any actor ("human", "agent", "cli") can undo any other actor's
edit. Derived ``frames/`` written by :meth:`Mode8Project.record_frames_generated`
are not journaled (they can always be regenerated).
"""
from __future__ import annotations

import contextlib
import copy
import hashlib
import io
import json
import math
import os
import re
import tempfile
import threading
import tomllib
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

import numpy as np
from PIL import Image

try:  # POSIX advisory locking; harmless no-op elsewhere.
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX
    fcntl = None  # type: ignore[assignment]

PROJECT_FORMAT_VERSION = 1
CONFIG_FILE = "mode8.toml"
META_DIR = ".mode8"
SIDECAR_SCHEMA = "mode8.asset/1"
ACTORS = ("human", "agent", "cli")

INHERIT_ALPHA = 0
ERASE_ALPHA = 1
ERASE_PIXEL = (0, 0, 0, ERASE_ALPHA)
PIN_THRESHOLD = 128

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_LAYER_FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\.png$")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_OP_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
RESERVED_OPS = frozenset({"undo", "redo"})
MAX_LAYERS = 32
LAYERS_FORMAT_VERSION = 1
_ON_LAYERS = ("error", "flatten")


def is_sha256(value: Any) -> bool:
    """True if ``value`` is a lowercase hex SHA-256 digest (safe to use in a path)."""
    return isinstance(value, str) and _SHA256_RE.fullmatch(value) is not None
# Sidecar keys maintained automatically; never part of an undo patch.
_SIDECAR_BOOKKEEPING = ("sha256", "updated_at")


class ConflictError(Exception):
    """Optimistic-concurrency failure: the file changed since the caller read it."""

    def __init__(self, path: str | Path, expected_hash: str | None, actual_hash: str | None):
        self.path = str(path)
        self.expected_hash = expected_hash
        self.actual_hash = actual_hash
        super().__init__(
            f"conflict on {self.path}: expected sha256 {expected_hash}, found {actual_hash}"
        )


class LayeredAssetError(ValueError):
    """A flat-master write was attempted on an asset that has a layer stack.

    ``asset`` and ``layer_count`` let callers (Studio, MCP) report a structured
    ``409 {layered: true, layer_count}`` instead of silently dropping layers.
    """

    def __init__(self, message: str, asset: str | None = None, layer_count: int = 0):
        super().__init__(message)
        self.asset = asset
        self.layer_count = int(layer_count)


# ---------------------------------------------------------------------------
# Hashing and atomic writes
# ---------------------------------------------------------------------------

def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str | Path) -> str | None:
    """SHA-256 of a file's bytes, or ``None`` if it does not exist."""
    p = Path(path)
    if not p.is_file():
        return None
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_write_bytes(path: str | Path, data: bytes) -> str:
    """Write via a temp file in the same directory + ``os.replace``; returns sha256."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{p.name}.", suffix=".tmp", dir=p.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, p)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise
    return sha256_bytes(data)


def _json_bytes(obj: Any) -> bytes:
    return (json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def atomic_write_json(path: str | Path, obj: dict | list) -> str:
    """Deterministic, diff-friendly JSON (sorted keys, 2-space indent)."""
    return atomic_write_bytes(path, _json_bytes(obj))


def _rgba(im: Image.Image) -> Image.Image:
    return im if im.mode == "RGBA" else im.convert("RGBA")


def png_bytes(im: Image.Image) -> bytes:
    """Deterministic PNG encoding (no metadata) of an image, preserving P/L/RGBA modes."""
    buf = io.BytesIO()
    if im.mode not in ("RGBA", "RGB", "P", "L", "LA", "1"):
        im = im.convert("RGBA")
    im.save(buf, format="PNG", optimize=False)
    return buf.getvalue()


def atomic_write_image(path: str | Path, im: Image.Image) -> str:
    return atomic_write_bytes(path, png_bytes(im))


def _load_rgba(path: Path) -> Image.Image:
    with Image.open(path) as im:
        return _rgba(im).copy()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _validate_name(name: str, kind: str = "name") -> str:
    if not isinstance(name, str) or not _NAME_RE.match(name) or ".." in name:
        raise ValueError(f"invalid {kind} {name!r}: use letters, digits, '_', '-', '.'")
    return name


def validate_op(op: str, allow_reserved: bool = False) -> str:
    """Validate a journal operation name; ``undo``/``redo`` are reserved for :meth:`Mode8Project._restore`.

    A caller-chosen op named ``undo``/``redo`` would be replayed by the undo state machine as a
    real undo/redo and corrupt the history stack, so those names are rejected unless internal.
    """
    if not isinstance(op, str) or not _OP_RE.fullmatch(op):
        raise ValueError(f"invalid op name {op!r}: use 1-64 chars of [A-Za-z0-9_.-], starting alphanumeric")
    if op in RESERVED_OPS and not allow_reserved:
        raise ValueError(f"op name {op!r} is reserved for undo/redo")
    return op


def _validate_actor(actor: str) -> str:
    if actor not in ACTORS:
        raise ValueError(f"actor must be one of {ACTORS}, got {actor!r}")
    return actor


# ---------------------------------------------------------------------------
# Minimal TOML writer (read side uses stdlib tomllib)
# ---------------------------------------------------------------------------

_BARE_KEY = re.compile(r"^[A-Za-z0-9_-]+$")


def _toml_key(k: str) -> str:
    return k if _BARE_KEY.match(k) else json.dumps(k, ensure_ascii=False)


def _toml_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if math.isnan(v):
            return "nan"
        if math.isinf(v):
            return "inf" if v > 0 else "-inf"
        return repr(v)
    if isinstance(v, str):
        # JSON string escapes are a subset of TOML basic-string escapes.
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{_toml_key(k)} = {_toml_value(x)}" for k, x in v.items()) + " }"
    raise TypeError(f"cannot encode {type(v).__name__} as TOML")


def dumps_toml(data: dict) -> str:
    """Serialize a dict of scalars/lists/nested dicts to TOML (``None`` values are dropped)."""
    blocks: list[str] = []

    def emit(d: dict, header: str | None) -> None:
        scalars = [f"{_toml_key(k)} = {_toml_value(v)}" for k, v in d.items()
                   if v is not None and not isinstance(v, dict)]
        if header is not None:
            scalars.insert(0, f"[{header}]")
        if scalars:
            blocks.append("\n".join(scalars))
        for k, v in d.items():
            if isinstance(v, dict):
                emit(v, f"{header}.{_toml_key(k)}" if header else _toml_key(k))

    emit(data, None)
    return "\n\n".join(blocks) + "\n"


# ---------------------------------------------------------------------------
# Pure override helpers
# ---------------------------------------------------------------------------

def _arr(im: Image.Image) -> np.ndarray:
    return np.array(_rgba(im), dtype=np.uint8)


def _canon(a: np.ndarray) -> np.ndarray:
    """Canonical RGBA: every pixel with alpha <= 1 becomes (0, 0, 0, 0)."""
    out = a.copy()
    out[out[..., 3] <= ERASE_ALPHA] = 0
    return out


def compute_override_diff(rig_frame: Image.Image, edited_frame: Image.Image) -> Image.Image:
    """Sparse RGBA diff so ``compose_frame_with_override(rig, diff) == edited``.

    Unchanged pixels become inherit (alpha 0), pixels made transparent become
    erase (alpha 1) and everything else is stored verbatim as paint.
    """
    r, e = _arr(rig_frame), _arr(edited_frame)
    if r.shape != e.shape:
        raise ValueError(f"frame size mismatch: rig {r.shape[1::-1]} vs edited {e.shape[1::-1]}")
    rc, ec = _canon(r), _canon(e)
    changed = np.any(rc != ec, axis=-1)
    out = np.zeros_like(e)
    paint = changed & (ec[..., 3] > 0)
    erase = changed & (ec[..., 3] == 0)
    out[paint] = e[paint]
    out[erase] = ERASE_PIXEL
    return Image.fromarray(out, "RGBA")


def compose_frame_with_override(rig_frame: Image.Image, override_im: Image.Image) -> Image.Image:
    """Apply a sparse override PNG over a rig frame (see module docstring)."""
    r, o = _arr(rig_frame), _arr(override_im)
    if r.shape != o.shape:
        raise ValueError(f"frame size mismatch: rig {r.shape[1::-1]} vs override {o.shape[1::-1]}")
    out = r.copy()
    out[o[..., 3] == ERASE_ALPHA] = 0
    paint = o[..., 3] > ERASE_ALPHA
    out[paint] = o[paint]
    return Image.fromarray(out, "RGBA")


def override_stats(override_im: Image.Image) -> dict:
    a = _arr(override_im)[..., 3]
    return {
        "pixels": int(np.count_nonzero(a)),
        "paint_pixels": int(np.count_nonzero(a > ERASE_ALPHA)),
        "erase_pixels": int(np.count_nonzero(a == ERASE_ALPHA)),
    }


def flatten_layers(layers: list[dict], images: dict[str, Image.Image]) -> Image.Image:
    """Alpha-composite visible layers bottom (index 0) to top, honoring opacity 0..255."""
    size = None
    canvas = None
    for layer in layers:
        im = _rgba(images[layer["id"]])
        if size is None:
            size = im.size
            canvas = Image.new("RGBA", size, (0, 0, 0, 0))
        elif im.size != size:
            raise ValueError(f"layer {layer['id']!r} is {im.size}, expected {size}")
        if not layer.get("visible", True):
            continue
        opacity = int(layer.get("opacity", 255))
        if opacity <= 0:
            continue
        if opacity < 255:
            a = np.array(im, dtype=np.uint16)
            a[..., 3] = (a[..., 3] * opacity + 127) // 255
            im = Image.fromarray(a.astype(np.uint8), "RGBA")
        canvas = Image.alpha_composite(canvas, im)
    if canvas is None:
        raise ValueError("layer stack is empty")
    return canvas


# ---------------------------------------------------------------------------
# Sidecar path helpers
# ---------------------------------------------------------------------------

_MISSING = object()


def _get_path(d: dict, path: list[str]) -> Any:
    cur: Any = d
    for k in path:
        if not isinstance(cur, dict) or k not in cur:
            return _MISSING
        cur = cur[k]
    return cur


def _set_path(d: dict, path: list[str], value: Any) -> None:
    cur = d
    for k in path[:-1]:
        nxt = cur.get(k)
        if not isinstance(nxt, dict):
            nxt = cur[k] = {}
        cur = nxt
    cur[path[-1]] = value


def _del_path(d: dict, path: list[str]) -> None:
    parents = [d]
    cur = d
    for k in path[:-1]:
        cur = cur.get(k) if isinstance(cur, dict) else None
        if not isinstance(cur, dict):
            return
        parents.append(cur)
    cur.pop(path[-1], None)
    # prune now-empty parent dicts
    for i in range(len(path) - 1, 0, -1):
        if not parents[i]:
            parents[i - 1].pop(path[i - 1], None)
        else:
            break


# ---------------------------------------------------------------------------
# Project init
# ---------------------------------------------------------------------------

def _default_config(name: str, default_palette: str, default_size: tuple[int, int], comfy_url: str) -> dict:
    return {
        "name": name,
        "version": PROJECT_FORMAT_VERSION,
        "default_palette": default_palette,
        "default_size": [int(default_size[0]), int(default_size[1])],
        "comfy_url": comfy_url,
        "export": {"out_dir": "export", "format": "png"},
    }


def init_project(
    root: str | Path,
    name: str | None = None,
    default_palette: str = "nes_crimson_hero",
    default_size: tuple[int, int] = (32, 36),
    comfy_url: str = "http://127.0.0.1:8188",
) -> dict:
    """Create (or complete) a project directory; never overwrites an existing config."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    for sub in ("palettes", "assets", f"{META_DIR}/snapshots", f"{META_DIR}/candidates"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    gi = root / META_DIR / ".gitignore"
    if not gi.exists():
        atomic_write_bytes(gi, b"# retained generation candidates are local-only\ncandidates/\nlock\n")
    cfg_path = root / CONFIG_FILE
    if cfg_path.exists():
        return Mode8Project(root).load_config()
    cfg = _default_config(name or root.resolve().name, default_palette, default_size, comfy_url)
    atomic_write_bytes(cfg_path, dumps_toml(cfg).encode("utf-8"))
    return cfg


# ---------------------------------------------------------------------------
# Transactions
# ---------------------------------------------------------------------------

class _Txn:
    """Collects file writes + sidecar key changes for one journaled operation."""

    def __init__(self, project: "Mode8Project", asset: str, actor: str, op: str,
                 _allow_reserved: bool = False):
        self.p = project
        self.asset = asset
        self.actor = _validate_actor(actor)
        self.op = validate_op(op, allow_reserved=_allow_reserved)
        self.files: dict[str, dict] = {}
        self.sidecar_rel = f"assets/{asset}/master.m8.json"
        self.sidecar = project._read_sidecar(asset)
        self._sc_before: dict[tuple[str, ...], Any] = {}
        self.committed = False

    # -- files ---------------------------------------------------------
    def _touch(self, rel: str) -> Path:
        path = self.p.resolve_path(rel)
        if rel not in self.files:
            sha, snap = self.p._snapshot_existing(path)
            self.files[rel] = {"path": rel, "before_sha256": sha, "snapshot_before": snap}
        return path

    def write_bytes(self, rel: str, data: bytes) -> str:
        return atomic_write_bytes(self._touch(rel), data)

    def write_image(self, rel: str, im: Image.Image) -> str:
        return self.write_bytes(rel, png_bytes(im))

    def write_json(self, rel: str, obj: Any) -> str:
        return self.write_bytes(rel, _json_bytes(obj))

    def delete(self, rel: str) -> None:
        path = self._touch(rel)
        with contextlib.suppress(FileNotFoundError):
            path.unlink()

    # -- sidecar -------------------------------------------------------
    def _remember(self, path: list[str]) -> None:
        key = tuple(path)
        if key not in self._sc_before:
            cur = _get_path(self.sidecar, path)
            self._sc_before[key] = cur if cur is _MISSING else copy.deepcopy(cur)

    def set(self, path: list[str] | str, value: Any) -> None:
        path = [path] if isinstance(path, str) else list(path)
        self._remember(path)
        _set_path(self.sidecar, path, copy.deepcopy(value))

    def unset(self, path: list[str] | str) -> None:
        path = [path] if isinstance(path, str) else list(path)
        self._remember(path)
        _del_path(self.sidecar, path)

    # -- commit --------------------------------------------------------
    def commit(self, meta: dict | None = None, primary: str | None = None) -> dict:
        patch = []
        for key, before in self._sc_before.items():
            after = _get_path(self.sidecar, list(key))
            if before is _MISSING and after is _MISSING:
                continue
            if before is not _MISSING and after is not _MISSING and before == after:
                continue
            patch.append({
                "path": list(key),
                "before_exists": before is not _MISSING,
                "before": None if before is _MISSING else before,
                "after_exists": after is not _MISSING,
                "after": None if after is _MISSING else copy.deepcopy(after),
            })
        self.p._write_sidecar(self.asset, self.sidecar)

        files = []
        for rel, rec in self.files.items():
            sha, snap = self.p._snapshot_existing(self.p.resolve_path(rel))
            rec = dict(rec, after_sha256=sha, snapshot_after=snap)
            files.append(rec)
        prim = None
        if primary and primary in self.files:
            prim = next(f for f in files if f["path"] == primary)
        elif files:
            prim = files[0]
        entry = {
            "id": f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')}-{uuid.uuid4().hex[:8]}",
            "ts": _now(),
            "actor": self.actor,
            "op": self.op,
            "asset": self.asset,
            "target_file": prim["path"] if prim else self.sidecar_rel,
            "before_sha256": prim["before_sha256"] if prim else None,
            "after_sha256": prim["after_sha256"] if prim else None,
            "snapshot_before": prim["snapshot_before"] if prim else None,
            "snapshot_after": prim["snapshot_after"] if prim else None,
            "files": files,
            "sidecar_patch": patch,
            "meta": meta or {},
        }
        self.p._append_history(entry)
        self.committed = True
        return entry

    def rollback(self) -> None:
        """Best-effort revert of every file written so far (uncommitted transactions only).

        The sidecar is only written by :meth:`commit`, so it never needs reverting here.
        """
        if self.committed:
            return
        for rel, rec in reversed(list(self.files.items())):
            path = self.p.resolve_path(rel)
            snap = rec.get("snapshot_before")
            if snap is None:
                with contextlib.suppress(FileNotFoundError):
                    path.unlink()
            else:
                atomic_write_bytes(path, self.p.resolve_path(snap).read_bytes())


# ---------------------------------------------------------------------------
# Project
# ---------------------------------------------------------------------------

class Mode8Project:
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        if not self.root.is_dir():
            raise FileNotFoundError(f"project root not found: {self.root}")
        self._lock_depth = threading.local()

    # -- layout --------------------------------------------------------
    @property
    def meta_dir(self) -> Path:
        return self.root / META_DIR

    @property
    def history_path(self) -> Path:
        return self.meta_dir / "history.jsonl"

    @property
    def snapshots_dir(self) -> Path:
        return self.meta_dir / "snapshots"

    def asset_dir(self, name: str) -> Path:
        return self.resolve_path(f"assets/{_validate_name(name, 'asset name')}")

    def candidate_dir(self, job_id: str) -> Path:
        d = self.resolve_path(f"{META_DIR}/candidates/{_validate_name(job_id, 'job id')}")
        d.mkdir(parents=True, exist_ok=True)
        return d

    def resolve_path(self, rel_path: str) -> Path:
        """Resolve a project-relative path, refusing anything that escapes the root.

        Absolute paths, ``..`` traversal and symlinks pointing outside the root
        all raise ``ValueError``.
        """
        if not isinstance(rel_path, str) or not rel_path or "\x00" in rel_path:
            raise ValueError(f"invalid project path {rel_path!r}")
        if rel_path.startswith(("/", "\\")) or Path(rel_path).is_absolute() or re.match(r"^[A-Za-z]:", rel_path):
            raise ValueError(f"absolute paths are not allowed: {rel_path!r}")
        parts = re.split(r"[\\/]+", rel_path)
        if ".." in parts:
            raise ValueError(f"path escapes project root: {rel_path!r}")
        candidate = (self.root / rel_path).resolve()
        try:
            candidate.relative_to(self.root)
        except ValueError:
            raise ValueError(f"path escapes project root: {rel_path!r}") from None
        return candidate

    def snapshot_path(self, sha: Any, ext: str = ".png") -> Path | None:
        """Path of a content-addressed snapshot, or ``None`` for an invalid digest.

        Digests read from sidecars/journal entries are untrusted; only a strict
        64-char lowercase hex digest is ever turned into a filesystem path.
        """
        if not is_sha256(sha) or not re.fullmatch(r"\.[a-z0-9]{1,8}", ext):
            return None
        return self.resolve_path(f"{META_DIR}/snapshots/{sha}{ext}")

    def rel(self, path: Path) -> str:
        return Path(path).resolve().relative_to(self.root).as_posix()

    # -- locking -------------------------------------------------------
    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        depth = getattr(self._lock_depth, "n", 0)
        if depth or fcntl is None:
            self._lock_depth.n = depth + 1
            try:
                yield
            finally:
                self._lock_depth.n = depth
            return
        self.meta_dir.mkdir(parents=True, exist_ok=True)
        with open(self.meta_dir / "lock", "a+b") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            self._lock_depth.n = 1
            try:
                yield
            finally:
                self._lock_depth.n = 0
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    # -- config --------------------------------------------------------
    def load_config(self) -> dict:
        path = self.root / CONFIG_FILE
        if not path.is_file():
            raise FileNotFoundError(f"not a Mode 8 project (missing {CONFIG_FILE}): {self.root}")
        with path.open("rb") as fh:
            cfg = tomllib.load(fh)
        defaults = _default_config(self.root.name, "nes_crimson_hero", (32, 36), "http://127.0.0.1:8188")
        for k, v in defaults.items():
            cfg.setdefault(k, v)
        return cfg

    def save_config(self, cfg: dict) -> None:
        atomic_write_bytes(self.root / CONFIG_FILE, dumps_toml(cfg).encode("utf-8"))

    # -- snapshots / journal --------------------------------------------
    def _snapshot_existing(self, path: Path) -> tuple[str | None, str | None]:
        if not path.is_file():
            return None, None
        data = path.read_bytes()
        sha = sha256_bytes(data)
        ext = path.suffix.lower() or ".bin"
        snap = self.snapshots_dir / f"{sha}{ext}"
        if not snap.exists():
            atomic_write_bytes(snap, data)
        return sha, self.rel(snap)

    def _snapshot_image(self, im: Image.Image) -> str:
        data = png_bytes(_rgba(im))
        sha = sha256_bytes(data)
        snap = self.snapshots_dir / f"{sha}.png"
        if not snap.exists():
            atomic_write_bytes(snap, data)
        return sha

    def _append_history(self, entry: dict) -> None:
        self.meta_dir.mkdir(parents=True, exist_ok=True)
        line = (json.dumps(entry, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
        fd = os.open(self.history_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        try:
            os.write(fd, line)
            os.fsync(fd)
        finally:
            os.close(fd)

    def _read_history(self) -> list[dict]:
        if not self.history_path.is_file():
            return []
        out = []
        with self.history_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue  # tolerate a torn final line
        return out

    def history(self, asset: str | None = None, limit: int = 50) -> list[dict]:
        """Journal entries (oldest first), optionally filtered to one asset; last ``limit``."""
        entries = self._read_history()
        if asset is not None:
            entries = [e for e in entries if e.get("asset") == asset]
        return entries[-limit:] if limit and limit > 0 else entries

    # -- sidecar -------------------------------------------------------
    def _sidecar_path(self, name: str) -> Path:
        return self.asset_dir(name) / "master.m8.json"

    def _read_sidecar(self, name: str) -> dict:
        p = self._sidecar_path(name)
        if not p.is_file():
            return {}
        return json.loads(p.read_text(encoding="utf-8"))

    def _write_sidecar(self, name: str, sidecar: dict) -> None:
        p = self._sidecar_path(name)
        content = {k: v for k, v in sidecar.items() if k not in _SIDECAR_BOOKKEEPING}
        if not content:
            with contextlib.suppress(FileNotFoundError):
                p.unlink()
            return
        sidecar["sha256"] = sha256_file(self.asset_dir(name) / "master.png")
        sidecar["updated_at"] = _now()
        atomic_write_json(p, sidecar)

    # -- assets ----------------------------------------------------------
    def _require_asset(self, name: str) -> Path:
        d = self.asset_dir(name)
        # resolve_path rejects a master.png symlinked outside the project root.
        if not self.resolve_path(f"assets/{name}/master.png").is_file():
            raise FileNotFoundError(f"asset not found: {name}")
        return d

    def create_asset(
        self,
        name: str,
        master: Image.Image | None = None,
        size: tuple[int, int] | None = None,
        palette: str | None = None,
        draft: Image.Image | None = None,
        provenance: dict | None = None,
        actor: str = "cli",
    ) -> dict:
        _validate_name(name, "asset name")
        cfg = self.load_config()
        with self._locked():
            d = self.asset_dir(name)
            if (d / "master.png").exists():
                raise FileExistsError(f"asset already exists: {name}")
            if master is None:
                w, h = size or tuple(cfg["default_size"])
                master = Image.new("RGBA", (int(w), int(h)), (0, 0, 0, 0))
            master = _rgba(master)
            base = f"assets/{name}"
            txn = _Txn(self, name, actor, "create_asset")
            txn.write_image(f"{base}/master.png", master)
            if draft is not None:
                txn.write_image(f"{base}/draft.png", draft)
            sidecar = {
                "schema": SIDECAR_SCHEMA,
                "name": name,
                "size": list(master.size),
                "palette": palette or cfg.get("default_palette"),
                "prompt": None,
                "preset": None,
                "seed": None,
                "draft": "draft.png" if draft is not None else None,
                "lint": None,
                "input_hashes": {},
                "created_at": _now(),
            }
            sidecar.update(provenance or {})
            for k, v in sidecar.items():
                txn.set(k, v)
            entry = txn.commit(primary=f"{base}/master.png")
        return {"asset": name, "sha256": entry["after_sha256"], "entry_id": entry["id"]}

    def get_asset(self, name: str) -> dict:
        d = self._require_asset(name)
        sidecar = self._read_sidecar(name)
        with Image.open(d / "master.png") as im:
            size = list(im.size)
        try:
            layers = self.get_layers(name)
        except ValueError:  # malformed/unsafe stack: surface the raw document, never crash listing
            lj = d / "layers" / "layers.json"
            layers = json.loads(lj.read_text(encoding="utf-8")) if lj.is_file() and not lj.is_symlink() else None
        frames = sorted(p.stem for p in (d / "frames").glob("*.png")) if (d / "frames").is_dir() else []
        overrides = sorted(p.stem for p in (d / "overrides").glob("*.png")) if (d / "overrides").is_dir() else []
        return {
            "name": name,
            "path": self.rel(d),
            "size": size,
            "palette": sidecar.get("palette"),
            "master_sha256": sha256_file(d / "master.png"),
            "sidecar": sidecar,
            "layers": layers,
            "frames": frames,
            "overrides": overrides,
            "has_draft": (d / "draft.png").is_file(),
            "has_parts": (d / "parts.png").is_file(),
            "has_pins": (d / "pins.png").is_file(),
            "has_rig": (d / "rig.json").is_file(),
            "stale": self.is_frames_stale(name),
        }

    def list_assets(self) -> list[dict]:
        adir = self.root / "assets"
        out = []
        if not adir.is_dir():
            return out
        for d in sorted(adir.iterdir()):
            if not d.is_dir() or not _NAME_RE.match(d.name) or not (d / "master.png").is_file():
                continue
            a = self.get_asset(d.name)
            out.append({
                "name": a["name"],
                "size": a["size"],
                "palette": a["palette"],
                "has_draft": a["has_draft"],
                "has_parts": a["has_parts"],
                "has_rig": a["has_rig"],
                "frame_count": len(a["frames"]),
                "override_count": len(a["overrides"]),
                "stale": a["stale"],
                "master_sha256": a["master_sha256"],
            })
        return out

    def _check_expected(self, path: Path, expected_sha256: str | None) -> None:
        if expected_sha256 is None:
            return
        actual = sha256_file(path)
        if actual != expected_sha256:
            raise ConflictError(self.rel(path), expected_sha256, actual)

    def save_master(
        self,
        name: str,
        im: Image.Image,
        expected_sha256: str | None = None,
        actor: str = "cli",
        op: str = "save_master",
        provenance_patch: dict | None = None,
        update_pins: bool = False,
        on_layers: str = "error",
    ) -> dict:
        """Atomically replace ``master.png`` (journaled, snapshot-backed).

        With ``expected_sha256`` the write is refused with :class:`ConflictError`
        if the master changed since the caller read it. With ``update_pins`` every
        pixel that differs from the previous master is OR-ed into ``pins.png``.

        On a layered asset (``layers/layers.json`` exists) the flat write would
        desynchronize ``master.png`` from its layer stack, so by default
        (``on_layers="error"``) it raises :class:`LayeredAssetError`. With
        ``on_layers="flatten"`` the layer stack is dropped in the same journal
        entry, so one undo restores both the previous master and every layer.
        """
        validate_op(op)
        if on_layers not in _ON_LAYERS:
            raise ValueError(f"on_layers must be one of {_ON_LAYERS}, got {on_layers!r}")
        im = _rgba(im)
        with self._locked():
            d = self._require_asset(name)
            mpath = d / "master.png"
            self._check_expected(mpath, expected_sha256)
            stack = self._read_stack(name)[0]
            if stack is not None and on_layers == "error":
                raise LayeredAssetError(
                    f"asset {name!r} has {len(stack)} layers; edit a layer or pass on_layers='flatten'",
                    asset=name, layer_count=len(stack))
            base = f"assets/{name}"
            txn = _Txn(self, name, actor, op)
            try:
                pins_changed = 0
                if update_pins:
                    pins_changed = self._or_pins(txn, name, _load_rgba(mpath), im)
                if stack is not None:
                    self._drop_stack(txn, name)
                txn.write_image(f"{base}/master.png", im)
                if list(im.size) != txn.sidecar.get("size"):
                    txn.set("size", list(im.size))
                for k, v in (provenance_patch or {}).items():
                    txn.set(k, v)
                meta: dict = {"pins_changed": pins_changed} if update_pins else {}
                if stack is not None:
                    meta["layers_dropped"] = [l["id"] for l in stack]
                entry = txn.commit(meta=meta, primary=f"{base}/master.png")
            finally:
                txn.rollback()
            if stack is not None:
                self._prune_layers_dir(name)
        out = {
            "asset": name,
            "sha256": entry["after_sha256"],
            "previous_sha256": entry["before_sha256"],
            "entry_id": entry["id"],
            "pins_changed": pins_changed,
        }
        if stack is not None:
            out["layers_dropped"] = len(stack)
        return out

    def _or_pins(self, txn: "_Txn", name: str, old: Image.Image, new: Image.Image) -> int:
        """OR every pixel that differs between ``old`` and ``new`` into ``pins.png``; returns new pins."""
        if old.size != new.size:
            return 0
        d = self.asset_dir(name)
        changed = np.any(_canon(_arr(old)) != _canon(_arr(new)), axis=-1)
        ppath = d / "pins.png"
        if ppath.is_file():
            prev = _arr(_load_rgba(ppath))
            pinned = prev[..., 3] >= PIN_THRESHOLD if prev.shape[:2] == changed.shape else np.zeros_like(changed)
        else:
            pinned = np.zeros_like(changed)
        new_pins = pinned | changed
        pins_changed = int(np.count_nonzero(new_pins & ~pinned))
        if pins_changed or not ppath.is_file():
            pa = np.zeros(changed.shape + (4,), dtype=np.uint8)
            pa[new_pins] = (255, 255, 255, 255)
            txn.write_image(f"assets/{name}/pins.png", Image.fromarray(pa, "RGBA"))
        return pins_changed

    # -- layer stack -------------------------------------------------------
    def _layers_rel(self, name: str, fname: str) -> str:
        """Confined, symlink-free project-relative path of ``assets/<name>/layers/<fname>``."""
        _validate_name(name, "asset name")
        if fname != "layers.json" and (not _LAYER_FILE_RE.match(fname) or ".." in fname):
            raise ValueError(f"invalid layer file {fname!r}")
        rel = f"assets/{name}/layers/{fname}"
        ldir = self.asset_dir(name) / "layers"
        if ldir.is_symlink() or (self.root / rel).is_symlink():
            raise ValueError(f"refusing symlinked layer path {rel!r}")
        path = self.resolve_path(rel)
        if path.parent != ldir or path.name != fname:
            raise ValueError(f"layer path escapes asset {name!r}: {rel!r}")
        return rel

    @staticmethod
    def _normalize_stack(layers: list[dict]) -> list[dict]:
        norm: list[dict] = []
        seen: set[str] = set()
        files: set[str] = set()
        for layer in layers:
            if not isinstance(layer, dict) or "id" not in layer:
                raise ValueError(f"invalid layer entry {layer!r}")
            lid = _validate_name(str(layer["id"]), "layer id")
            if lid in seen:
                raise ValueError(f"duplicate layer id {lid!r}")
            seen.add(lid)
            fname = layer.get("file") or f"{lid}.png"
            if not isinstance(fname, str) or not _LAYER_FILE_RE.match(fname) or ".." in fname:
                raise ValueError(f"invalid layer file {fname!r}")
            if fname in files:
                raise ValueError(f"duplicate layer file {fname!r}")
            files.add(fname)
            opacity = layer.get("opacity", 255)
            if isinstance(opacity, bool) or not isinstance(opacity, (int, float)) or opacity != int(opacity):
                raise ValueError(f"layer opacity must be an integer 0..255, got {opacity!r}")
            opacity = int(opacity)
            if not 0 <= opacity <= 255:
                raise ValueError(f"layer opacity must be 0..255, got {opacity}")
            norm.append({
                "id": lid,
                "name": str(layer.get("name", lid)),
                "visible": bool(layer.get("visible", True)),
                "opacity": opacity,
                "file": fname,
            })
        if not norm:
            raise ValueError("layer stack is empty")
        if len(norm) > MAX_LAYERS:
            raise ValueError(f"too many layers ({len(norm)} > {MAX_LAYERS})")
        return norm

    def _read_stack(self, name: str) -> tuple[list[dict] | None, str]:
        """``(layers bottom->top, format)``; ``(None, "v1")`` when the asset is not layered.

        Accepts both the versioned ``{"version": 1, "layers": [...]}`` document and the
        legacy bare-list format written by earlier :meth:`save_layer_stack` versions.
        """
        rel = self._layers_rel(name, "layers.json")
        path = self.resolve_path(rel)
        if not path.is_file():
            return None, "v1"
        doc = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(doc, list):
            return self._normalize_stack(doc), "legacy"
        if not isinstance(doc, dict) or not isinstance(doc.get("layers"), list):
            raise ValueError(f"malformed {rel}")
        if doc.get("version", LAYERS_FORMAT_VERSION) != LAYERS_FORMAT_VERSION:
            raise ValueError(f"unsupported layers.json version {doc.get('version')!r}")
        return self._normalize_stack(doc["layers"]), "v1"

    def _load_layer_images(self, name: str, stack: list[dict]) -> dict[str, Image.Image]:
        out = {}
        for layer in stack:
            path = self.resolve_path(self._layers_rel(name, layer["file"]))
            if not path.is_file():
                raise ValueError(f"layer {layer['id']!r} is missing its image {layer['file']!r}")
            out[layer["id"]] = _load_rgba(path)
        return out

    def _commit_stack(
        self,
        txn: "_Txn",
        name: str,
        stack: list[dict],
        images: dict[str, Image.Image],
        write_ids: set[str] | None = None,
        fmt: str = "v1",
    ) -> Image.Image:
        """Stage a whole layer stack into ``txn``: layer PNGs, ``layers.json``, flattened master.

        ``images`` must hold every layer of ``stack``; only ``write_ids`` (default: all)
        are (re)written. Layer PNGs no longer referenced are deleted. Everything lands
        in the caller's single transaction, so one undo reverts the entire operation.
        """
        stack = self._normalize_stack(stack)
        resolved = {l["id"]: _rgba(images[l["id"]]) for l in stack}
        flat = flatten_layers(stack, resolved)  # also validates equal layer sizes
        base = f"assets/{name}"
        for layer in stack:
            if write_ids is None or layer["id"] in write_ids:
                txn.write_image(self._layers_rel(name, layer["file"]), resolved[layer["id"]])
        keep = {l["file"] for l in stack}
        ldir = self.asset_dir(name) / "layers"
        if ldir.is_dir() and not ldir.is_symlink():
            for p in sorted(ldir.glob("*.png")):
                if p.name not in keep and not p.is_symlink() and _LAYER_FILE_RE.match(p.name):
                    txn.delete(self._layers_rel(name, p.name))
        doc: Any = stack if fmt == "legacy" else {"version": LAYERS_FORMAT_VERSION, "layers": stack}
        txn.write_json(self._layers_rel(name, "layers.json"), doc)
        txn.write_image(f"{base}/master.png", flat)
        if list(flat.size) != txn.sidecar.get("size"):
            txn.set("size", list(flat.size))
        return flat

    def _drop_stack(self, txn: "_Txn", name: str) -> None:
        """Stage removal of ``layers/layers.json`` and every layer PNG into ``txn``."""
        ldir = self.asset_dir(name) / "layers"
        if not ldir.is_dir() or ldir.is_symlink():
            return
        for p in sorted(ldir.glob("*.png")):
            if not p.is_symlink() and _LAYER_FILE_RE.match(p.name):
                txn.delete(self._layers_rel(name, p.name))
        txn.delete(self._layers_rel(name, "layers.json"))

    def _prune_layers_dir(self, name: str) -> None:
        ldir = self.asset_dir(name) / "layers"
        with contextlib.suppress(OSError):
            if ldir.is_dir() and not ldir.is_symlink() and not any(ldir.iterdir()):
                ldir.rmdir()

    def _layer_list(self, name: str, stack: list[dict] | None) -> list[dict] | None:
        if stack is None:
            return None
        out = []
        for layer in stack:
            out.append(dict(layer, sha256=sha256_file(self.resolve_path(self._layers_rel(name, layer["file"])))))
        return out

    def get_layers(self, name: str) -> list[dict] | None:
        """Layer stack bottom -> top (each with its PNG ``sha256``), or ``None`` if not layered."""
        with self._locked():
            self._require_asset(name)
            return self._layer_list(name, self._read_stack(name)[0])

    @staticmethod
    def _find_layer(stack: list[dict], layer_id: str) -> int:
        for i, layer in enumerate(stack):
            if layer["id"] == layer_id:
                return i
        raise ValueError(f"unknown layer id {layer_id!r}")

    @staticmethod
    def _check_layer_name(layer_name: Any) -> str:
        if not isinstance(layer_name, str) or not layer_name.strip() or len(layer_name) > 128 \
                or any(ord(c) < 32 for c in layer_name):
            raise ValueError(f"invalid layer name {layer_name!r}: 1-128 printable characters")
        return layer_name

    @staticmethod
    def _check_opacity(opacity: Any) -> int:
        if isinstance(opacity, bool) or not isinstance(opacity, int) or not 0 <= opacity <= 255:
            raise ValueError(f"layer opacity must be an integer 0..255, got {opacity!r}")
        return opacity

    @staticmethod
    def _unique_id(stack: list[dict], stem: str) -> str:
        ids = {l["id"] for l in stack}
        files = {l["file"] for l in stack}
        stem = stem[:110]
        numbered = stem == "layer"  # auto ids: layer-1, layer-2, ...; copies: x-copy, x-copy-2, ...
        for n in range(1, len(stack) + 3):
            cand = f"{stem}-{n}" if numbered or n > 1 else stem
            if cand not in ids and f"{cand}.png" not in files:
                return cand
        raise ValueError("could not allocate a unique layer id")  # pragma: no cover

    @contextlib.contextmanager
    def _stack_op(self, name: str, op: str, actor: str, expected_sha256: str | None,
                  require_layers: bool = True) -> Iterator[dict]:
        """Lock, verify the master hash, load the stack and open one rollback-safe txn.

        Yields a context dict (``stack``, ``fmt``, ``txn``, ``base``, ``prev``); the body
        stages its writes and stores ``ctx["meta"]``. The txn is committed (one journal
        entry) on success and rolled back on any exception.
        """
        validate_op(op)
        _validate_actor(actor)
        with self._locked():
            d = self._require_asset(name)
            self._check_expected(d / "master.png", expected_sha256)
            stack, fmt = self._read_stack(name)
            if stack is None and require_layers:
                raise ValueError(f"asset {name!r} has no layers")
            txn = _Txn(self, name, actor, op)
            ctx: dict = {"stack": stack, "fmt": fmt, "txn": txn, "base": f"assets/{name}",
                         "meta": {}, "result": {}}
            try:
                yield ctx
                entry = txn.commit(meta=ctx["meta"], primary=f"assets/{name}/master.png")
            finally:
                txn.rollback()
            final_stack = ctx.get("final_stack", ctx["stack"])
            if final_stack is None:
                self._prune_layers_dir(name)
            ctx["entry"] = entry
            ctx["out"] = {
                "asset": name,
                "sha256": sha256_file(d / "master.png"),
                "previous_sha256": entry["before_sha256"],
                "entry_id": entry["id"],
                "layers": self._layer_list(name, final_stack),
                **ctx["result"],
            }

    def save_layer_stack(
        self,
        name: str,
        layers: list[dict],
        images: dict[str, Image.Image],
        expected_sha256: str | None = None,
        actor: str = "human",
    ) -> dict:
        """Save ``layers/`` (json + pngs) and flatten visible layers into ``master.png``.

        ``images`` is keyed by layer id; layers without an entry keep their
        existing PNG on disk. Layer PNGs no longer referenced are removed. The
        on-disk ``layers.json`` format of an existing stack is preserved (a new
        stack is written in the legacy bare-list format for compatibility).
        """
        norm = self._normalize_stack(layers)
        with self._locked():
            d = self._require_asset(name)
            self._check_expected(d / "master.png", expected_sha256)
            existing, fmt = self._read_stack(name)
            fmt = "legacy" if existing is None else fmt
            resolved: dict[str, Image.Image] = {}
            for layer in norm:
                if layer["id"] in images:
                    resolved[layer["id"]] = _rgba(images[layer["id"]])
                else:
                    p = self.resolve_path(self._layers_rel(name, layer["file"]))
                    if not p.is_file():
                        raise ValueError(f"no image supplied for layer {layer['id']!r}")
                    resolved[layer["id"]] = _load_rgba(p)
            flatten_layers(norm, resolved)  # validate before any write
            txn = _Txn(self, name, actor, "save_layer_stack")
            try:
                self._commit_stack(txn, name, norm, resolved, write_ids=set(images), fmt=fmt)
                entry = txn.commit(meta={"layers": [l["id"] for l in norm]}, primary=f"assets/{name}/master.png")
            finally:
                txn.rollback()
        return {"asset": name, "sha256": entry["after_sha256"], "previous_sha256": entry["before_sha256"],
                "entry_id": entry["id"], "layers": norm}

    def init_layers(self, name: str, base_name: str = "Base", *, expected_sha256: str | None = None,
                    actor: str = "human") -> dict:
        """Promote the flat ``master.png`` into a one-layer stack (layer id ``base``)."""
        self._check_layer_name(base_name)
        with self._stack_op(name, "layers_init", actor, expected_sha256, require_layers=False) as ctx:
            if ctx["stack"] is not None:
                raise ValueError("asset already has layers")
            master = _load_rgba(self.asset_dir(name) / "master.png")
            stack = [{"id": "base", "name": base_name, "file": "base.png", "visible": True, "opacity": 255}]
            self._commit_stack(ctx["txn"], name, stack, {"base": master})
            ctx["final_stack"] = stack
            ctx["meta"] = {"layers": ["base"]}
        return ctx["out"]

    def add_layer(
        self,
        name: str,
        image: Image.Image | None = None,
        layer_name: str | None = None,
        layer_id: str | None = None,
        index: int | None = None,
        visible: bool = True,
        opacity: int = 255,
        *,
        expected_sha256: str | None = None,
        actor: str = "human",
    ) -> dict:
        """Insert a layer (default: blank, on top). A flat asset is promoted in the same entry."""
        self._check_opacity(opacity)
        if layer_name is not None:
            self._check_layer_name(layer_name)
        if layer_id is not None:
            _validate_name(layer_id, "layer id")
        if index is not None and (isinstance(index, bool) or not isinstance(index, int)):
            raise ValueError(f"layer index must be an integer, got {index!r}")
        with self._stack_op(name, "layer_add", actor, expected_sha256, require_layers=False) as ctx:
            master = _load_rgba(self.asset_dir(name) / "master.png")
            if ctx["stack"] is None:
                stack = [{"id": "base", "name": "Base", "file": "base.png", "visible": True, "opacity": 255}]
                images = {"base": master}
                ctx["meta"]["initialized"] = True
            else:
                stack = [dict(l) for l in ctx["stack"]]
                images = self._load_layer_images(name, stack)
            if len(stack) >= MAX_LAYERS:
                raise ValueError(f"asset {name!r} already has the maximum of {MAX_LAYERS} layers")
            if image is None:
                im = Image.new("RGBA", master.size, (0, 0, 0, 0))
            else:
                im = _rgba(image).copy()
                if im.size != master.size:
                    raise ValueError(f"layer size {im.size} does not match canvas {master.size}")
            lid = layer_id if layer_id is not None else self._unique_id(stack, "layer")
            if any(l["id"] == lid for l in stack) or any(l["file"] == f"{lid}.png" for l in stack):
                raise ValueError(f"duplicate layer id {lid!r}")
            pos = len(stack) if index is None else index
            if not 0 <= pos <= len(stack):
                raise ValueError(f"layer index {index} out of range 0..{len(stack)}")
            layer = {"id": lid, "name": layer_name if layer_name is not None else lid,
                     "file": f"{lid}.png", "visible": bool(visible), "opacity": opacity}
            stack.insert(pos, layer)
            images[lid] = im
            write = set(images) if ctx["stack"] is None else {lid}
            self._commit_stack(ctx["txn"], name, stack, images, write_ids=write)
            ctx["final_stack"] = stack
            ctx["meta"].update({"layer_id": lid, "index": pos})
            ctx["result"] = {"layer_id": lid, "index": pos}
        return ctx["out"]

    def save_layer(
        self,
        name: str,
        layer_id: str,
        image: Image.Image,
        expected_layer_sha256: str | None = None,
        update_pins: bool = False,
        *,
        expected_sha256: str | None = None,
        actor: str = "human",
        op: str = "layer_edit",
    ) -> dict:
        """Replace one layer's pixels and re-flatten ``master.png`` (optionally OR-ing pins)."""
        im = _rgba(image).copy()
        with self._stack_op(name, op, actor, expected_sha256) as ctx:
            stack = ctx["stack"]
            i = self._find_layer(stack, layer_id)
            lrel = self._layers_rel(name, stack[i]["file"])
            self._check_expected(self.resolve_path(lrel), expected_layer_sha256)
            images = self._load_layer_images(name, stack)
            if im.size != images[layer_id].size:
                raise ValueError(f"layer size {im.size} does not match canvas {images[layer_id].size}")
            old_flat = _load_rgba(self.asset_dir(name) / "master.png")
            images[layer_id] = im
            new_flat = flatten_layers(stack, images)
            pins_changed = 0
            if update_pins:
                pins_changed = self._or_pins(ctx["txn"], name, old_flat, new_flat)
            self._commit_stack(ctx["txn"], name, stack, images, write_ids={layer_id})
            ctx["meta"] = {"layer_id": layer_id, **({"pins_changed": pins_changed} if update_pins else {})}
            ctx["result"] = {"layer_id": layer_id, "pins_changed": pins_changed}
        out = ctx["out"]
        out["layer_sha256"] = sha256_file(self.resolve_path(lrel))
        return out

    def set_layer_props(
        self,
        name: str,
        layer_id: str,
        *,
        layer_name: str | None = None,
        visible: bool | None = None,
        opacity: int | None = None,
        expected_sha256: str | None = None,
        actor: str = "human",
    ) -> dict:
        """Rename / show-hide / change opacity of one layer and re-flatten ``master.png``."""
        if layer_name is None and visible is None and opacity is None:
            raise ValueError("no layer properties given")
        if layer_name is not None:
            self._check_layer_name(layer_name)
        if opacity is not None:
            self._check_opacity(opacity)
        with self._stack_op(name, "layer_props", actor, expected_sha256) as ctx:
            stack = [dict(l) for l in ctx["stack"]]
            i = self._find_layer(stack, layer_id)
            changes = {}
            if layer_name is not None:
                changes["name"] = layer_name
            if visible is not None:
                changes["visible"] = bool(visible)
            if opacity is not None:
                changes["opacity"] = opacity
            stack[i].update(changes)
            self._commit_stack(ctx["txn"], name, stack, self._load_layer_images(name, stack), write_ids=set())
            ctx["final_stack"] = stack
            ctx["meta"] = {"layer_id": layer_id, "changes": changes}
            ctx["result"] = {"layer_id": layer_id}
        return ctx["out"]

    def reorder_layers(self, name: str, order: list[str], *, expected_sha256: str | None = None,
                       actor: str = "human") -> dict:
        """Reorder the stack; ``order`` (bottom -> top) must be a permutation of the layer ids."""
        if not isinstance(order, (list, tuple)) or not all(isinstance(x, str) for x in order):
            raise ValueError("order must be a list of layer ids")
        with self._stack_op(name, "layer_reorder", actor, expected_sha256) as ctx:
            by_id = {l["id"]: l for l in ctx["stack"]}
            if len(order) != len(by_id) or set(order) != set(by_id):
                raise ValueError(f"order must be a permutation of {list(by_id)}, got {list(order)}")
            stack = [dict(by_id[i]) for i in order]
            self._commit_stack(ctx["txn"], name, stack, self._load_layer_images(name, stack), write_ids=set())
            ctx["final_stack"] = stack
            ctx["meta"] = {"order": list(order)}
        return ctx["out"]

    def delete_layer(self, name: str, layer_id: str, *, expected_sha256: str | None = None,
                     actor: str = "human") -> dict:
        """Remove one layer (never the last one) and re-flatten ``master.png``."""
        with self._stack_op(name, "layer_delete", actor, expected_sha256) as ctx:
            stack = [dict(l) for l in ctx["stack"]]
            i = self._find_layer(stack, layer_id)
            if len(stack) == 1:
                raise ValueError("cannot delete the last remaining layer; flatten the asset instead")
            del stack[i]
            self._commit_stack(ctx["txn"], name, stack, self._load_layer_images(name, stack), write_ids=set())
            ctx["final_stack"] = stack
            ctx["meta"] = {"layer_id": layer_id, "index": i}
        return ctx["out"]

    def duplicate_layer(self, name: str, layer_id: str, *, expected_sha256: str | None = None,
                        actor: str = "human") -> dict:
        """Copy a layer (pixels + visibility + opacity) to just above itself."""
        with self._stack_op(name, "layer_duplicate", actor, expected_sha256) as ctx:
            stack = [dict(l) for l in ctx["stack"]]
            i = self._find_layer(stack, layer_id)
            if len(stack) >= MAX_LAYERS:
                raise ValueError(f"asset {name!r} already has the maximum of {MAX_LAYERS} layers")
            images = self._load_layer_images(name, stack)
            new_id = self._unique_id(stack, f"{layer_id}-copy")
            src = stack[i]
            copy_name = f"{src['name']} copy"[:128]
            stack.insert(i + 1, {"id": new_id, "name": copy_name, "file": f"{new_id}.png",
                                 "visible": src["visible"], "opacity": src["opacity"]})
            images[new_id] = images[layer_id].copy()
            self._commit_stack(ctx["txn"], name, stack, images, write_ids={new_id})
            ctx["final_stack"] = stack
            ctx["meta"] = {"layer_id": layer_id, "new_layer_id": new_id}
            ctx["result"] = {"layer_id": new_id}
        return ctx["out"]

    @staticmethod
    def _effective(im: Image.Image, opacity: int) -> Image.Image:
        if opacity >= 255:
            return im
        a = np.array(im, dtype=np.uint16)
        a[..., 3] = (a[..., 3] * opacity + 127) // 255
        return Image.fromarray(a.astype(np.uint8), "RGBA")

    def merge_layer_down(self, name: str, layer_id: str, *, expected_sha256: str | None = None,
                         actor: str = "human") -> dict:
        """Composite ``layer_id`` onto the layer directly below it and remove it.

        Each layer contributes with its own opacity; a hidden layer contributes
        nothing (so the rendered result is preserved) unless both are hidden, in
        which case both are merged and the result stays hidden. The merged layer
        keeps the lower layer's id/name with ``opacity=255``.
        """
        with self._stack_op(name, "layer_merge", actor, expected_sha256) as ctx:
            stack = [dict(l) for l in ctx["stack"]]
            i = self._find_layer(stack, layer_id)
            if i == 0:
                raise ValueError(f"layer {layer_id!r} is the bottom layer; nothing to merge into")
            images = self._load_layer_images(name, stack)
            top, bot = stack[i], stack[i - 1]
            both_hidden = not top["visible"] and not bot["visible"]
            canvas = Image.new("RGBA", images[bot["id"]].size, (0, 0, 0, 0))
            for layer in (bot, top):
                if (layer["visible"] or both_hidden) and layer["opacity"] > 0:
                    canvas = Image.alpha_composite(canvas, self._effective(images[layer["id"]], layer["opacity"]))
            bot.update({"visible": not both_hidden, "opacity": 255})
            images[bot["id"]] = canvas
            del stack[i]
            self._commit_stack(ctx["txn"], name, stack, images, write_ids={bot["id"]})
            ctx["final_stack"] = stack
            ctx["meta"] = {"layer_id": layer_id, "into": bot["id"]}
            ctx["result"] = {"layer_id": bot["id"], "merged": layer_id}
        return ctx["out"]

    def flatten_asset_layers(self, name: str, *, expected_sha256: str | None = None,
                             actor: str = "human") -> dict:
        """Drop the layer stack, keeping ``master.png`` (= its flattened composite)."""
        with self._stack_op(name, "layers_flatten", actor, expected_sha256) as ctx:
            stack = ctx["stack"]
            flat = flatten_layers(stack, self._load_layer_images(name, stack))
            self._drop_stack(ctx["txn"], name)
            ctx["txn"].write_image(f"{ctx['base']}/master.png", flat)
            ctx["final_stack"] = None
            ctx["meta"] = {"layers_dropped": [l["id"] for l in stack]}
            ctx["result"] = {"layers_dropped": len(stack)}
        return ctx["out"]

    def transform_layers(
        self,
        name: str,
        fn: Callable[[Image.Image], Image.Image],
        op: str,
        *,
        expected_sha256: str | None = None,
        actor: str = "human",
        provenance_patch: dict | None = None,
    ) -> dict:
        """Apply ``fn`` to every layer (or to the flat master) and re-flatten, as one entry.

        ``fn`` may change the canvas size, but must do so consistently for every layer.
        """
        validate_op(op)
        with self._locked():
            if self._read_stack(name)[0] is None:
                self._require_asset(name)
                out = self.save_master(name, fn(_load_rgba(self.asset_dir(name) / "master.png")),
                                       expected_sha256=expected_sha256, actor=actor, op=op,
                                       provenance_patch=provenance_patch)
                out.setdefault("layers", None)
                return out
            with self._stack_op(name, op, actor, expected_sha256) as ctx:
                stack = ctx["stack"]
                images = {lid: _rgba(fn(im.copy())) for lid, im in self._load_layer_images(name, stack).items()}
                sizes = {im.size for im in images.values()}
                if len(sizes) != 1:
                    raise ValueError(f"transform produced inconsistent layer sizes {sorted(sizes)}")
                self._commit_stack(ctx["txn"], name, stack, images)
                for k, v in (provenance_patch or {}).items():
                    ctx["txn"].set(k, v)
                ctx["meta"] = {"layers": [l["id"] for l in stack]}
            return ctx["out"]

    @staticmethod
    def _roll_image(im: Image.Image, sx: int, sy: int) -> Image.Image:
        """Wrap-around shift preserving the image mode (and palette/transparency for ``P``)."""
        if im.mode not in ("L", "LA", "P", "PA", "RGB", "RGBA"):
            im = im.convert("RGBA")
        out = im.copy()
        arr = np.roll(np.array(im), (sy, sx), axis=(0, 1))
        out.frombytes(np.ascontiguousarray(arr).tobytes())
        return out

    def wrap_shift(self, name: str, dx: int, dy: int, *, expected_sha256: str | None = None,
                   actor: str = "human") -> dict:
        """Toroidally shift master, every layer, ``pins.png`` and ``parts.png`` in one entry."""
        for v in (dx, dy):
            if isinstance(v, bool) or not isinstance(v, int):
                raise ValueError(f"wrap_shift offsets must be integers, got {v!r}")
        validate_op("wrap_shift")
        _validate_actor(actor)
        with self._locked():
            d = self._require_asset(name)
            mpath = d / "master.png"
            self._check_expected(mpath, expected_sha256)
            cur_sha = sha256_file(mpath)
            with Image.open(mpath) as m:
                w, h = m.size
            sx, sy = dx % w, dy % h
            if sx == 0 and sy == 0:
                return {"asset": name, "noop": True, "sha256": cur_sha, "shifted": []}
            stack, fmt = self._read_stack(name)
            base = f"assets/{name}"
            txn = _Txn(self, name, actor, "wrap_shift")
            shifted: list[str] = []
            try:
                if stack is not None:
                    images = {lid: self._roll_image(im, sx, sy)
                              for lid, im in self._load_layer_images(name, stack).items()}
                    self._commit_stack(txn, name, stack, images, fmt=fmt)
                    shifted.append("master.png")
                    shifted.extend(f"layers/{l['file']}" for l in stack)
                else:
                    txn.write_image(f"{base}/master.png", self._roll_image(_load_rgba(mpath), sx, sy))
                    shifted.append("master.png")
                for extra in ("pins.png", "parts.png"):
                    rel = f"{base}/{extra}"
                    path = self.resolve_path(rel)
                    if (self.root / rel).is_symlink() or path.parent != d or not path.is_file():
                        continue
                    with Image.open(path) as src:
                        src.load()
                        if src.size != (w, h):
                            continue
                        rolled = self._roll_image(src, sx, sy)
                    txn.write_image(rel, rolled)
                    shifted.append(extra)
                entry = txn.commit(meta={"dx": sx, "dy": sy, "shifted": shifted}, primary=f"{base}/master.png")
            finally:
                txn.rollback()
            return {
                "asset": name,
                "noop": False,
                "sha256": entry["after_sha256"],
                "previous_sha256": entry["before_sha256"],
                "pins_sha256": sha256_file(d / "pins.png"),
                "dx": sx,
                "dy": sy,
                "shifted": shifted,
                "entry_id": entry["id"],
                "layers": self._layer_list(name, stack),
            }

    # -- frames & overrides ------------------------------------------------
    def save_override(
        self,
        name: str,
        frame_name: str,
        edited_frame: Image.Image,
        rig_frame: Image.Image,
        actor: str = "human",
    ) -> dict:
        """Store the sparse diff between ``rig_frame`` and ``edited_frame``.

        The rig frame is snapshotted as the override's base so later
        regenerations can detect pixels that changed underneath the edit.
        ``frames/<frame>.png`` is updated to the composed result. An empty diff
        removes the override.
        """
        _validate_name(frame_name, "frame name")
        diff = compute_override_diff(rig_frame, edited_frame)
        stats = override_stats(diff)
        composed = compose_frame_with_override(rig_frame, diff)
        with self._locked():
            self._require_asset(name)
            base = f"assets/{name}"
            orel = f"{base}/overrides/{frame_name}.png"
            txn = _Txn(self, name, actor, "save_override")
            if stats["pixels"]:
                base_sha = self._snapshot_image(rig_frame)
                osha = txn.write_image(orel, diff)
                txn.set(["overrides", frame_name], {
                    "base_sha256": base_sha,
                    "sha256": osha,
                    **stats,
                })
            else:
                txn.delete(orel)
                txn.unset(["overrides", frame_name])
            txn.write_image(f"{base}/frames/{frame_name}.png", composed)
            entry = txn.commit(meta={"frame": frame_name, **stats}, primary=orel)
        return {"asset": name, "frame": frame_name, "entry_id": entry["id"],
                "override_sha256": entry["after_sha256"], **stats}

    def apply_overrides(
        self, name: str, rig_frames: dict[str, Image.Image]
    ) -> tuple[dict[str, Image.Image], dict]:
        """Compose saved overrides over fresh rig frames.

        Report: ``{"frames": {frame: {override_pixels, paint_pixels, erase_pixels,
        conflict_pixels, base_known, size_mismatch}}, "orphaned_overrides": [...],
        "total_override_pixels", "total_conflict_pixels"}``. A conflict pixel is an
        overridden pixel whose underlying rig output changed since the override
        was saved (the override still wins).
        """
        d = self._require_asset(name)
        odir = d / "overrides"
        meta = self._read_sidecar(name).get("overrides", {})
        out: dict[str, Image.Image] = {}
        frames_report: dict[str, dict] = {}
        tot_px = tot_conf = 0
        for fname, rig in rig_frames.items():
            rig = _rgba(rig)
            opath = odir / f"{fname}.png"
            if not _NAME_RE.match(fname) or not opath.is_file():
                out[fname] = rig.copy()
                continue
            ov = _load_rgba(opath)
            stats = override_stats(ov)
            rep = {"override_pixels": stats["pixels"], "paint_pixels": stats["paint_pixels"],
                   "erase_pixels": stats["erase_pixels"], "conflict_pixels": 0,
                   "base_known": False, "size_mismatch": False}
            if ov.size != rig.size:
                rep["size_mismatch"] = True
                out[fname] = rig.copy()
                frames_report[fname] = rep
                continue
            base_sha = (meta.get(fname) or {}).get("base_sha256")
            snap = self.snapshot_path(base_sha) if base_sha else None
            if snap is not None and snap.is_file():
                base = _arr(_load_rgba(snap))
                if base.shape == _arr(rig).shape:
                    rep["base_known"] = True
                    active = _arr(ov)[..., 3] > 0
                    moved = np.any(_canon(base) != _canon(_arr(rig)), axis=-1)
                    rep["conflict_pixels"] = int(np.count_nonzero(active & moved))
            out[fname] = compose_frame_with_override(rig, ov)
            frames_report[fname] = rep
            tot_px += rep["override_pixels"]
            tot_conf += rep["conflict_pixels"]
        orphaned = []
        if odir.is_dir():
            orphaned = sorted(p.stem for p in odir.glob("*.png") if p.stem not in rig_frames)
        return out, {"frames": frames_report, "orphaned_overrides": orphaned,
                     "total_override_pixels": tot_px, "total_conflict_pixels": tot_conf}

    def _input_hashes(self, name: str) -> dict:
        d = self.asset_dir(name)
        return {
            "master": sha256_file(d / "master.png"),
            "rig": sha256_file(d / "rig.json"),
            "parts": sha256_file(d / "parts.png"),
        }

    def is_frames_stale(self, name: str) -> bool:
        """True if frames exist but were generated from different master/rig/parts."""
        d = self.asset_dir(name)
        rec = self._read_sidecar(name).get("frames")
        has_frames = (d / "frames").is_dir() and any((d / "frames").glob("*.png"))
        if not rec or "input_hashes" not in rec:
            return has_frames
        current = self._input_hashes(name)
        stored = rec["input_hashes"]
        return any(stored.get(k) != current[k] for k in current)

    def record_frames_generated(
        self,
        name: str,
        frames: dict[str, Image.Image],
        rig_name: str | None = None,
        actor: str = "cli",
    ) -> dict:
        """Write derived ``frames/*.png`` (overrides composed in) and record input hashes."""
        _validate_actor(actor)
        for f in frames:
            _validate_name(f, "frame name")
        with self._locked():
            d = self._require_asset(name)
            composed, report = self.apply_overrides(name, frames)
            fdir = self.resolve_path(f"assets/{name}/frames")
            # A symlinked frames/ dir pointing elsewhere (even inside the
            # project) must never receive writes or deletions.
            if fdir.parent != d or fdir.name != "frames":
                raise ValueError(f"frames directory escapes asset {name!r}: {fdir}")
            fdir.mkdir(parents=True, exist_ok=True)
            hashes = {}
            for fname, im in composed.items():
                fpath = self.resolve_path(f"assets/{name}/frames/{fname}.png")
                if fpath.parent != fdir:
                    raise ValueError(f"frame path escapes frames dir: {fname!r}")
                hashes[fname] = atomic_write_image(fpath, im)
            for p in fdir.glob("*.png"):
                if p.stem in composed or p.is_symlink():
                    continue
                if p.resolve().parent != fdir:
                    continue
                p.unlink()
            sidecar = self._read_sidecar(name)
            inputs = self._input_hashes(name)
            sidecar["frames"] = {
                "rig": rig_name,
                "generated_at": _now(),
                "generated_by": actor,
                "input_hashes": inputs,
                "files": hashes,
            }
            self._write_sidecar(name, sidecar)
        return {"asset": name, "frames": sorted(composed), "input_hashes": inputs,
                "override_report": report}

    # -- undo / redo -------------------------------------------------------
    def _undo_state(self, asset: str) -> tuple[list[str], list[str], dict[str, dict]]:
        done: list[str] = []
        redo: list[str] = []
        by_id: dict[str, dict] = {}
        for e in self._read_history():
            if e.get("asset") != asset:
                continue
            by_id[e["id"]] = e
            op = e.get("op")
            m = e.get("meta") or {}
            if op == "undo":
                if done and done[-1] == m.get("undoes"):
                    redo.append(done.pop())
            elif op == "redo":
                if redo and redo[-1] == m.get("redoes"):
                    done.append(redo.pop())
            else:
                done.append(e["id"])
                redo.clear()
        return done, redo, by_id

    def can_undo(self, asset: str) -> bool:
        return bool(self._undo_state(asset)[0])

    def can_redo(self, asset: str) -> bool:
        return bool(self._undo_state(asset)[1])

    def _restore(self, asset: str, target: dict, side: str, actor: str, op: str) -> dict:
        drift = []
        other = "after" if side == "before" else "before"
        # Validate + read every snapshot before touching any file, so a tampered
        # or corrupt journal entry can never leave a half-applied restore.
        plan: list[tuple[str, bytes | None]] = []
        for f in target.get("files", []):
            path = self.resolve_path(f["path"])
            if sha256_file(path) != f[f"{other}_sha256"]:
                drift.append(f["path"])
            sha, snap = f[f"{side}_sha256"], f[f"snapshot_{side}"]
            if sha is None:
                plan.append((f["path"], None))
                continue
            if not is_sha256(sha) or not isinstance(snap, str):
                raise ValueError(f"invalid snapshot reference for {f['path']}: {sha!r}")
            spath = self.resolve_path(snap)
            if spath.parent != self.snapshots_dir.resolve() or not spath.name.startswith(sha + "."):
                raise ValueError(f"snapshot path outside snapshot store: {snap!r}")
            if not spath.is_file():
                raise FileNotFoundError(f"snapshot missing for {f['path']}: {snap}")
            data = spath.read_bytes()
            if sha256_bytes(data) != sha:
                raise ValueError(f"snapshot corrupted: {snap}")
            plan.append((f["path"], data))
        if op not in RESERVED_OPS:
            raise ValueError(f"_restore op must be 'undo' or 'redo', got {op!r}")
        txn = _Txn(self, asset, actor, op, _allow_reserved=True)
        for rel, data in plan:
            if data is None:
                txn.delete(rel)
            else:
                txn.write_bytes(rel, data)
        patches = target.get("sidecar_patch", [])
        for pt in (reversed(patches) if side == "before" else patches):
            if pt[f"{side}_exists"]:
                txn.set(pt["path"], pt[side])
            else:
                txn.unset(pt["path"])
        key = "undoes" if op == "undo" else "redoes"
        entry = txn.commit(
            meta={key: target["id"], "target_op": target.get("op"),
                  "target_actor": target.get("actor"), "drift": drift},
            primary=target.get("target_file"),
        )
        # Undoing a layer promotion (or redoing a flatten) leaves an empty layers/ dir.
        if any(data is None and rel.startswith(f"assets/{asset}/layers/") for rel, data in plan):
            self._prune_layers_dir(asset)
        return {"asset": asset, "entry_id": entry["id"], key: target["id"],
                "op": target.get("op"), "actor": target.get("actor"),
                "sha256": sha256_file(self.asset_dir(asset) / "master.png"), "drift": drift}

    def undo(self, asset: str, actor: str = "human") -> dict:
        """Revert the most recent not-yet-undone operation on ``asset`` (any actor's)."""
        with self._locked():
            done, _, by_id = self._undo_state(asset)
            if not done:
                raise LookupError(f"nothing to undo for asset {asset!r}")
            return self._restore(asset, by_id[done[-1]], "before", actor, "undo")

    def redo(self, asset: str, actor: str = "human") -> dict:
        """Re-apply the most recently undone operation on ``asset``."""
        with self._locked():
            _, redo, by_id = self._undo_state(asset)
            if not redo:
                raise LookupError(f"nothing to redo for asset {asset!r}")
            return self._restore(asset, by_id[redo[-1]], "after", actor, "redo")
