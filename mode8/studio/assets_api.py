"""Studio asset-management API (round 2): rename / duplicate / delete / restore, canvas resize, frame and
animation-timing edits, and the gameplay-box editor.

Every mutation here is ONE journal entry (:class:`~mode8.project._Txn`), so the asset's Undo / Redo and
History cover it, exactly like a paint stroke, and the CLI / MCP undo it too:

* ``rename_asset`` and ``duplicate_asset`` are recorded on the NEW name: they write every file of the
  source asset under the new name (``rename_asset`` also deletes the old files in the same entry), so Undo
  on the new name renames back / removes the copy. ``delete_asset`` deletes every file of the asset
  (snapshots keep them), so Undo brings it back; no trash folder is needed.
* ``resize_canvas`` pads / crops master, draft, parts, pins, layers, frames and overrides with one offset,
  re-snapshots the override bases and shifts edited boxes.
* ``frame_add`` / ``frame_duplicate`` / ``frame_delete`` / ``frame_move`` / ``frame_duration`` /
  ``anim_timing`` edit ``frames/*.png`` and the sidecar ``frames.animations`` map. Per-frame hold times
  live in ``frames.animations[anim].durations`` (T2's ticks of the animation's fps, positive ints parallel to
  ``frames``; stored only when one is not 1). Frames made here are listed in ``frames.custom`` and survive
  a re-rig.
* ``boxes_edit`` writes ``assets/<name>/boxes.json``: hand-edited hurt / hit boxes per frame and the one
  body shape, applied over :func:`mode8.boxes.compute_frame_boxes` (absent = automatic, ``null`` = none).

Routes are mounted by :func:`mode8.studio.app.create_app` (see :func:`routes`); the JSON shapes are the ones
published in the round-2 notes and ``docs`` of each function.
"""
from __future__ import annotations

import contextlib
import copy
import inspect
import json
import math
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

import numpy as np
from PIL import Image

from ..errors import AssetExistsError, InputError, NotFoundError, short
from ..limits import MAX_CANVAS_SIDE, MAX_FPS, MAX_FRAMES, check_size
from ..project import (
    Mode8Project,
    _Txn,
    _validate_actor,
    _validate_name,
    png_bytes,
    sha256_file,
)

if TYPE_CHECKING:  # pragma: no cover
    from .app import Studio

# Plain words for the journal ops this module writes (merged into ``app.OP_LABELS``).
OP_LABELS = {
    "rename_asset": "Rename asset", "duplicate_asset": "Duplicate asset", "delete_asset": "Delete asset",
    "resize_canvas": "Resize canvas", "frame_add": "Add frame", "frame_duplicate": "Duplicate frame",
    "frame_delete": "Delete frame", "frame_move": "Move frame", "frame_duration": "Frame duration",
    "anim_timing": "Animation timing", "boxes_edit": "Edit boxes", "accept_animate": "Accept AI animation",
}
# Ops whose undo removes the asset from disk (guarded by ``keep_asset`` like a creation).
ASSET_CREATING_OPS = frozenset({"create_asset", "duplicate_asset"})
# Ops whose redo writes the asset under the entry's name (refused when that name is taken meanwhile).
_REDO_CREATES = frozenset({"duplicate_asset", "rename_asset"})

_BOOKKEEPING = ("sha256", "updated_at")
_SIDECAR = "master.m8.json"
BOXES_FILE = "boxes.json"
BOXES_SCHEMA = "mode8.boxes/1"
BOX_KEYS = ("hurtbox", "hitbox")
ANCHORS = {"nw": (0.0, 0.0), "n": (0.5, 0.0), "ne": (1.0, 0.0), "w": (0.0, 0.5), "c": (0.5, 0.5),
           "e": (1.0, 0.5), "sw": (0.0, 1.0), "s": (0.5, 1.0), "se": (1.0, 1.0)}
ANIM_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
FRAME_OPS = ("add", "duplicate", "delete", "move", "duration", "timing")
MAX_TICKS = 64  # longest hold of one frame, in ticks of the animation's fps
DEFAULT_ANIM_FPS = 8
# The images a canvas resize transforms (relative to the asset dir); layers/frames/overrides by directory.
_RESIZED_ROOT_FILES = ("master.png", "draft.png", "parts.png", "pins.png")
_RESIZED_DIRS = ("layers", "frames", "overrides")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _actor(body: dict) -> str:
    return _validate_actor(body.get("actor") or "human")


def _int(value: Any, what: str, lo: int | None = None, hi: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or (
            isinstance(value, float) and not value.is_integer()):
        raise InputError(f"{what} must be an integer, got {short(value)}", param=what)
    value = int(value)
    if (lo is not None and value < lo) or (hi is not None and value > hi):
        rng = f"{lo}..{hi}" if lo is not None and hi is not None else (f">= {lo}" if lo is not None else f"<= {hi}")
        raise InputError(f"{what} must be {rng}, got {value}", param=what)
    return value


def _strict_bool(value: Any, what: str) -> bool:
    if not isinstance(value, bool):
        raise InputError(f"{what} must be true or false, got {short(value)}", param=what)
    return value


def _anim_name(value: Any, what: str = "animation") -> str:
    if not isinstance(value, str) or not ANIM_NAME_RE.fullmatch(value):
        raise InputError(f"invalid {what} name {short(value)}: use 1-64 letters, digits, '_' or '-' "
                         "(starting with a letter or digit)", param=what)
    return value


def _same_name_ci(a: str, b: str) -> bool:
    return a.lower() == b.lower()


def _exists(p: Mode8Project, name: str) -> bool:
    try:
        return p.resolve_path(f"assets/{name}/master.png").is_file()
    except (InputError, ValueError):
        return False


def asset_files(p: Mode8Project, name: str) -> list[str]:
    """Project-relative paths of every regular file of ``assets/<name>/`` (recursive), sorted.

    Symlinks are refused (an asset never holds one; following it could copy or delete files elsewhere)
    and atomic-write temp files are skipped. A missing directory has no files.
    """
    d = p.asset_dir(name)
    if d.is_symlink():
        raise InputError(f"refusing to touch a symlinked asset directory: assets/{name}")
    if not d.is_dir():
        return []
    out: list[str] = []
    for root, dirs, files in os.walk(d, followlinks=False):
        rootp = Path(root)
        for sub in list(dirs):
            if (rootp / sub).is_symlink():
                raise InputError(f"refusing to touch a symlink inside the asset: {p.rel(rootp / sub)}")
        for fname in files:
            fp = rootp / fname
            if fname.startswith(".") and fname.endswith(".tmp"):
                continue
            if fp.is_symlink():
                raise InputError(f"refusing to touch a symlink inside the asset: assets/{name}/"
                                 f"{fp.relative_to(d).as_posix()}")
            if fp.is_file():
                out.append(f"assets/{name}/{fp.relative_to(d).as_posix()}")
    return sorted(out)


def prune_empty_dirs(p: Mode8Project, name: str) -> None:
    """Remove the now-empty directories of ``assets/<name>/`` (after a delete / rename / undone copy)."""
    with contextlib.suppress(InputError, ValueError):
        d = p.asset_dir(name)
        if d.is_symlink() or not d.is_dir():
            return
        for root, dirs, _files in os.walk(d, topdown=False, followlinks=False):
            for sub in dirs:
                sp = Path(root) / sub
                if not sp.is_symlink():
                    with contextlib.suppress(OSError):
                        sp.rmdir()
        with contextlib.suppress(OSError):
            d.rmdir()


def _broadcast_list(studio: "Studio", action: str, name: str, new_name: str | None = None) -> None:
    studio._schedule_broadcast({"type": "asset_list_changed", "action": action, "name": name,
                                "new_name": new_name, "source": "studio"})


def _broadcast_files(studio: "Studio", name: str, op: str, paths: list[str], actor: str) -> None:
    studio._schedule_broadcast({"type": "file_changed", "paths": sorted(set(paths)), "asset": name, "op": op,
                                "actor": actor, "source": "studio"})


# ---------------------------------------------------------------------------
# Rename / duplicate / delete / restore
# ---------------------------------------------------------------------------

def _require_free(p: Mode8Project, name: str) -> None:
    if _exists(p, name):
        raise AssetExistsError(f"asset already exists: {name}", asset=name, path=f"assets/{name}")


def _copy_asset(p: Mode8Project, src: str, dst: str, actor: str, op: str, move: bool) -> dict:
    """One journal entry (recorded on `dst`) writing every file of `src` under `dst` (and, with `move`,
    deleting the `src` files). Leftovers of an earlier `dst` whose creation was undone are dropped in the same
    entry, as :meth:`Mode8Project.create_asset` does. Caller holds the project lock."""
    src_files = asset_files(p, src)
    src_sc = p._read_sidecar(src)
    txn = _Txn(p, dst, actor, op)
    try:
        new_rels = {f"assets/{dst}/{rel[len(f'assets/{src}/'):]}" for rel in src_files}
        new_rels.discard(f"assets/{dst}/{_SIDECAR}")
        for rel in asset_files(p, dst):  # leftovers (derived frames written outside the journal, ...)
            if rel not in new_rels and not rel.endswith(f"/{_SIDECAR}"):
                txn.delete(rel)
        for key in [k for k in txn.sidecar if k not in _BOOKKEEPING]:
            txn.unset(key)
        for rel in src_files:
            sub = rel[len(f"assets/{src}/"):]
            if sub == _SIDECAR:
                continue
            txn.write_bytes(f"assets/{dst}/{sub}", p.resolve_path(rel).read_bytes())
            if move:
                txn.delete(rel)
        for key, value in src_sc.items():
            if key not in _BOOKKEEPING:
                txn.set(key, value)
        txn.set("name", dst)
        if move and f"assets/{src}/{_SIDECAR}" in src_files:
            txn.delete(f"assets/{src}/{_SIDECAR}")
        meta = {"renamed_from": src} if move else {"duplicated_from": src}
        meta["files"] = len(src_files)
        entry = txn.commit(meta=meta, primary=f"assets/{dst}/master.png")
    finally:
        txn.rollback()
    return entry


def rename_asset(studio: "Studio", name: str, body: dict) -> dict:
    """``POST /api/assets/{name}/rename {"new_name"}`` -> the new asset's detail + ``renamed_from``."""
    new = _validate_name(body.get("new_name"), "new asset name")
    actor = _actor(body)
    if new == name:
        raise InputError(f"the asset is already called {name!r}", param="new_name")
    if _same_name_ci(new, name):
        raise InputError("rename to a name that differs by more than letter case (some file systems treat "
                         f"{name!r} and {new!r} as the same folder)", param="new_name")
    p = studio.project
    with p._locked():
        p._require_asset(name)
        _require_free(p, new)
        entry = _copy_asset(p, name, new, actor, "rename_asset", move=True)
    prune_empty_dirs(p, name)
    _broadcast_list(studio, "renamed", name, new)
    out = studio.asset_details(new)
    out.update({"renamed_from": name, "entry_id": entry["id"]})
    return out


def _copy_name(p: Mode8Project, name: str) -> str:
    stem = name[:120]
    for i in range(1, 1000):
        cand = f"{stem}_copy" if i == 1 else f"{stem}_copy{i}"
        if not _exists(p, cand) and not p.asset_dir(cand).exists():
            return cand
    raise InputError(f"could not find a free name for a copy of {name!r}; pass new_name", param="new_name")


def duplicate_asset(studio: "Studio", name: str, body: dict) -> tuple[int, dict]:
    """``POST /api/assets/{name}/duplicate {"new_name"?}`` -> 201, the copy's detail + ``duplicated_from``."""
    actor = _actor(body)
    p = studio.project
    with p._locked():
        p._require_asset(name)
        raw = body.get("new_name")
        new = _copy_name(p, name) if raw in (None, "") else _validate_name(raw, "new asset name")
        if new == name:
            raise InputError("new_name must differ from the asset's name", param="new_name")
        _require_free(p, new)
        entry = _copy_asset(p, name, new, actor, "duplicate_asset", move=False)
    _broadcast_list(studio, "duplicated", name, new)
    out = studio.asset_details(new)
    out.update({"duplicated_from": name, "entry_id": entry["id"]})
    return 201, out


def delete_asset(studio: "Studio", name: str, body: dict) -> dict:
    """``DELETE /api/assets/{name}`` -> ``{"deleted", "restore": token, "entry_id", ...undo flags}``.

    Every file goes in one journal entry (the snapshots keep the bytes), so the delete is undone by
    :func:`restore_asset` or by an Undo on the deleted name.
    """
    actor = _actor(body)
    p = studio.project
    with p._locked():
        p._require_asset(name)
        p._check_expected(p.resolve_path(f"assets/{name}/master.png"), body.get("expected_sha256"))
        files = asset_files(p, name)
        txn = _Txn(p, name, actor, "delete_asset")
        try:
            for rel in files:
                if not rel.endswith(f"assets/{name}/{_SIDECAR}"):
                    txn.delete(rel)
            for key in [k for k in txn.sidecar if k not in _BOOKKEEPING]:
                txn.unset(key)
            entry = txn.commit(meta={"deleted": name, "files": len(files)}, primary=f"assets/{name}/master.png")
        finally:
            txn.rollback()
    prune_empty_dirs(p, name)
    _broadcast_list(studio, "deleted", name)
    return {"ok": True, "deleted": name, "restore": f"{name}:{entry['id']}", "entry_id": entry["id"],
            "files": len(files), **studio._undo_flags(name)}


def restore_asset(studio: "Studio", body: dict) -> dict:
    """``POST /api/assets/restore {"token"}``: undo the delete the token names -> the asset's detail.

    404 for a token that names no delete; 409 when the delete is no longer the asset's last step (the
    name was reused, or the delete was already undone).
    """
    token = body.get("token")
    actor = _actor(body)
    if not isinstance(token, str) or ":" not in token:
        raise InputError("token must be the 'restore' value a delete answered with", param="token")
    name, _, entry_id = token.partition(":")
    name = _validate_name(name, "asset name")
    p = studio.project
    with p._locked():
        done, _redo, by_id = p._undo_state(name)
        entry = by_id.get(entry_id)
        if entry is None or entry.get("op") != "delete_asset":
            raise NotFoundError(f"no deleted asset matches this restore token ({short(token, 80)})", token=token)
        if not done or done[-1] != entry_id:
            from .app import HTTPError

            raise HTTPError(409, f"asset {name!r} cannot be restored from this token anymore: it was changed or "
                                 "restored since", type="ConflictError", asset=name, stale_token=True)
        studio.undo_redo(name, "undo", {"actor": actor})
    _broadcast_list(studio, "restored", name)
    out = studio.asset_details(name)
    out["restored"] = True
    return out


def undo_guard(studio: "Studio", name: str, which: str, flags: dict, by_id: dict, entry_id: str | None) -> str | None:
    """Refuse an undo / redo that would overwrite another asset (409); return the name the asset lives under
    afterwards when the step moves it (``rename_asset``), else ``None``. Caller holds the project lock."""
    from .app import HTTPError

    p = studio.project
    entry = by_id.get(entry_id) if entry_id else None
    if not entry:
        return None
    op = entry.get("op")
    meta = entry.get("meta") or {}
    if which == "undo" and op == "rename_asset":
        old = meta.get("renamed_from")
        if isinstance(old, str) and _exists(p, old):
            raise HTTPError(409, f"cannot undo the rename: an asset called {old!r} exists again; rename or delete it "
                                 "first", type="AssetExistsError", asset=old, path=f"assets/{old}")
        return old if isinstance(old, str) else None
    if which == "redo" and op in _REDO_CREATES and _exists(p, name):
        raise HTTPError(409, f"cannot redo: an asset called {name!r} exists again", type="AssetExistsError",
                        asset=name, path=f"assets/{name}")
    if which == "redo" and op == "rename_asset":
        return name
    return None


# ---------------------------------------------------------------------------
# Canvas resize
# ---------------------------------------------------------------------------

def _shift_image(im: Image.Image, size: tuple[int, int], offset: tuple[int, int]) -> Image.Image:
    if im.mode == "RGBA":
        out = Image.new("RGBA", size, (0, 0, 0, 0))
    else:
        out = Image.new(im.mode, size, 0)
        if im.mode == "P" and im.getpalette():
            out.putpalette(im.getpalette())
    out.paste(im, offset)
    return out


def _shift_box(box: Any, offset: tuple[int, int], size: tuple[int, int]) -> Any:
    if not isinstance(box, dict):
        return box
    try:
        x0, y0 = int(box["x"]) + offset[0], int(box["y"]) + offset[1]
        x1, y1 = x0 + int(box["w"]), y0 + int(box["h"])
    except (KeyError, TypeError, ValueError):
        return box
    x0, y0, x1, y1 = max(0, x0), max(0, y0), min(size[0], x1), min(size[1], y1)
    if x1 <= x0 or y1 <= y0:
        return None
    return {"x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0}


def resize_canvas(studio: "Studio", name: str, body: dict) -> dict:
    """``POST /api/assets/{name}/resize {"width", "height", "anchor"? | "offset"?}`` -> detail + ``resize``."""
    actor = _actor(body)
    if body.get("width") is None or body.get("height") is None:
        raise InputError("resize needs integer 'width' and 'height'", param="width")
    W, H = check_size((_int(body["width"], "width"), _int(body["height"], "height")), "size", MAX_CANVAS_SIDE)
    p = studio.project
    with p._locked():
        d = p._require_asset(name)
        mpath = d / "master.png"
        p._check_expected(mpath, body.get("expected_sha256"))
        with Image.open(mpath) as m:
            w, h = m.size
            master_alpha = np.asarray(m.convert("RGBA"))[..., 3] >= 128
        if body.get("offset") is not None:
            if body.get("anchor") not in (None, ""):
                raise InputError("send either anchor or offset, not both", param="offset")
            off = body["offset"]
            if not isinstance(off, (list, tuple)) or len(off) != 2:
                raise InputError("offset must be [dx, dy]", param="offset")
            dx = _int(off[0], "offset", -MAX_CANVAS_SIDE, MAX_CANVAS_SIDE)
            dy = _int(off[1], "offset", -MAX_CANVAS_SIDE, MAX_CANVAS_SIDE)
        else:
            anchor = body.get("anchor") or "c"
            if anchor not in ANCHORS:
                raise InputError(f"anchor must be one of {', '.join(ANCHORS)}, got {short(anchor)}", param="anchor")
            fx, fy = ANCHORS[anchor]
            dx, dy = math.floor((W - w) * fx), math.floor((H - h) * fy)
        if (W, H) == (w, h) and (dx, dy) == (0, 0):
            raise InputError(f"the canvas is already {w}x{h}", param="width")
        # opaque master pixels that fall outside the new canvas
        ys, xs = np.nonzero(master_alpha)
        nx, ny = xs + dx, ys + dy
        cropped = int(np.count_nonzero((nx < 0) | (ny < 0) | (nx >= W) | (ny >= H)))
        dw, dh = W - w, H - h

        sc = p._read_sidecar(name)
        frames_rec = sc.get("frames") if isinstance(sc.get("frames"), dict) else {}
        was_fresh = bool(frames_rec) and not p.is_frames_stale(name)
        rels: list[str] = []
        for f in _RESIZED_ROOT_FILES:
            if (d / f).is_file():
                rels.append(f"assets/{name}/{f}")
        for sub in _RESIZED_DIRS:
            rels += [r for r in asset_files(p, name) if r.startswith(f"assets/{name}/{sub}/") and r.endswith(".png")
                     and r.count("/") == 3]
        txn = _Txn(p, name, actor, "resize_canvas")
        try:
            new_sha: dict[str, str] = {}
            for rel in rels:
                with Image.open(p.resolve_path(rel)) as im:
                    im.load()
                    src = im.copy()
                size = (max(1, src.width + dw), max(1, src.height + dh))
                new_sha[rel] = txn.write_image(rel, _shift_image(src, size, (dx, dy)))
            txn.set("size", [W, H])

            def snap(sha: Any) -> str | None:
                path = p.snapshot_path(sha) if isinstance(sha, str) else None
                if path is None or not path.is_file():
                    return None
                with Image.open(path) as im:
                    src = im.convert("RGBA")
                return p._snapshot_image(_shift_image(src, (max(1, src.width + dw), max(1, src.height + dh)),
                                                      (dx, dy)))

            rig_sha = frames_rec.get("rig_sha256") if isinstance(frames_rec.get("rig_sha256"), dict) else None
            if rig_sha:
                txn.set(["frames", "rig_sha256"], {f: (snap(s) or s) for f, s in rig_sha.items()})
            files_rec = frames_rec.get("files") if isinstance(frames_rec.get("files"), dict) else None
            if files_rec:
                txn.set(["frames", "files"], {f: new_sha.get(f"assets/{name}/frames/{f}.png", s)
                                              for f, s in files_rec.items()})
            overrides = sc.get("overrides") if isinstance(sc.get("overrides"), dict) else None
            if overrides:
                new_ov = {}
                for f, rec in overrides.items():
                    rec = dict(rec) if isinstance(rec, dict) else rec
                    if isinstance(rec, dict):
                        rec["base_sha256"] = snap(rec.get("base_sha256")) or rec.get("base_sha256")
                        rec["sha256"] = new_sha.get(f"assets/{name}/overrides/{f}.png", rec.get("sha256"))
                    new_ov[f] = rec
                txn.set("overrides", new_ov)
            boxes_doc = read_boxes(p, name)
            if boxes_doc:
                shifted = copy.deepcopy(boxes_doc)
                if "body" in shifted:
                    shifted["body"] = _shift_box(shifted["body"], (dx, dy), (W, H))
                for f, fo in (shifted.get("frames") or {}).items():
                    for k in BOX_KEYS:
                        if isinstance(fo, dict) and k in fo:
                            fo[k] = _shift_box(fo[k], (dx, dy), (W, H))
                txn.write_json(f"assets/{name}/{BOXES_FILE}", {"schema": BOXES_SCHEMA, **_boxes_body(shifted)})
                rels.append(f"assets/{name}/{BOXES_FILE}")
            if was_fresh:
                # frames and master moved together: keep them in sync instead of flagging the frames stale
                txn.set(["frames", "input_hashes"], p._input_hashes(name))
            entry = txn.commit(meta={"from": [w, h], "to": [W, H], "offset": [dx, dy], "cropped_pixels": cropped},
                               primary=f"assets/{name}/master.png")
        finally:
            txn.rollback()
    _broadcast_files(studio, name, "resize_canvas", rels, actor)
    out = studio.asset_details(name)
    out.update({"entry_id": entry["id"], "resize": {"from": [w, h], "to": [W, H], "offset": [dx, dy],
                                                    "files": len(rels), "cropped_pixels": cropped}})
    return out


# ---------------------------------------------------------------------------
# Frames + animations
# ---------------------------------------------------------------------------

def _fps_value(value: Any, what: str = "fps") -> float | int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) \
            or not 0 < value <= MAX_FPS:
        raise InputError(f"{what} must be a number in (0, {MAX_FPS}], got {short(value)}", param="fps")
    return int(value) if float(value).is_integer() else float(value)


def normalize_animations(raw: Any) -> dict[str, dict]:
    """``{anim: {"frames", "fps", "loop", "durations"}}`` from a sidecar ``frames.animations`` value (dict or
    list entries), ``durations`` always as long as ``frames`` (ticks, default 1). Bad entries are skipped."""
    out: dict[str, dict] = {}
    if not isinstance(raw, dict):
        return out
    for aname, anim in raw.items():
        if not isinstance(aname, str) or not aname:
            continue
        seq = anim.get("frames") if isinstance(anim, dict) else anim
        if not isinstance(seq, (list, tuple)):
            continue
        seq = [str(f) for f in seq if isinstance(f, str)]
        fps = anim.get("fps", DEFAULT_ANIM_FPS) if isinstance(anim, dict) else DEFAULT_ANIM_FPS
        if isinstance(fps, bool) or not isinstance(fps, (int, float)) or not fps > 0:
            fps = DEFAULT_ANIM_FPS
        loop = anim.get("loop", True) if isinstance(anim, dict) else True
        durs = anim.get("durations") if isinstance(anim, dict) else None
        durs = list(durs) if isinstance(durs, (list, tuple)) else []
        durs = [int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 1 else 1
                for v in durs[:len(seq)]]
        durs += [1] * (len(seq) - len(durs))
        entry: dict[str, Any] = {"frames": seq, "fps": fps, "loop": bool(loop), "durations": durs}
        stride = anim.get("stride_px") if isinstance(anim, dict) else None
        if isinstance(stride, (int, float)) and not isinstance(stride, bool) and math.isfinite(stride) and stride > 0:
            entry["stride_px"] = round(float(stride), 3)
        out[aname] = entry
    return out


def compact_animations(anims: dict[str, dict]) -> dict[str, dict]:
    """The stored form: ``durations`` only when a frame holds longer than one tick (T2's rule)."""
    out = {}
    for aname, a in anims.items():
        entry: dict[str, Any] = {"frames": list(a["frames"]), "fps": a["fps"], "loop": bool(a["loop"])}
        if any(v != 1 for v in a.get("durations") or []):
            entry["durations"] = [int(v) for v in a["durations"]]
        stride = a.get("stride_px")
        if isinstance(stride, (int, float)) and not isinstance(stride, bool) and math.isfinite(stride) and stride > 0:
            entry["stride_px"] = round(float(stride), 3)
        out[aname] = entry
    return out


def frame_names_on_disk(p: Mode8Project, name: str) -> list[str]:
    fdir = p.asset_dir(name) / "frames"
    if not fdir.is_dir() or fdir.is_symlink():
        return []
    return sorted(fp.stem for fp in fdir.glob("*.png") if not fp.is_symlink() and _valid_frame_name(fp.stem))


def _valid_frame_name(stem: str) -> bool:
    try:
        _validate_name(stem, "frame name")
        return True
    except InputError:
        return False


def working_animations(sc: dict, on_disk: list[str]) -> dict[str, dict]:
    """The recorded animations, else the ones export would infer from the frame names (normalized)."""
    rec = sc.get("frames") if isinstance(sc.get("frames"), dict) else {}
    anims = normalize_animations(rec.get("animations"))
    if not anims and on_disk:
        from ..anim import infer_animations

        anims = normalize_animations(infer_animations(on_disk, DEFAULT_ANIM_FPS))
    return anims


def custom_frames(sc: dict) -> list[str]:
    rec = sc.get("frames") if isinstance(sc.get("frames"), dict) else {}
    vals = rec.get("custom")
    return [v for v in vals if isinstance(v, str)] if isinstance(vals, list) else []


def frame_view(sc: dict, on_disk: list[str]) -> tuple[dict[str, dict], dict[str, dict], list[str]]:
    """``(animations, per-frame extras, custom)`` for the asset detail: extras are ``{frame: {"ticks",
    "duration_ms", "animations", "custom"}}`` (of the frame's first occurrence; ``duration_ms`` is derived:
    ticks * 1000 / fps; both ``None`` for a frame in no animation)."""
    rec = sc.get("frames") if isinstance(sc.get("frames"), dict) else {}
    anims = normalize_animations(rec.get("animations"))
    custom = custom_frames(sc)
    extras: dict[str, dict] = {}
    for f in on_disk:
        names = [a for a, v in anims.items() if f in v["frames"]]
        ticks = ms = None
        if names:
            a = anims[names[0]]
            ticks = a["durations"][a["frames"].index(f)]
            ms = int(round(ticks * 1000 / a["fps"]))
        extras[f] = {"ticks": ticks, "duration_ms": ms, "animations": names, "custom": f in custom}
    return anims, extras, [c for c in custom if c in on_disk]


def _new_frame_name(anim: str, taken: set[str]) -> str:
    stem = anim[:100]
    i = 0
    while f"{stem}_{i}" in taken:
        i += 1
    return f"{stem}_{i}"


def _occurrence(a: dict, frame: Any, index: Any, aname: str) -> int:
    """Index in animation `a` named by ``index`` (validated to hold ``frame`` when both are given) or the first
    occurrence of ``frame``."""
    seq = a["frames"]
    if index is not None:
        i = _int(index, "index", 0, max(0, len(seq) - 1))
        if not seq:
            raise InputError(f"animation {aname!r} has no frames", param="index")
        if frame is not None and seq[i] != frame:
            raise InputError(f"frame {i} of {aname!r} is {seq[i]!r}, not {frame!r}", param="index")
        return i
    if frame is None:
        raise InputError("name the frame ('frame') or its position ('index')", param="frame")
    if frame not in seq:
        raise NotFoundError(f"animation {aname!r} has no frame {frame!r}", animation=aname, frame=frame)
    return seq.index(frame)


_OP_FIELDS = {
    "add": {"animation", "to", "source"},
    "duplicate": {"frame", "animation", "to"},
    "delete": {"frame", "animation", "index"},
    "move": {"animation", "frame", "index", "to"},
    "duration": {"animation", "frame", "index", "ticks"},
    "timing": {"animation", "fps", "loop"},
}
FRAMES_FIELDS = ("op", "actor", *sorted(set().union(*_OP_FIELDS.values())))


def frames_op(studio: "Studio", name: str, body: dict) -> dict:
    """``POST /api/assets/{name}/frames {"op", ...}`` -> asset detail + ``op``, ``frame``, ``animation``."""
    op = body.get("op")
    if op not in FRAME_OPS:
        raise InputError(f"op must be one of {', '.join(FRAME_OPS)}, got {short(op)}", param="op")
    extra = sorted(k for k in body if k not in _OP_FIELDS[op] | {"op", "actor"})
    if extra:
        raise InputError(f"frames op {op!r} does not take {', '.join(extra)}; it takes "
                         f"{', '.join(sorted(_OP_FIELDS[op]))}", fields=extra)
    actor = _actor(body)
    p = studio.project
    with p._locked():
        d = p._require_asset(name)
        sc = p._read_sidecar(name)
        on_disk = frame_names_on_disk(p, name)
        anims = working_animations(sc, on_disk)
        before_anims = copy.deepcopy(anims)
        custom = custom_frames(sc)
        before_custom = list(custom)
        boxes_doc = read_boxes(p, name)
        before_boxes = copy.deepcopy(boxes_doc)
        frame = body.get("frame")
        if frame is not None:
            frame = _validate_name(frame, "frame name")
        aname = _anim_name(body["animation"]) if body.get("animation") is not None else None
        txn = _Txn(p, name, actor, "anim_timing" if op == "timing" else f"frame_{op}")
        primary = None
        paths: list[str] = []
        try:
            if op in ("add", "duplicate"):
                if len(on_disk) >= MAX_FRAMES:
                    raise InputError(f"an asset holds at most {MAX_FRAMES} frames", param="op")
                taken = set(on_disk) | {f for a in anims.values() for f in a["frames"]}
                taken |= set((sc.get("overrides") or {}) if isinstance(sc.get("overrides"), dict) else ())
                taken |= {fp.stem for fp in (d / "overrides").glob("*.png")} if (d / "overrides").is_dir() else set()
                if op == "add":
                    if aname is None:
                        raise InputError("add needs the 'animation' to add the frame to", param="animation")
                    source = body.get("source") or "blank"
                    if source not in ("blank", "master"):
                        raise InputError("source must be 'blank' or 'master'", param="source")
                    with Image.open(d / "master.png") as m:
                        master = m.convert("RGBA")
                    size = master.size
                    if on_disk:
                        with Image.open(d / "frames" / f"{on_disk[0]}.png") as f0:
                            size = f0.size
                    if source == "master":
                        if master.size != size:
                            raise InputError(f"the master is {master.width}x{master.height} but the frames are "
                                             f"{size[0]}x{size[1]}; resize the canvas first", param="source")
                        im = master
                    else:
                        im = Image.new("RGBA", size, (0, 0, 0, 0))
                    a = anims.setdefault(aname, {"frames": [], "fps": DEFAULT_ANIM_FPS, "loop": True,
                                                 "durations": []})
                    at = len(a["frames"]) if body.get("to") is None else _int(body["to"], "to", 0, len(a["frames"]))
                    new = _new_frame_name(aname, taken)
                    dur = 1
                    data = png_bytes(im)
                else:
                    if frame is None:
                        raise InputError("duplicate needs the 'frame' to copy", param="frame")
                    if frame not in on_disk:
                        raise NotFoundError(f"frame not found: {frame}", frame=frame)
                    if aname is None:
                        aname = next((n for n, v in anims.items() if frame in v["frames"]), None)
                        if aname is None:
                            raise InputError(f"frame {frame!r} is in no animation; name the 'animation' to put the "
                                             "copy in", param="animation")
                    a = anims.setdefault(aname, {"frames": [], "fps": DEFAULT_ANIM_FPS, "loop": True,
                                                 "durations": []})
                    src_i = a["frames"].index(frame) if frame in a["frames"] else None
                    if body.get("to") is not None:
                        at = _int(body["to"], "to", 0, len(a["frames"]))
                    else:
                        at = len(a["frames"]) if src_i is None else src_i + 1
                    dur = a["durations"][src_i] if src_i is not None else 1
                    new = _new_frame_name(aname, taken)
                    data = (d / "frames" / f"{frame}.png").read_bytes()
                    fo = (boxes_doc.get("frames") or {}).get(frame)
                    if isinstance(fo, dict) and fo:
                        boxes_doc.setdefault("frames", {})[new] = copy.deepcopy(fo)
                primary = f"assets/{name}/frames/{new}.png"
                txn.write_bytes(primary, data)
                paths.append(primary)
                a["frames"].insert(at, new)
                a["durations"].insert(at, dur)
                custom.append(new)
                result = new
            elif op == "delete":
                if frame is None:
                    raise InputError("delete needs the 'frame' to remove", param="frame")
                if aname is not None:
                    if aname not in anims:
                        raise NotFoundError(f"unknown animation {aname!r}", animation=aname)
                    a = anims[aname]
                    if body.get("index") is not None:
                        i = _occurrence(a, frame, body["index"], aname)
                        del a["frames"][i], a["durations"][i]
                    else:
                        if frame not in a["frames"]:
                            raise NotFoundError(f"animation {aname!r} has no frame {frame!r}", animation=aname,
                                                frame=frame)
                        keep = [(f, du) for f, du in zip(a["frames"], a["durations"]) if f != frame]
                        a["frames"], a["durations"] = [f for f, _ in keep], [du for _, du in keep]
                else:
                    if body.get("index") is not None:
                        raise InputError("index needs the 'animation' it counts in", param="index")
                    if frame not in on_disk and not any(frame in v["frames"] for v in anims.values()):
                        raise NotFoundError(f"frame not found: {frame}", frame=frame)
                    for v in anims.values():
                        keep = [(f, du) for f, du in zip(v["frames"], v["durations"]) if f != frame]
                        v["frames"], v["durations"] = [f for f, _ in keep], [du for _, du in keep]
                for k in [k for k, v in anims.items() if not v["frames"]]:
                    del anims[k]
                if not any(frame in v["frames"] for v in anims.values()):
                    for rel in (f"assets/{name}/frames/{frame}.png", f"assets/{name}/overrides/{frame}.png"):
                        if p.resolve_path(rel).is_file():
                            txn.delete(rel)
                            paths.append(rel)
                            primary = primary or rel
                    if isinstance(sc.get("overrides"), dict) and frame in sc["overrides"]:
                        txn.unset(["overrides", frame])
                    rec = sc.get("frames") if isinstance(sc.get("frames"), dict) else {}
                    for key in ("rig_sha256", "files"):
                        if isinstance(rec.get(key), dict) and frame in rec[key]:
                            txn.unset(["frames", key, frame])
                    custom = [c for c in custom if c != frame]
                    (boxes_doc.get("frames") or {}).pop(frame, None)
                result = frame
            elif op == "move":
                if aname is None or aname not in anims:
                    raise NotFoundError(f"unknown animation {aname!r}", animation=aname)
                a = anims[aname]
                i = _occurrence(a, frame, body.get("index"), aname)
                if body.get("to") is None:
                    raise InputError("move needs 'to' (the frame's new index)", param="to")
                to = _int(body["to"], "to", 0, len(a["frames"]) - 1)
                f, du = a["frames"].pop(i), a["durations"].pop(i)
                a["frames"].insert(to, f)
                a["durations"].insert(to, du)
                result = f
            elif op == "duration":
                if aname is None or aname not in anims:
                    raise NotFoundError(f"unknown animation {aname!r}", animation=aname)
                if "ticks" not in body:
                    raise InputError("duration needs 'ticks' (how many ticks of the animation's fps the frame "
                                     "holds; null = 1)", param="ticks")
                ms = 1 if body["ticks"] is None else _int(body["ticks"], "ticks", 1, MAX_TICKS)
                a = anims[aname]
                if body.get("index") is None and frame is not None:
                    if frame not in a["frames"]:
                        raise NotFoundError(f"animation {aname!r} has no frame {frame!r}", animation=aname,
                                            frame=frame)
                    idxs = [i for i, f in enumerate(a["frames"]) if f == frame]
                else:
                    idxs = [_occurrence(a, frame, body.get("index"), aname)]
                for i in idxs:
                    a["durations"][i] = ms
                result = a["frames"][idxs[0]]
            else:  # timing
                if aname is None or aname not in anims:
                    raise NotFoundError(f"unknown animation {aname!r}", animation=aname)
                if body.get("fps") is None and body.get("loop") is None:
                    raise InputError("timing needs 'fps' and/or 'loop'", param="fps")
                if body.get("fps") is not None:
                    anims[aname]["fps"] = _fps_value(body["fps"])
                if body.get("loop") is not None:
                    anims[aname]["loop"] = _strict_bool(body["loop"], "loop")
                result = None
            changed = (anims != before_anims or custom != before_custom or boxes_doc != before_boxes
                       or bool(txn.files))
            if not changed:
                txn.rollback()
                entry = None
            else:
                if anims != before_anims or not (sc.get("frames") or {}).get("animations"):
                    txn.set(["frames", "animations"], compact_animations(anims))
                if custom != before_custom:
                    txn.set(["frames", "custom"], custom)
                rec = sc.get("frames") if isinstance(sc.get("frames"), dict) else {}
                if "input_hashes" not in rec and op in ("add", "duplicate"):
                    # hand-made frames of an asset that never had a rig record: they match this master
                    txn.set(["frames", "input_hashes"], p._input_hashes(name))
                if boxes_doc != before_boxes:
                    _stage_boxes(txn, name, boxes_doc)
                    paths.append(f"assets/{name}/{BOXES_FILE}")
                paths.append(f"assets/{name}/{_SIDECAR}")
                entry = txn.commit(meta={"op": op, "frame": result, "animation": aname},
                                   primary=primary or f"assets/{name}/{_SIDECAR}")
        finally:
            txn.rollback()
    if entry is not None:
        _broadcast_files(studio, name, txn.op, paths, actor)
    out = studio.asset_details(name)
    out.update({"op": op, "frame": result, "animation": aname, "changed": entry is not None,
                "entry_id": entry["id"] if entry else None})
    return out


# ---------------------------------------------------------------------------
# Gameplay boxes
# ---------------------------------------------------------------------------

def read_boxes(p: Mode8Project, name: str) -> dict:
    """The hand-edited boxes doc of the asset (``{}`` without ``boxes.json``); malformed JSON is a 400."""
    path = p.resolve_path(f"assets/{name}/{BOXES_FILE}")
    if not path.is_file() or path.is_symlink():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InputError(f"assets/{name}/{BOXES_FILE} is not valid JSON ({short(str(exc), 120)}); fix or delete it",
                         path=f"assets/{name}/{BOXES_FILE}") from None
    if not isinstance(doc, dict):
        raise InputError(f"assets/{name}/{BOXES_FILE} must hold a JSON object", path=f"assets/{name}/{BOXES_FILE}")
    return _boxes_body(doc)


def _box_order(box: Any) -> Any:
    """``{"x", "y", "w", "h"}`` in that order (the file stores sorted keys)."""
    if isinstance(box, dict) and set(box) == {"x", "y", "w", "h"}:
        return {k: box[k] for k in ("x", "y", "w", "h")}
    return box


def _boxes_body(doc: dict) -> dict:
    out: dict = {}
    if "body" in doc:
        out["body"] = _box_order(doc["body"])
    frames = doc.get("frames")
    if isinstance(frames, dict):
        fr = {f: {k: _box_order(v[k]) for k in BOX_KEYS if k in v} for f, v in frames.items() if isinstance(v, dict)}
        fr = {f: v for f, v in fr.items() if v}
        if fr:
            out["frames"] = fr
    return out


def _stage_boxes(txn: _Txn, name: str, doc: dict) -> None:
    rel = f"assets/{name}/{BOXES_FILE}"
    body = _boxes_body(doc)
    if body:
        txn.write_json(rel, {"schema": BOXES_SCHEMA, **body})
    elif txn.p.resolve_path(rel).is_file():
        txn.delete(rel)


def _check_box(value: Any, size: tuple[int, int], what: str) -> dict | None:
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {"x", "y", "w", "h"}:
        raise InputError(f"{what} must be null, \"auto\" or {{\"x\", \"y\", \"w\", \"h\"}}, got {short(value)}",
                         param="boxes")
    x, y = _int(value["x"], f"{what}.x", 0), _int(value["y"], f"{what}.y", 0)
    w, h = _int(value["w"], f"{what}.w", 1), _int(value["h"], f"{what}.h", 1)
    if x + w > size[0] or y + h > size[1]:
        raise InputError(f"{what} ({x},{y} {w}x{h}) leaves the {size[0]}x{size[1]} frame", param="boxes")
    return {"x": x, "y": y, "w": w, "h": h}


def apply_box_overrides(computed: dict, overrides: dict | None) -> dict:
    """`computed` (:func:`mode8.boxes.compute_frame_boxes`) with the hand-edited `overrides` applied: a present
    ``body`` / ``hurtbox`` / ``hitbox`` key replaces the computed value (``None`` = no box); ``hitbox_frames``
    becomes the frames whose effective hitbox is set, in frame order. Overrides of unknown frames are ignored."""
    from .. import boxes as boxes_mod

    fn = getattr(boxes_mod, "apply_box_overrides", None)
    if callable(fn):
        return fn(computed, overrides)
    out = copy.deepcopy(computed)
    ov = overrides or {}
    if "body" in ov:
        out["body"] = copy.deepcopy(ov["body"])
    for f, fo in (ov.get("frames") or {}).items():
        if f in out.get("frames", {}) and isinstance(fo, dict):
            for k in BOX_KEYS:
                if k in fo:
                    out["frames"][f][k] = copy.deepcopy(fo[k])
    out["hitbox_frames"] = [f for f, v in out.get("frames", {}).items() if v.get("hitbox")]
    return out


def split_orphans(doc: dict, frame_names) -> tuple[dict, list[str]]:
    """``(doc without the frames that no longer exist, those frame names)``: a re-rig or an agent can drop a
    frame that still has edited boxes; they are kept on disk but never applied (an exporter refuses them)."""
    known = set(frame_names)
    frames = doc.get("frames") or {}
    orphaned = sorted(f for f in frames if f not in known)
    if not orphaned:
        return doc, []
    out = {k: v for k, v in doc.items() if k != "frames"}
    kept = {f: v for f, v in frames.items() if f in known}
    if kept:
        out["frames"] = kept
    return out, orphaned


def exporter_takes_box_overrides() -> bool:
    from ..export import export_sprites

    return "box_overrides" in inspect.signature(export_sprites).parameters


def export_inputs(studio: "Studio", name: str) -> tuple[dict[str, Image.Image], dict | None]:
    """``(frames, animations)`` an export of the asset uses: every ``frames/*.png`` (else the master as
    ``master``) and the sidecar's recorded animations (else ``None``: infer from names)."""
    p = studio.project
    fdir = studio._f(name, "frames")
    frame_paths = []
    if fdir.is_dir():
        for fp in sorted(fdir.glob("*.png")):
            try:
                frame_paths.append((fp.stem, studio._f(name, f"frames/{fp.name}")))
            except (InputError, ValueError):
                continue  # symlinked frame escaping the asset: never exported
    if frame_paths:
        frames = {}
        for stem, fp in frame_paths:
            with Image.open(fp) as im:
                frames[stem] = im.convert("RGBA")
        anims = (p._read_sidecar(name).get("frames") or {}).get("animations") or None
    else:
        with Image.open(studio._f(name, "master.png")) as im:
            frames = {"master": im.convert("RGBA")}
        anims = None
    return frames, anims


def _computed_boxes(studio: "Studio", name: str) -> dict:
    from ..boxes import compute_frame_boxes

    p = studio.project
    sc = p._read_sidecar(name)
    frames, anims = export_inputs(studio, name)
    with Image.open(studio._f(name, "master.png")) as im:
        master = im.convert("RGBA")
    parts = studio._f(name, "parts.png")
    legend = sc.get("parts_legend") if isinstance(sc.get("parts_legend"), dict) else None
    facing = (sc.get("frames") or {}).get("facing") or sc.get("facing")
    return compute_frame_boxes(frames, master=master, parts_path=str(parts) if parts.is_file() else None,
                               parts_legend=legend, animations=anims,
                               facing=facing if facing in ("left", "right") else None)


def boxes_view(studio: "Studio", name: str) -> dict:
    """``GET /api/assets/{name}/boxes``: effective boxes (overrides over computed), both inputs, undo flags."""
    p = studio.project
    p._require_asset(name)
    computed = _computed_boxes(studio, name)
    overrides = read_boxes(p, name)
    usable, orphaned = split_orphans(overrides, computed.get("frames") or {})
    eff = apply_box_overrides(computed, usable)
    ov_frames = overrides.get("frames") or {}
    frames = {f: {"hurtbox": v.get("hurtbox"), "hitbox": v.get("hitbox"),
                  "auto": {k: k not in (ov_frames.get(f) or {}) for k in BOX_KEYS}}
              for f, v in eff.get("frames", {}).items()}
    return {
        "ok": True,
        "asset": name,
        "frame_size": eff.get("frame_size"),
        "pivot": eff.get("pivot"),
        "frame_names": list(eff.get("frames", {})),
        "body": eff.get("body"),
        "body_auto": "body" not in overrides,
        "bounds": eff.get("bounds"),
        "hitbox_frames": eff.get("hitbox_frames"),
        "frames": frames,
        "computed": computed,
        "overrides": overrides,
        "orphaned": orphaned,
        "sha256": sha256_file(p.resolve_path(f"assets/{name}/{BOXES_FILE}")),
        "export_applies": exporter_takes_box_overrides(),
        **studio._undo_flags(name),
    }


BOXES_FIELDS = ("body", "frames", "replace", "expected_sha256", "actor")


def put_boxes(studio: "Studio", name: str, body: dict) -> dict:
    """``PUT /api/assets/{name}/boxes``: patch (or with ``replace`` swap) the hand-edited boxes, one entry."""
    actor = _actor(body)
    replace = body.get("replace", False)
    _strict_bool(replace, "replace")
    p = studio.project
    with p._locked():
        p._require_asset(name)
        path = p.resolve_path(f"assets/{name}/{BOXES_FILE}")
        p._check_expected(path, body.get("expected_sha256"))
        computed = _computed_boxes(studio, name)
        current = read_boxes(p, name)
        doc = {} if replace else copy.deepcopy(current)
        ref_size = tuple(computed.get("frame_size") or (1, 1))
        if "body" in body:
            v = body["body"]
            if v == "auto":
                doc.pop("body", None)
            else:
                doc["body"] = _check_box(v, ref_size, "body")
        frames = body.get("frames")
        if frames is not None:
            if not isinstance(frames, dict):
                raise InputError("frames must be an object {frame: {\"hurtbox\"?, \"hitbox\"?}}", param="frames")
            known = computed.get("frames") or {}
            sizes = _frame_sizes(studio, name)
            for f, fo in frames.items():
                if f not in known:
                    raise InputError(f"unknown frame {short(f, 60)}; the asset's frames are "
                                     f"{', '.join(list(known)[:20]) or 'none'}", param="frames", frame=clip_name(f))
                if not isinstance(fo, dict):
                    raise InputError(f"frames[{f!r}] must be an object", param="frames")
                bad = sorted(k for k in fo if k not in BOX_KEYS)
                if "body" in bad:
                    raise InputError("the body is one shape for the whole sprite (the engine body has one collision "
                                     "shape); set it with the top-level 'body'", param="frames")
                if bad:
                    raise InputError(f"frames[{f!r}] takes hurtbox and hitbox, not {', '.join(bad)}", param="frames")
                slot = doc.setdefault("frames", {}).setdefault(f, {})
                for k, v in fo.items():
                    if v == "auto":
                        slot.pop(k, None)
                    else:
                        slot[k] = _check_box(v, sizes.get(f, ref_size), f"frames[{f!r}].{k}")
        doc = _boxes_body(doc)
        entry = None
        if doc != current:
            txn = _Txn(p, name, actor, "boxes_edit")
            try:
                _stage_boxes(txn, name, doc)
                entry = txn.commit(meta={"frames": sorted((doc.get("frames") or {}))},
                                   primary=f"assets/{name}/{BOXES_FILE}")
            finally:
                txn.rollback()
    if entry is not None:
        _broadcast_files(studio, name, "boxes_edit", [f"assets/{name}/{BOXES_FILE}"], actor)
    out = boxes_view(studio, name)
    out.update({"changed": entry is not None, "entry_id": entry["id"] if entry else None})
    return out


def clip_name(value: Any) -> str:
    return str(value)[:60]


def _frame_sizes(studio: "Studio", name: str) -> dict[str, tuple[int, int]]:
    frames, _ = export_inputs(studio, name)
    return {f: im.size for f, im in frames.items()}


# ---------------------------------------------------------------------------
# Re-rig support (custom frames survive)
# ---------------------------------------------------------------------------

def keep_custom_on_rig(studio: "Studio", name: str) -> tuple[dict[str, Image.Image], dict[str, dict], dict]:
    """Before a re-rig: ``(custom frame base images, animations that hold a custom frame, rig_sha256 of the
    custom frames)``. The base image is the pre-override image (so the saved override composes back on top
    exactly once)."""
    p = studio.project
    sc = p._read_sidecar(name)
    on_disk = set(frame_names_on_disk(p, name))
    custom = [c for c in custom_frames(sc) if c in on_disk]
    bases: dict[str, Image.Image] = {}
    for f in custom:
        try:
            bases[f] = studio.rig_frame(name, f)
        except (InputError, OSError):
            continue
    anims = normalize_animations((sc.get("frames") or {}).get("animations"))
    kept = {a: v for a, v in anims.items() if any(f in bases for f in v["frames"])}
    rig_sha = (sc.get("frames") or {}).get("rig_sha256")
    rig_sha = {f: s for f, s in rig_sha.items() if f in bases} if isinstance(rig_sha, dict) else {}
    return bases, kept, rig_sha


# ---------------------------------------------------------------------------
# AI animation (ST-15): accept a finished animate job
# ---------------------------------------------------------------------------

def accept_animation(studio: "Studio", job: dict, body: dict) -> dict:
    """Write every frame of a completed ``animate`` job plus the animation's timing in ONE journal entry
    (``accept_animate``). The frames become custom frames (a re-rig keeps them); an override or rig base of a
    replaced frame is dropped (it described the old pixels); the animation's old frames that nothing else uses
    are deleted. Answers the asset detail + ``frames_written``, ``animation``, ``job_id``, ``entry_id``."""
    if job.get("status") != "completed":
        raise InputError(f"job {job['job_id']} is {job.get('status')}, only completed jobs can be accepted")
    if body.get("index") is not None:
        raise InputError("an animation is accepted whole: leave out index", param="index")
    actor = _actor(body)
    params = job.get("params") or {}
    asset, aname, names = job["asset"], params["animation"], list(params["frames"])
    paths = []
    for i, _ in enumerate(names, 1):
        path = studio.jobs.candidate_path(job["job_id"], i)
        if path is None:
            raise NotFoundError(f"frame {i} of job {job['job_id']} is gone; run the animation again",
                                job_id=job["job_id"])
        paths.append(path)
    p = studio.project
    with p._locked():
        d = p._require_asset(asset)
        with Image.open(d / "master.png") as m:
            msize = m.size
        sc = p._read_sidecar(asset)
        on_disk = frame_names_on_disk(p, asset)
        anims = working_animations(sc, on_disk)
        custom = custom_frames(sc)
        rec = sc.get("frames") if isinstance(sc.get("frames"), dict) else {}
        old = list((anims.get(aname) or {}).get("frames") or [])
        txn = _Txn(p, asset, actor, "accept_animate")
        written: list[str] = []
        try:
            for fname, path in zip(names, paths):
                fname = _validate_name(fname, "frame name")
                with Image.open(path) as im:
                    frame = im.convert("RGBA")
                if frame.size != msize:
                    raise InputError(f"frame {fname} is {frame.width}x{frame.height} but the master is "
                                     f"{msize[0]}x{msize[1]} (the canvas changed since the job ran)")
                rel = f"assets/{asset}/frames/{fname}.png"
                txn.write_image(rel, frame)
                written.append(rel)
                orel = f"assets/{asset}/overrides/{fname}.png"
                if p.resolve_path(orel).is_file():
                    txn.delete(orel)
                    written.append(orel)
                if isinstance(sc.get("overrides"), dict) and fname in sc["overrides"]:
                    txn.unset(["overrides", fname])
                if isinstance(rec.get("rig_sha256"), dict) and fname in rec["rig_sha256"]:
                    txn.unset(["frames", "rig_sha256", fname])
            anims[aname] = {"frames": names, "fps": params.get("fps") or DEFAULT_ANIM_FPS,
                            "loop": bool(params.get("loop", True)),
                            "durations": [int(t) for t in (params.get("durations") or [1] * len(names))]}
            removed = [f for f in old if f not in names and not any(f in v["frames"] for v in anims.values())]
            for f in removed:
                for rel in (f"assets/{asset}/frames/{f}.png", f"assets/{asset}/overrides/{f}.png"):
                    if p.resolve_path(rel).is_file():
                        txn.delete(rel)
                        written.append(rel)
                if isinstance(sc.get("overrides"), dict) and f in sc["overrides"]:
                    txn.unset(["overrides", f])
            custom = sorted((set(custom) - set(removed)) | set(names))
            txn.set(["frames", "animations"], compact_animations(anims))
            txn.set(["frames", "custom"], custom)
            if "input_hashes" not in rec:
                txn.set(["frames", "input_hashes"], p._input_hashes(asset))
            entry = txn.commit(meta={"job": job["job_id"], "animation": aname, "frames": names},
                               primary=f"assets/{asset}/frames/{names[0]}.png")
        finally:
            txn.rollback()
    studio.jobs._update(job["job_id"], message="accepted animation", accepted_index=None)
    studio.jobs._event("job_progress", job["job_id"])
    _broadcast_files(studio, asset, "accept_animate", written + [f"assets/{asset}/{_SIDECAR}"], actor)
    out = studio.asset_details(asset)
    out.update({"job_id": job["job_id"], "animation": aname, "frames_written": names, "entry_id": entry["id"]})
    return out


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

RENAME_FIELDS = ("new_name", "actor")
DUPLICATE_FIELDS = ("new_name", "actor")
DELETE_FIELDS = ("actor", "expected_sha256")
RESTORE_FIELDS = ("token", "actor")
RESIZE_FIELDS = ("width", "height", "anchor", "offset", "expected_sha256", "actor")


def routes(endpoint: Callable[..., Any], name_of: Callable[[Any], str], prefix: str = "/api/assets/{name}") -> list:
    """Starlette routes of this module; ``endpoint(fn, fields=...)`` wraps a sync ``fn(studio, request, body)``.

    ``POST /api/assets/restore`` must be mounted before any ``POST /api/assets/{name}`` route (there is none).
    """
    from starlette.routing import Route

    def asset_rename(s, req, body):
        return rename_asset(s, name_of(req), body)

    def asset_duplicate(s, req, body):
        return duplicate_asset(s, name_of(req), body)

    def asset_delete(s, req, body):
        return delete_asset(s, name_of(req), body)

    def asset_restore(s, req, body):
        return restore_asset(s, body)

    def asset_resize(s, req, body):
        return resize_canvas(s, name_of(req), body)

    def asset_frames(s, req, body):
        return frames_op(s, name_of(req), body)

    def asset_boxes_get(s, req, body):
        return boxes_view(s, name_of(req))

    def asset_boxes_put(s, req, body):
        return put_boxes(s, name_of(req), body)

    return [
        Route("/api/assets/restore", endpoint(asset_restore, fields=RESTORE_FIELDS), methods=["POST"]),
        Route(prefix, endpoint(asset_delete, fields=DELETE_FIELDS), methods=["DELETE"]),
        Route(prefix + "/rename", endpoint(asset_rename, fields=RENAME_FIELDS), methods=["POST"]),
        Route(prefix + "/duplicate", endpoint(asset_duplicate, fields=DUPLICATE_FIELDS), methods=["POST"]),
        Route(prefix + "/resize", endpoint(asset_resize, fields=RESIZE_FIELDS), methods=["POST"]),
        Route(prefix + "/frames", endpoint(asset_frames, fields=FRAMES_FIELDS), methods=["POST"]),
        Route(prefix + "/boxes", endpoint(asset_boxes_get), methods=["GET"]),
        Route(prefix + "/boxes", endpoint(asset_boxes_put, fields=BOXES_FIELDS), methods=["PUT"]),
    ]
