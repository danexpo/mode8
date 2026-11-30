"""The website's media manifest, its media rule and its placeholders.

`media_manifest.json` lists every image the site shows: the GPU-generated art (`assets`, with prompt,
seed, size and palette) and the CPU-made pieces (`derived`). Generated art is committed as 1x PNGs
in `site/tools/media/`. Until a file exists there, `Media` hands out a placeholder of the same size:
a hatched box that says TEMP, drawn in the asset's palette so the palette-locked parts of the
pipeline (recolor, export, lint) still run on it. Placeholders are never mistaken for art, the site
tags every frame that shows one, and `check_site.py` keeps them off the published site.

The media rule (`rule` in the manifest): a generated image is one run of the default command, one
try, at most 4 candidates, no tuning flags, and the site shows every candidate of that run.
`rule_breaks()` says why an asset's recorded `run` does not meet it; `gen_argv()` is the only place
a `mode8 gen` command line for the site is built, and it has no way to add a tuning flag.

Used by make_showcase.py; needs Pillow (installed with Mode 8).
"""
from __future__ import annotations

import json
from pathlib import Path

try:
    from PIL import Image, ImageDraw
except ImportError:      # check_site.py reads the rule from here and has only the standard library
    Image = ImageDraw = None

HERE = Path(__file__).resolve().parent
MANIFEST = HERE / "media_manifest.json"
MEDIA_DIR = HERE / "media"

# 3x5 pixel glyphs for the placeholder labels (rows top to bottom, '#' = ink)
_GLYPHS = {
    "A": ".#.|#.#|###|#.#|#.#", "B": "##.|#.#|##.|#.#|##.", "C": ".##|#..|#..|#..|.##", "D": "##.|#.#|#.#|#.#|##.",
    "E": "###|#..|##.|#..|###", "F": "###|#..|##.|#..|#..", "G": ".##|#..|#.#|#.#|.##", "H": "#.#|#.#|###|#.#|#.#",
    "I": "###|.#.|.#.|.#.|###", "J": "..#|..#|..#|#.#|.#.", "K": "#.#|#.#|##.|#.#|#.#", "L": "#..|#..|#..|#..|###",
    "M": "#.#|###|###|#.#|#.#", "N": "##.|#.#|#.#|#.#|#.#", "O": ".#.|#.#|#.#|#.#|.#.", "P": "##.|#.#|##.|#..|#..",
    "Q": ".#.|#.#|#.#|.#.|..#", "R": "##.|#.#|##.|#.#|#.#", "S": ".##|#..|.#.|..#|##.", "T": "###|.#.|.#.|.#.|.#.",
    "U": "#.#|#.#|#.#|#.#|###", "V": "#.#|#.#|#.#|#.#|.#.", "W": "#.#|#.#|###|###|#.#", "X": "#.#|#.#|.#.|#.#|#.#",
    "Y": "#.#|#.#|.#.|.#.|.#.", "Z": "###|..#|.#.|#..|###",
    "0": "###|#.#|#.#|#.#|###", "1": ".#.|##.|.#.|.#.|###", "2": "##.|..#|.#.|#..|###", "3": "##.|..#|.#.|..#|##.",
    "4": "#.#|#.#|###|..#|..#", "5": "###|#..|##.|..#|##.", "6": ".##|#..|###|#.#|###", "7": "###|..#|.#.|.#.|.#.",
    "8": "###|#.#|###|#.#|###", "9": "###|#.#|###|..#|##.", " ": "...|...|...|...|...", "-": "...|...|###|...|...",
}


def text_width(text: str) -> int:
    return max(0, len(text) * 4 - 1)


def draw_text(im, text: str, x: int, y: int, color) -> None:
    px = im.load()
    for i, ch in enumerate(text.upper()):
        rows = _GLYPHS.get(ch, _GLYPHS["-"]).split("|")
        for gy, row in enumerate(rows):
            for gx, cell in enumerate(row):
                xx, yy = x + i * 4 + gx, y + gy
                if cell == "#" and 0 <= xx < im.width and 0 <= yy < im.height:
                    px[xx, yy] = color


def hex_rgb(value: str) -> tuple[int, int, int]:
    value = value.lstrip("#")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


def luminance(rgb) -> float:
    return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]


def read_gpl(path: Path) -> list[str]:
    colors = []
    for line in path.read_text().splitlines():
        parts = line.split()
        if len(parts) >= 3 and all(p.isdigit() for p in parts[:3]):
            colors.append("#%02x%02x%02x" % tuple(int(p) for p in parts[:3]))
    return colors


NEUTRAL = ["#1b1f33", "#343b5c", "#525b85", "#c9cfe6"]   # placeholder tones when an asset has no fixed palette


def saturation(rgb) -> float:
    hi, lo = max(rgb), min(rgb)
    return 0.0 if hi == 0 else (hi - lo) / hi


def placeholder_tones(colors: list[str] | None) -> list[tuple[int, int, int]]:
    """Four tones, dark to light, for outline, fill, hatch and label. They are the palette's own
    colors, so palette-locked steps (lint, recolor, indexed export) accept a placeholder; the
    least saturated ones are chosen so a page full of placeholders stays quiet."""
    pool = [hex_rgb(c) for c in (colors or NEUTRAL) if c.lower() != "#000000"]
    if len(pool) < 4:
        pool = [hex_rgb(c) for c in NEUTRAL]
    quiet = sorted(sorted(pool, key=saturation)[:max(4, len(pool) // 3)], key=luminance)
    return [quiet[0], quiet[1], quiet[2], max(pool, key=luminance)]


def draw_placeholder(size, colors=None, ink=None, label="TEMP", note="", opaque=False):
    """A hatched TEMP box. `ink` (w, h) is the box inside a transparent canvas, standing on the bottom
    row and centered, the way a sprite stands; `opaque` fills the whole canvas instead."""
    w, h = size
    dark, fill, hatch, light = placeholder_tones(colors)
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    bw, bh = (w, h) if opaque or not ink else (min(ink[0], w), min(ink[1], h))
    x0, y0 = (w - bw) // 2, h - bh
    box = Image.new("RGBA", (bw, bh), (*fill, 255))
    px = box.load()
    for y in range(bh):
        for x in range(bw):
            if (x + y) % 6 == 0:
                px[x, y] = (*hatch, 255)
    d = ImageDraw.Draw(box)
    d.rectangle([0, 0, bw - 1, bh - 1], outline=(*dark, 255))
    lines = [t for t in (label, note) if t and text_width(t) + 4 <= bw]
    if lines and bh >= 7 * len(lines) + 2:
        band_h = 7 * len(lines) + 1
        by = (bh - band_h) // 2
        bw_text = max(text_width(t) for t in lines) + 4
        bx = (bw - bw_text) // 2
        d.rectangle([bx, by, bx + bw_text - 1, by + band_h - 1], fill=(*dark, 255))
        for i, t in enumerate(lines):
            draw_text(box, t, (bw - text_width(t)) // 2, by + 1 + i * 7 + (1 if i == 0 else 0), (*light, 255))
    im.paste(box, (x0, y0))
    return im


def draw_tile_placeholder(kind: str, size, colors=None):
    """A hatched stand-in for one terrain tile or prop of the hero scene, shaped enough that the
    scene reads (a lit top lip on walkable tiles, a see-through arch, a dark back wall)."""
    w, h = size
    dark, fill, hatch, light = placeholder_tones(colors)
    short = {"ground_top": "TOP", "ground_fill": "FILL", "ledge": "LEDGE", "stair_step": "STEP",
             "wall_back": "", "window_arch": "", "chest": "CHEST", "torch": ""}.get(kind, kind[:5].upper())
    if kind in ("chest", "torch"):
        im = draw_placeholder(size, colors, ink=(w, h), label=short or "T", note="")
        if kind == "torch":      # a bracket that visibly attaches, and a bright head
            im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            d = ImageDraw.Draw(im)
            d.rectangle([w // 2 - 2, h // 3, w // 2 + 1, h - 1], fill=(*fill, 255), outline=(*dark, 255))
            d.rectangle([w // 2 - 4, h - 4, w // 2 + 3, h - 1], fill=(*hatch, 255), outline=(*dark, 255))
            d.rectangle([w // 2 - 4, 2, w // 2 + 3, h // 3], fill=(*light, 255), outline=(*dark, 255))
        return im
    if kind == "wall_back":
        im = Image.new("RGBA", (w, h), (*dark, 255))
        px = im.load()
        for y in range(h):
            for x in range(w):
                if (x + y) % 8 == 0:
                    px[x, y] = (*fill, 255)
        return im
    if kind == "window_arch":
        im = draw_tile_placeholder("wall_back", size, colors)
        d = ImageDraw.Draw(im)
        d.rectangle([w // 4, h // 8, w - w // 4 - 1, h - 1], fill=(0, 0, 0, 0), outline=(*fill, 255))
        return im
    im = draw_placeholder(size, colors, opaque=True, label=short)
    d = ImageDraw.Draw(im)
    if kind in ("ground_top", "ledge", "stair_step"):
        d.rectangle([0, 0, w - 1, 1], fill=(*light, 255))
        d.line([0, 2, w - 1, 2], fill=(*hatch, 255))
    return im


def size_arg(size) -> str:
    return f"{size[0]}x{size[1]}"


def recipe(asset: dict) -> dict:
    """The recipe an asset's next run uses: the entry with its `next` block folded in. A `next`
    value of null removes the key (a tuning value the redraw no longer passes)."""
    out = {k: v for k, v in asset.items() if k != "next"}
    for key, value in asset.get("next", {}).items():
        if value is None:
            out.pop(key, None)
        else:
            out[key] = value
    return out


def gen_argv(asset: dict, media_dir: str = "site/tools/media") -> list[str]:
    """The one command that makes a generated asset: `mode8 gen` with the default flags only.

    The prompt, the art type, the blockout (when the asset has one), a palette (when it names one;
    otherwise the art type's auto palette), the size when the asset fixes one without a blockout,
    a seed so the run can be repeated, and how many candidates. Nothing else: no preset, resolution,
    color count, dither or keying flag. That is the media rule, and `check_site.py` checks the
    manifest against it."""
    argv = ["mode8", "gen", asset["prompt"], "--art-type", asset["art_type"]]
    if "draft" in asset:
        argv += ["--draft", f"drafts/{asset['id']}.png"]
    elif "size" in asset:
        argv += ["--size", size_arg(asset["size"])]
    if asset.get("palette", "auto") != "auto":
        argv += ["--palette", asset["palette"]]
    argv += ["--seed", str(asset["seed"]), "--n", str(asset["candidates"]),
             "--keep-candidates", f"{media_dir}/{asset['id']}.cands", "--out", f"{media_dir}/{asset['out']}"]
    return argv


TUNING_KEYS = ("res", "dither", "passes", "prompt_mode", "key_tol", "key_color", "bg", "outline_black",
               "metric", "workflow", "ref", "min_pose_match")


def rule_breaks(asset: dict, rule: dict) -> list[str]:
    """Why the run that made an asset's committed file does not meet the media rule ([] = it does)."""
    run = asset.get("run")
    if not run:
        return ["its run was not recorded"]
    why = []
    if run.get("tries") != rule["tries"]:
        why.append(f"it took {run.get('tries')} tries, and the rule is one")
    if max(run.get("candidates", 0), asset.get("candidates", 0)) > rule["max_candidates"]:
        why.append(f"it rendered {run.get('candidates')} candidates, and the rule is at most {rule['max_candidates']}")
    if run.get("flags"):
        why.append(f"it was made with {', '.join(run['flags'])}, and the rule is the default flags")
    return why


class Media:
    """Resolves manifest ids to 1x PNG files, synthesizing placeholders into `scratch` as needed."""

    def __init__(self, scratch: Path, palettes: dict[str, list[str]], manifest: Path = MANIFEST,
                 media_dir: Path = MEDIA_DIR):
        self.doc = json.loads(manifest.read_text())
        self.scratch = scratch
        self.media_dir = media_dir
        self.palettes = palettes
        self.assets = {a["id"]: a for a in self.doc["assets"]}
        self.derived = {d["id"]: d for d in self.doc["derived"]}
        self.palette = self.doc["palette"]
        self.rule = self.doc["rule"]
        scratch.mkdir(parents=True, exist_ok=True)

    def entry(self, id_: str) -> dict:
        return self.assets.get(id_) or self.derived[id_]

    def colors(self, id_: str) -> list[str] | None:
        name = self.entry(id_).get("palette", self.palette if id_ in self.derived else None)
        return self.palettes.get(name) if name and name != "auto" else None

    def final(self, id_: str) -> Path | None:
        """The committed generated file, when the manifest says it is ready and it exists."""
        e = self.assets.get(id_)
        if not e or e["status"] != "ready":
            return None
        path = self.media_dir / e["out"]
        if not path.is_file():
            raise SystemExit(f"media_manifest.json marks {id_!r} ready, but {path} is missing")
        return path

    def is_placeholder(self, id_: str) -> bool:
        e = self.entry(id_)
        return e["status"] != "ready"

    def pending(self, id_: str, _seen: tuple = ()) -> str | None:
        """Why an image that is on show still has to be made again, or None when it is final:
        its `redo` note, a run that breaks the media rule, or (derived images) a source that waits."""
        e = self.entry(id_)
        if e["status"] != "ready":
            return None                                   # a placeholder is not art waiting for anything
        why = [e["redo"]] if e.get("redo") else []
        if id_ in self.assets:
            why += rule_breaks(e, self.rule)
        if why:
            return "; ".join(why)
        waiting = []
        for need in e.get("requires", []):
            ids = [i for i in (*self.assets, *self.derived)
                   if i == need or (need.endswith("*") and i.startswith(need[:-1]) and i != id_)]
            waiting += [i for i in ids if i not in _seen
                        and (self.is_placeholder(i) or self.pending(i, (*_seen, id_)))]
        return f"it is made from art that is not final yet ({', '.join(waiting)})" if waiting else None

    def state(self, id_: str) -> dict:
        """What the page needs to tag a frame: {"placeholder": bool, "pending": str | None}."""
        return {"placeholder": self.is_placeholder(id_), "pending": self.pending(id_)}

    def path(self, id_: str) -> Path:
        """The 1x PNG for a generated asset: the committed file, or a placeholder."""
        done = self.final(id_)
        if done:
            return done
        e = self.entry(id_)
        out = self.scratch / f"{id_}.png"
        if not out.exists():
            opaque = e.get("art_type") in ("portrait", "scene", "tile") or id_ == "terrain_vignette"
            blockout = id_.startswith("blockout_")
            note = "BLOCKOUT" if blockout else id_.replace("icon_", "").replace("terrain_", "")[:10]
            draw_placeholder(e["size"], None if blockout else self.colors(id_), ink=e.get("placeholder_ink"),
                             label="TEMP", note=note, opaque=opaque).save(out)
        return out

    def candidates(self, id_: str) -> tuple[list[Path], int | None]:
        """Every candidate of a generated asset at 1x, and the index of the chosen one."""
        e = self.assets[id_]
        if self.final(id_):
            cands = sorted((self.media_dir / f"{id_}.cands").glob("cand_*.png"))
            report = self.report(id_) or {}
            return cands, report.get("kept", report.get("chosen_index"))    # kept by review, else top score
        paths = []
        for i in range(e.get("candidates", 1)):
            out = self.scratch / f"{id_}.cand{i + 1}.png"
            if not out.exists():
                draw_placeholder(e["size"], self.colors(id_), ink=e.get("placeholder_ink"),
                                 label="TEMP", note=str(i + 1)).save(out)
            paths.append(out)
        return paths, None

    def report(self, id_: str) -> dict | None:
        path = self.media_dir / f"{id_}.report.json"
        return json.loads(path.read_text()) if path.is_file() and self.final(id_) else None

    def tile(self, id_: str) -> Path:
        """A hero-scene terrain tile or prop from the `derived` list (placeholder until T3 lands)."""
        e = self.derived[id_]
        out = self.scratch / f"{id_}.png"
        if not out.exists():
            draw_tile_placeholder(e["tile"], e["size"], self.colors(id_)).save(out)
        return out

    def gen_plan(self) -> list[dict]:
        """The GPU jobs still to run, in queue order (one model family at a time): every asset that
        is a placeholder or waits for a redraw, as the recipe its next run uses."""
        order = {name: i for i, name in enumerate(self.doc["gpu"]["order"])}
        todo = [recipe(a) for a in self.doc["assets"]
                if a["status"] == "placeholder" or (a["status"] == "ready" and self.pending(a["id"]))]
        return sorted(todo, key=lambda a: (order.get(a["family"], 99), a["seed"]))
