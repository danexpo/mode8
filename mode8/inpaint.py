"""mode8.inpaint: Masked region regeneration and style-locked cast batching on top of `mode8.gen`.

`inpaint_region` re-renders a sprite with ComfyUI (the current master is the `--draft`), snaps the
candidates onto the locked palette, and composites candidate pixels ONLY where the region mask is
on and the pin mask is off. Pixels outside the mask are copied from the master byte-for-byte, so
a hand-finished sprite can be iterated region by region without drift. Paint the mask 1px wider
than the area you want changed when the new silhouette needs a fresh outline at its border: the
outline is only ever re-inked inside the editable region.

`generate_cast` batch-generates a consistent cast: an anchor member (or a supplied style
reference) is passed as `--ref` to every other member, then each member is optionally animated
and exported, and a palette consistency summary is computed across the whole cast.
"""
from __future__ import annotations

import json
import os
import re
import tempfile

import numpy as np
from PIL import Image

from .errors import InputError
from .limits import MAX_CANDIDATES, check_int
from . import _fsio
from . import gen
from .anim import RIGS, _strip_outline, animate_sprite
from .drafts import ARCHETYPES, make_draft
from .export import DEFAULT_EXPORT_FORMATS, EXPORT_FORMATS, export_sprites
from .lint import add_outer_outline, clean_stray_islands, lint_image
from .parts import pin_array
from .pixelize import load_palette_set, resolve_palette

INPAINT_PRESETS = ("kleinedit",)  # BC8: zctrl removed


def _load_rgba(src) -> Image.Image:
    if isinstance(src, Image.Image):
        return src.convert("RGBA")
    with Image.open(src) as im:
        return im.convert("RGBA")


def region_mask_array(mask, size: tuple[int, int] | None = None) -> np.ndarray:
    """Boolean (H, W) region mask from a path / image / array.

    Images whose alpha channel carries information (any pixel with alpha < 128) use alpha >= 128;
    otherwise luminance >= 128 (white = regenerate) is used.
    """
    if isinstance(mask, np.ndarray):
        arr = mask.astype(bool) if mask.ndim == 2 else mask[..., -1] >= 128
    else:
        im = mask if isinstance(mask, Image.Image) else Image.open(mask)
        try:
            has_alpha = im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info)
            alpha = np.asarray(im.convert("RGBA"))[..., 3] if has_alpha else None
            if alpha is not None and (alpha < 128).any():
                arr = alpha >= 128
            else:
                arr = np.asarray(im.convert("L")) >= 128
        finally:
            if not isinstance(mask, Image.Image):
                im.close()
    if size is not None and arr.shape != (size[1], size[0]):
        raise InputError(f"mask is {arr.shape[1]}x{arr.shape[0]}, master is {size[0]}x{size[1]}")
    return arr


def composite_region(
    master: Image.Image,
    candidate: Image.Image,
    editable: np.ndarray,
    outline_black: bool = True,
) -> Image.Image:
    """Take `candidate` pixels where `editable`, clean/re-ink there, and keep the master elsewhere."""
    m = np.asarray(master.convert("RGBA"))
    c = np.asarray(candidate.convert("RGBA"))
    comp = m.copy()
    comp[editable] = c[editable]
    comp[comp[..., 3] < 128] = 0
    comp[..., 3] = np.where(comp[..., 3] >= 128, 255, 0)
    im = Image.fromarray(comp, "RGBA")
    if outline_black:
        processed = np.asarray(add_outer_outline(_strip_outline(im)))
    else:
        processed = np.asarray(clean_stray_islands(im))
    final = m.copy()
    final[editable] = processed[editable]
    return Image.fromarray(final, "RGBA")


def _mask_preview(master: Image.Image, mask: np.ndarray, pins: np.ndarray | None) -> Image.Image:
    """Master dimmed, regenerated region tinted red, pinned pixels tinted cyan."""
    arr = np.asarray(master.convert("RGBA")).astype(np.float32)
    out = arr.copy()
    out[..., :3] *= 0.45
    out[..., 3] = np.maximum(arr[..., 3], 90)
    tint = np.array([255, 60, 60], dtype=np.float32)
    out[mask, :3] = arr[mask, :3] * 0.4 + tint * 0.6
    out[mask, 3] = 255
    if pins is not None:
        pm = pins & mask
        out[pm, :3] = arr[pm, :3] * 0.4 + np.array([60, 230, 255], dtype=np.float32) * 0.6
    return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8), "RGBA")


def inpaint_region(
    master_path_or_img,
    mask_path_or_img,
    prompt: str,
    palette_path: str,
    out_path: str | None = None,
    pin_mask=None,
    preset: str = "kleinedit",
    n: int = 3,
    seed: int | None = None,
    outline_black: bool = True,
    key_tol: int = 55,
    sheet_path: str | None = None,
    keep_candidates: str | None = None,
    workflow_path: str | None = None,
    timeout_s: float = 600,
    poll_interval: float = 1.0,
    on_progress=None,
    return_image: bool = False,
    should_cancel=None,
    key_color="auto",
    despill: bool = True,
    *,
    comfy_url: str | None = None,
    passes: int | None = None,
) -> dict:
    """Regenerate only the masked region of a master sprite via ComfyUI and return a JSON report.

    The region is `mask` (alpha >= 128, or luminance >= 128 for opaque/grayscale masks) minus
    `pin_mask` (hand-painted pixels that must survive). Everything outside the region is kept
    byte-identical. Candidates are scored with `lint_image` (+ the generator's own score) and the
    best one is written to `out_path`. `return_image=True` adds the winning PIL image as `image`.
    `key_color` / `despill` are passed to :func:`mode8.gen.generate_asset` (adaptive chroma key by default).
    `comfy_url` is the ComfyUI server (default: :func:`mode8.gen.resolve_comfy_url`). `passes`: see
    :func:`mode8.gen.generate_asset` (default: two, so the repainted region comes back on the sprite's grid).
    """
    if comfy_url is not None:
        comfy_url = gen.check_comfy_url(comfy_url)
    if preset not in INPAINT_PRESETS:
        raise InputError(f"inpaint needs a draft-locked preset {INPAINT_PRESETS}, got {preset!r}")
    n = check_int(n, "n", 1, MAX_CANDIDATES)
    master = _load_rgba(master_path_or_img)
    size = master.size
    mask = region_mask_array(mask_path_or_img, size)
    if not mask.any():
        raise InputError("mask is empty: paint the region to regenerate (white or opaque pixels)")
    pins = pin_array(pin_mask, size)
    editable = mask & ~pins if pins is not None else mask.copy()
    pinned_in_mask = int((mask & pins).sum()) if pins is not None else 0
    if not editable.any():
        raise InputError("every masked pixel is pinned")

    palette_path = resolve_palette(palette_path)
    allowed = load_palette_set(palette_path) | ({(0, 0, 0)} if outline_black else set())
    m_arr = np.asarray(master)

    if keep_candidates:
        os.makedirs(keep_candidates, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="mode8_inpaint_") as td:
        draft_p = os.path.join(td, "master_draft.png")
        # With outline_black the 1px outer outline is re-inked after compositing, so the model sees
        # the outline-stripped master (interior blacks kept); otherwise the snapped outline would
        # grow the silhouette by one pixel on every inpaint pass.
        (_strip_outline(master) if outline_black else master).save(draft_p)
        gen_keep = os.path.join(keep_candidates, "gen") if keep_candidates else os.path.join(td, "gen")
        snap_palette = palette_path
        if outline_black:
            # Snap onto palette + #000000 so interior blacks (eyes, outline pockets) survive the pass.
            snap_palette = os.path.join(td, "snap_palette.hex")
            with open(snap_palette, "w", encoding="utf-8", newline="\n") as fh:
                fh.write("".join("%02x%02x%02x\n" % c for c in sorted(allowed)))
        gen_res = gen.generate_asset(
            prompt, os.path.join(td, "gen_best.png"), snap_palette, preset=preset, draft_path=draft_p,
            n=n, seed=seed, outline_black=False, key_tol=key_tol, keep_candidates=gen_keep,
            workflow_path=workflow_path, timeout_s=timeout_s, poll_interval=poll_interval, on_progress=on_progress,
            should_cancel=should_cancel, key_color=key_color, despill=despill, comfy_url=comfy_url, passes=passes,
        )

        scored: list[dict] = []
        sheet_items: list[tuple[str, Image.Image, str]] = [
            ("ORIGINAL", master, "draft"),
            ("MASK", _mask_preview(master, mask, pins), "draft"),
        ]
        for cand in gen_res["candidates"]:
            with Image.open(cand["file"]) as ci:
                cand_im = ci.convert("RGBA")
            final = composite_region(master, cand_im, editable, outline_black=outline_black)
            f_arr = np.asarray(final)
            rep = lint_image(final, size=size, palette=allowed, allow_outline_black=outline_black,
                             file_label=f"inpaint_{cand['index']}")
            changed = int((f_arr != m_arr).any(axis=-1).sum())
            ok = rep["pass"]
            score = (10.0 if ok else 0.0) + 0.5 * float(cand["score"]) + (1.0 if changed else 0.0)
            entry = {
                "index": cand["index"],
                "seed": cand["seed"],
                "score": round(score, 3),
                "pass": ok,
                "lint_errors": rep["errors"],
                "changed_pixels": changed,
                "colors_used": rep["metrics"].get("colors", 0),
                "file": None,
            }
            if keep_candidates:
                fp = os.path.join(keep_candidates, f"inpaint_{cand['index']}.png")
                final.save(fp)
                entry["file"] = fp
            scored.append({"entry": entry, "image": final, "score": score})
            sheet_items.append((f"#{cand['index']} {'PASS' if ok else 'FAIL'} d={changed}", final, "ok" if ok else "fail"))
            if on_progress:
                on_progress({"event": "composited", **{k: v for k, v in entry.items() if k != "lint_errors"}})

    best = max(scored, key=lambda s: s["score"])
    best_im = best["image"]
    if out_path:
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        best_im.save(out_path)
    if sheet_path:
        gen._save_review_sheet(sheet_items, sheet_path)

    b_arr = np.asarray(best_im)
    preserved = int((mask & pins & (b_arr == m_arr).all(axis=-1)).sum()) if pins is not None else 0
    result = {
        "out": out_path,
        "size": [size[0], size[1]],
        "preset": preset,
        "seed": gen_res["seed"],
        "prompt": prompt,
        "palette": palette_path,
        "masked_pixels": int(mask.sum()),
        "editable_pixels": int(editable.sum()),
        "pinned_pixels_in_mask": pinned_in_mask,
        "pinned_pixels_preserved": preserved,
        "outside_mask_untouched": bool((b_arr[~mask] == m_arr[~mask]).all()),
        "changed_pixels": best["entry"]["changed_pixels"],
        "chosen_index": best["entry"]["index"],
        "score": best["entry"]["score"],
        "pass": best["entry"]["pass"],
        "lint_errors": best["entry"]["lint_errors"],
        "candidates": [s["entry"] for s in scored],
        "warnings": gen_res["warnings"],
        "key_color": gen_res.get("key_color"),
        "key_name": gen_res.get("key_name"),
        "key_margin": gen_res.get("key_margin"),
        "sheet": sheet_path,
        "keep_candidates": keep_candidates,
    }
    if return_image:
        result["image"] = best_im
    return result


# ---------------------------------------------------------------------------
# Cast batching
# ---------------------------------------------------------------------------

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]*$")
_MEMBER_KEYS = {
    "name", "archetype", "draft", "prompt", "rig", "rig_file", "size", "facing", "seed", "anchor",
    "animate", "export", "n", "palette",
}


def _default_rig(archetype: str | None) -> str | None:
    """The built-in rig an archetype animates with: its ``ARCHETYPE_INFO`` rig (a slime is ``blob``), else
    guessed from the name (archetypes of older manifests)."""
    if not archetype:
        return None
    try:
        from .drafts import ARCHETYPE_INFO

        rig = (ARCHETYPE_INFO.get(archetype) or {}).get("rig")
        if isinstance(rig, str) and rig:
            return rig
    except ImportError:  # pragma: no cover
        pass
    if archetype.startswith(("humanoid", "knight", "adventurer")):
        return "humanoid"
    if archetype.startswith("boss_quadruped"):
        return "boss_quadruped"
    if archetype.startswith("quadruped"):
        return "quadruped"
    if archetype == "flyer":
        return "flyer"
    if archetype == "topdown_hero":
        return "topdown"
    if archetype.startswith("mech"):
        return "mech"
    if archetype == "starfighter":
        return "vehicle"
    return None


def _default_facing(archetype: str | None) -> str | None:
    if archetype and archetype.endswith("_left"):
        return "left"
    if archetype and archetype.endswith("_right"):
        return "right"
    return None


def load_cast_manifest(manifest_path_or_dict) -> tuple[dict, str | None]:
    """Load a cast manifest from a dict or a `.json` / `.toml` file -> (manifest, base_dir)."""
    if isinstance(manifest_path_or_dict, dict):
        return dict(manifest_path_or_dict), None
    path = str(manifest_path_or_dict)
    if path.lower().endswith(".toml"):
        import tomllib

        with open(path, "rb") as fh:
            try:
                data = tomllib.load(fh)
            except tomllib.TOMLDecodeError as exc:
                raise InputError(f"cast manifest {path} is not valid TOML: {exc}") from exc
    else:
        with open(path, encoding="utf-8") as fh:
            try:
                data = json.load(fh)
            except json.JSONDecodeError as exc:
                raise InputError(f"cast manifest {path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise InputError(f"cast manifest {path} must be an object")
    return data, os.path.dirname(os.path.abspath(path))


def _rel(path: str | None, base: str | None) -> str | None:
    if path is None or base is None or os.path.isabs(path) or os.path.exists(path):
        return path
    cand = os.path.join(base, path)
    return cand if os.path.exists(cand) else path


def plan_cast(manifest_path_or_dict, out_dir: str, style_ref: str | None = None) -> dict:
    """Validate a cast manifest and return the ordered job plan (no files written, no ComfyUI)."""
    manifest, base = load_cast_manifest(manifest_path_or_dict)
    if "palette" not in manifest:
        raise InputError('cast manifest needs a "palette" (bundled name or .gpl/.hex path)')
    palette = resolve_palette(_rel(str(manifest["palette"]), base))
    preset = manifest.get("preset", "kleinedit")
    if preset != "kleinedit":
        raise InputError(f"cast preset must be 'kleinedit' (draft-locked), got {preset!r}")
    ref = style_ref or manifest.get("style_ref")
    ref = _rel(ref, base) if ref else None
    if ref and not os.path.isfile(ref):
        raise InputError(f"style_ref {ref!r} does not exist")
    n = manifest.get("n", 3)
    if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= MAX_CANDIDATES:
        raise InputError(f"cast 'n' must be an integer within 1..{MAX_CANDIDATES}, got {n!r}", param="n")
    base_seed = manifest.get("seed")
    if base_seed is not None and (isinstance(base_seed, bool) or not isinstance(base_seed, int)):
        raise InputError(f"cast 'seed' must be an integer, got {base_seed!r}")
    # Same policy as `mode8 gen` (BC7): absent = an outline only where the art has none, in its darkest color;
    # true = that outline in #000000; false = never add one.
    outline_black = manifest.get("outline_black")
    if outline_black is not None and not isinstance(outline_black, bool):
        raise InputError(f"cast 'outline_black' must be true, false or absent, got {outline_black!r}",
                         param="outline_black")
    default_export = manifest.get("export", True)

    members = manifest.get("members")
    if not isinstance(members, list) or not members:
        raise InputError('cast manifest needs a non-empty "members" list')
    seen: set[str] = set()
    jobs: list[dict] = []
    anchors = []
    for i, mem in enumerate(members):
        where = f"member {i}"
        if not isinstance(mem, dict):
            raise InputError(f"{where} must be an object")
        unknown = set(mem) - _MEMBER_KEYS
        if unknown:
            raise InputError(f"{where}: unknown keys {sorted(unknown)} (allowed: {', '.join(sorted(_MEMBER_KEYS))})")
        name = mem.get("name")
        if not isinstance(name, str) or not _NAME_RE.match(name):
            raise InputError(f"{where}: 'name' must use only letters, digits, '_' and '-', got {name!r}")
        if name in seen:
            raise InputError(f"duplicate cast member name {name!r}")
        seen.add(name)
        where = f"member '{name}'"
        prompt = mem.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            raise InputError(f"{where}: needs a non-empty 'prompt'")
        archetype, draft = mem.get("archetype"), mem.get("draft")
        if bool(archetype) == bool(draft):
            raise InputError(f"{where}: give exactly one of 'archetype' ({', '.join(ARCHETYPES)}) or 'draft' (PNG path)")
        if archetype and archetype not in ARCHETYPES:
            raise InputError(f"{where}: unknown archetype {archetype!r}; choose from {', '.join(ARCHETYPES)}")
        if draft:
            draft = _rel(draft, base)
            if not os.path.isfile(draft):
                raise InputError(f"{where}: draft {draft!r} does not exist")
        size = mem.get("size")
        if size is not None:
            if (not isinstance(size, (list, tuple)) or len(size) != 2
                    or not all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in size)):
                raise InputError(f"{where}: 'size' must be [width, height] positive integers, got {size!r}")
            size = [int(size[0]), int(size[1])]
        rig_file = mem.get("rig_file")
        rig = mem.get("rig", _default_rig(archetype)) if not rig_file else None
        if isinstance(rig, str) and rig.lower().endswith(".json"):
            rig_file, rig = rig, None
        if rig_file:
            rig_file = _rel(rig_file, base)
            if not os.path.isfile(rig_file):
                raise InputError(f"{where}: rig file {rig_file!r} does not exist")
        elif rig not in (None, *RIGS):
            raise InputError(f"{where}: unknown rig {rig!r}; choose from {', '.join(RIGS)} or a .json rig file")
        facing = mem.get("facing", _default_facing(archetype))
        if facing not in (None, "left", "right"):
            raise InputError(f"{where}: facing must be 'left' or 'right', got {facing!r}")
        animate = bool(mem.get("animate", True)) and bool(rig or rig_file)
        export = mem.get("export", default_export)
        if export is True:
            export = list(DEFAULT_EXPORT_FORMATS)
        elif export in (False, None):
            export = []
        elif isinstance(export, str):
            export = [export]
        bad = [f for f in export if f not in EXPORT_FORMATS]
        if bad:
            raise InputError(f"{where}: unknown export format(s) {bad}; choose from {', '.join(EXPORT_FORMATS)}")
        if export and not animate:
            export = []
        seed = mem.get("seed")
        if seed is None and base_seed is not None:
            seed = base_seed + 1000 * i
        mn = mem.get("n", n)
        if isinstance(mn, bool) or not isinstance(mn, int) or not 1 <= mn <= MAX_CANDIDATES:
            raise InputError(f"{where}: 'n' must be an integer within 1..{MAX_CANDIDATES}, got {mn!r}", param="n")
        m_pal = resolve_palette(_rel(str(mem["palette"]), base)) if mem.get("palette") else palette
        mdir = os.path.join(out_dir, name)
        job = {
            "name": name,
            "prompt": prompt,
            "archetype": archetype,
            "draft": draft or os.path.join(mdir, f"{name}_draft.png"),
            "make_draft": bool(archetype),
            "size": size,
            "palette": m_pal,
            "out": os.path.join(mdir, f"{name}.png"),
            "sheet": os.path.join(mdir, f"{name}_review.png"),
            "seed": seed,
            "n": mn,
            "rig": rig,
            "rig_file": rig_file,
            "facing": facing,
            "animate": animate,
            "frames_dir": os.path.join(mdir, "frames") if animate else None,
            "export": export,
            "export_dir": os.path.join(mdir, "export") if export else None,
            "anchor": bool(mem.get("anchor", False)),
            "ref": None,
        }
        if job["anchor"]:
            anchors.append(name)
        jobs.append(job)
    if len(anchors) > 1:
        raise InputError(f"only one cast member may set 'anchor': true, got {anchors}")
    anchor = anchors[0] if anchors else jobs[0]["name"]
    jobs.sort(key=lambda j: j["name"] != anchor)  # anchor first, stable otherwise
    for job in jobs:
        job["anchor"] = job["name"] == anchor
        if ref:
            job["ref"] = ref
        elif not job["anchor"]:
            job["ref"] = jobs[0]["out"]
    return {
        "out_dir": out_dir,
        "palette": palette,
        "preset": preset,
        "style_ref": ref,
        "anchor": anchor,
        "outline_black": outline_black,
        "jobs": jobs,
    }


def _color_set(path: str) -> set[tuple[int, int, int]]:
    with Image.open(path) as im:
        arr = np.asarray(im.convert("RGBA"))
    px = arr[..., :3][arr[..., 3] >= 128]
    return {tuple(int(v) for v in c) for c in np.unique(px.reshape(-1, 3), axis=0)} if len(px) else set()


def cast_consistency(members: list[dict], palette_path: str, anchor: str) -> dict:
    """Summarize palette usage across cast sprites (`members`: [{"name", "out"}])."""
    allowed = load_palette_set(palette_path) | {(0, 0, 0)}
    sets = {m["name"]: _color_set(m["out"]) for m in members}
    union = set().union(*sets.values()) if sets else set()
    shared = set.intersection(*sets.values()) if sets else set()
    a = sets.get(anchor, set())
    per: dict[str, dict] = {}
    for name, cs in sets.items():
        jac = len(cs & a) / len(cs | a) if (cs | a) else 1.0
        per[name] = {
            "colors": len(cs),
            "off_palette": len(cs - allowed),
            "jaccard_vs_anchor": round(jac, 3),
        }
    others = [v["jaccard_vs_anchor"] for k, v in per.items() if k != anchor]
    hexes = lambda cs: sorted("#%02x%02x%02x" % c for c in cs)  # noqa: E731
    return {
        "anchor": anchor,
        "palette_locked": all(v["off_palette"] == 0 for v in per.values()),
        "cast_colors": len(union),
        "shared_colors": hexes(shared),
        "palette_coverage": round(len(union & allowed) / max(1, len(allowed)), 3),
        "mean_jaccard_vs_anchor": round(sum(others) / len(others), 3) if others else 1.0,
        "members": per,
    }


def generate_cast(
    manifest_path_or_dict,
    out_dir: str,
    style_ref: str | None = None,
    dry_run: bool = False,
    on_progress=None,
    timeout_s: float = 600,
    poll_interval: float = 1.0,
    key_color="auto",
    *,
    comfy_url: str | None = None,
    passes: int | None = None,
) -> dict:
    """Batch-generate a style-locked cast from a JSON/TOML manifest.

    Manifest: `{"palette", "preset", "style_ref", "n", "seed", "outline_black", "export",
    "members": [{"name", "archetype" | "draft", "prompt", "rig", "size", "facing", "anchor", ...}]}`.
    The anchor (first member, or the one with `"anchor": true`) is generated first and passed as
    `--ref` to every other member; a `style_ref` (argument or manifest) is passed to all members
    instead. Members with a rig are animated and exported. `dry_run=True` only validates and
    returns the plan. `comfy_url` is the ComfyUI server (default: :func:`mode8.gen.resolve_comfy_url`).
    """
    if comfy_url is not None:
        comfy_url = gen.check_comfy_url(comfy_url)
    plan = plan_cast(manifest_path_or_dict, out_dir, style_ref)
    if dry_run:
        return {**plan, "dry_run": True, "pass": True}

    os.makedirs(out_dir, exist_ok=True)
    results: list[dict] = []
    for member_i, job in enumerate(plan["jobs"], 1):
        mdir = os.path.dirname(job["out"])
        os.makedirs(mdir, exist_ok=True)
        if job["make_draft"]:
            make_draft(job["archetype"], job["draft"], palette_path=job["palette"],
                       size=tuple(job["size"]) if job["size"] else None)
        elif job["size"]:
            with Image.open(job["draft"]) as d:
                if d.size != tuple(job["size"]):
                    resized = os.path.join(mdir, f"{job['name']}_draft.png")
                    d.convert("RGBA").resize(tuple(job["size"]), Image.NEAREST).save(resized)
                    job["draft"] = resized
        member_progress = None
        if on_progress:
            on_progress({"event": "member_start", "name": job["name"], "ref": job["ref"], "index": member_i,
                         "count": len(plan["jobs"])})

            def member_progress(ev: dict, _name: str = job["name"]) -> None:
                # the member's own gen events, tagged with the member (candidate numbers restart per member)
                on_progress({**ev, "member": _name})
        g = gen.generate_asset(
            job["prompt"], job["out"], job["palette"], preset=plan["preset"], draft_path=job["draft"],
            ref_path=job["ref"], n=job["n"], seed=job["seed"], outline_black=plan["outline_black"],
            sheet_path=job["sheet"], timeout_s=timeout_s, poll_interval=poll_interval, key_color=key_color,
            comfy_url=comfy_url, passes=passes, on_progress=member_progress,
        )
        member = {
            "name": job["name"],
            "anchor": job["anchor"],
            "out": job["out"],
            "draft": job["draft"],
            "ref": job["ref"],
            "seed": g["seed"],
            "pass": g["pass"],
            "score": g["score"],
            "colors_used": g["colors_used"],
            "draft_iou": g["draft_iou"],
            "sheet": job["sheet"],
            "warnings": g["warnings"],
            "key_color": g.get("key_color"),
            "animation": None,
            "export": None,
        }
        if job["animate"]:
            a = animate_sprite(job["out"], job["rig"], job["frames_dir"], prefix=job["name"],
                               facing=job["facing"], rig_file=job["rig_file"])
            member["animation"] = {"frames_dir": job["frames_dir"], "frames": a["frame_names"],
                                   "animations": a["animations"], "rig": a["rig"]}
            if job["export"]:
                e = export_sprites(a["frames"], job["export_dir"], name=job["name"], formats=job["export"],
                                   animations=a["animations"])
                member["export"] = {"out_dir": job["export_dir"], "files": e["files"]}
        results.append(member)
        if on_progress:
            on_progress({"event": "member_done", "name": job["name"], "pass": member["pass"]})

    consistency = cast_consistency(results, plan["palette"], plan["anchor"])
    report = {
        "dry_run": False,
        "out_dir": out_dir,
        "palette": plan["palette"],
        "preset": plan["preset"],
        "style_ref": plan["style_ref"],
        "anchor": plan["anchor"],
        "members": results,
        "pass": all(m["pass"] for m in results),
        "consistency": consistency,
    }
    report_path = os.path.join(out_dir, "cast.json")
    _fsio.write_json(report_path, report)
    report["report"] = report_path
    return report


__all__ = [
    "INPAINT_PRESETS",
    "cast_consistency",
    "composite_region",
    "generate_cast",
    "inpaint_region",
    "load_cast_manifest",
    "plan_cast",
    "region_mask_array",
]
