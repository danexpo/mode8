#!/usr/bin/env python3
"""Check the website before it is published. Python standard library only.

    python site/tools/check_site.py                       # the release gate (the Pages workflow runs this)
    python site/tools/check_site.py --allow-placeholders  # while art is still being regenerated

It fails when:

  * the home page shows a placeholder, or art that waits for a redraw (unless --allow-placeholders);
  * a file the home page, the 404 page or showcase-data.js refers to is missing;
  * an `<img class="pixel">` declares a size that is not the PNG's real size (it would be shown
    at a fractional scale);
  * the media manifest has an asset without a prompt, seed, size or palette, a duplicate id, or a
    `ready` asset whose file, gen report or candidates are not committed;
  * a generated image breaks the media rule (one try, at most 4 candidates, default flags), its
    next recipe names a tuning flag, or the page does not show every candidate of its run
    (--allow-placeholders lets a broken run through while the art is regenerated, never the rest);
  * anything under site/ still cuts art out of docs/images, or names an image that was removed
    because it failed the quality bar.

Prints one JSON line; exit 0 when clean, 1 otherwise.
"""
from __future__ import annotations

import argparse
import json
import re
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from media import TUNING_KEYS, recipe, rule_breaks  # noqa: E402  (no Pillow needed for these)

SITE = Path(__file__).resolve().parents[1]
TOOLS = SITE / "tools"
SHOWCASE = SITE / "assets" / "showcase"
DATA = SITE / "assets" / "js" / "showcase-data.js"

# removed because they failed the quality bar; nothing may bring them back by name
RETIRED = ("hero_demo", "genre_tile", "genre_mech", "genre_topdown", "light_mech", "drafts.png",
           "d2s_", "BGMODE", "Shipped anyway", "docs/images", "DOCS_IMAGES")
GEN_FIELDS = ("id", "family", "status", "art_type", "prompt", "seed", "candidates", "size", "palette", "out")


def png_size(path: Path) -> tuple[int, int] | None:
    with path.open("rb") as f:
        head = f.read(24)
    return struct.unpack(">II", head[16:24]) if head[:8] == b"\x89PNG\r\n\x1a\n" else None


def showcase_data() -> dict:
    text = DATA.read_text(encoding="utf-8")
    return json.loads(text[text.index("{"):text.rindex("}") + 1])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--allow-placeholders", action="store_true", help="do not fail on placeholder or pending art")
    args = ap.parse_args()
    errors: list[str] = []

    # ---- the pages refer only to files that exist, at their real size
    for page in ("index.html", "404.html", "models.html"):
        html = (SITE / page).read_text(encoding="utf-8")
        html = re.sub(r"<pre\b.*?</pre>", "", html, flags=re.S)        # code samples are not references
        for ref in re.findall(r'(?:src|href)="([^"#?]+)"', html):
            if re.match(r"[a-z]+:", ref) or ref.startswith("//") or ref in ("./", "./manual/index.html"):
                continue
            if not (SITE / ref).exists():
                errors.append(f"{page}: missing file {ref}")
        for tag in re.findall(r"<img\b[^>]*>", html):
            src = re.search(r'\bsrc="(assets/showcase/[^"]+\.png)"', tag)
            w, h = re.search(r'\bwidth="(\d+)"', tag), re.search(r'\bheight="(\d+)"', tag)
            if not (src and w and h and "pixel" in tag):
                continue
            path = SITE / src.group(1)
            if path.exists() and png_size(path) != (int(w.group(1)), int(h.group(1))):
                errors.append(f"{page}: {src.group(1)} is {png_size(path)}, the page says {w.group(1)}x{h.group(1)}")

    # ---- showcase-data.js: every image it names exists; nothing unfinished is on show
    data = showcase_data()
    named: set[str] = set()

    def collect(value) -> None:      # every bare file name in the data, except inside CLI transcripts
        if isinstance(value, dict):
            for key, item in value.items():
                if key not in ("terminal", "export_files"):
                    collect(item)
        elif isinstance(value, list):
            for item in value:
                collect(item)
        elif isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_]+\.(?:png|webp|css)", value):
            named.add(value)

    collect(data)
    for name in sorted(named):
        if not (SHOWCASE / name).is_file():
            errors.append(f"showcase-data.js names {name}, which is not in assets/showcase")
    open_items = {id_: m for id_, m in data.get("media", {}).items() if m.get("placeholder") or m.get("pending")}
    if open_items and not args.allow_placeholders:
        temp = sorted(i for i, m in open_items.items() if m.get("placeholder"))
        waiting = sorted(i for i, m in open_items.items() if not m.get("placeholder"))
        if temp:
            errors.append(f"{len(temp)} placeholder images: {', '.join(temp)}")
        if waiting:
            errors.append(f"{len(waiting)} images wait for a redraw: {', '.join(waiting)}")
    skipped = [b["where"] for b in data.get("blocks_run", []) if not b.get("ran")]
    if skipped and not args.allow_placeholders:
        errors.append(f"copy blocks that were not run when the site was built: {', '.join(skipped)} "
                      "(run make_showcase.py --gpu)")

    # ---- the manifest can regenerate what it lists
    manifest = json.loads((TOOLS / "media_manifest.json").read_text(encoding="utf-8"))
    seen: set[str] = set()
    for entry in manifest["assets"] + manifest["derived"]:
        if entry["id"] in seen:
            errors.append(f"media_manifest.json: duplicate id {entry['id']}")
        seen.add(entry["id"])
    seeds: dict[int, str] = {}
    for asset in manifest["assets"]:
        missing = [k for k in GEN_FIELDS if k not in asset]
        if missing:
            errors.append(f"media_manifest.json: {asset['id']} lacks {', '.join(missing)}")
            continue
        if asset["palette"] == "auto" and "colors" not in asset:
            errors.append(f"media_manifest.json: {asset['id']} uses an auto palette but names no color count")
        if asset["seed"] in seeds:
            errors.append(f"media_manifest.json: {asset['id']} and {seeds[asset['seed']]} share seed {asset['seed']}")
        seeds[asset["seed"]] = asset["id"]
        if asset["status"] == "ready" and not (TOOLS / "media" / asset["out"]).is_file():
            errors.append(f"media_manifest.json: {asset['id']} is ready but site/tools/media/{asset['out']} is missing")
    # ---- the media rule: one try, at most 4 candidates, default flags, every candidate on the page
    rule = manifest.get("rule") or {}
    if rule.get("tries") != 1 or not 1 <= rule.get("max_candidates", 0) <= 4:
        errors.append("media_manifest.json: the media rule must say one try and at most 4 candidates")
    else:
        index = (SITE / "index.html").read_text(encoding="utf-8")
        sheets = {i for group in re.findall(r'data-sheet="([^"]+)"', index) for i in group.split(",")}
        sheets |= set(re.findall(r'data-d2s-pick="([^"]+)"', index))
        broken: list[str] = []
        for asset in manifest["assets"]:
            if asset["status"] == "conditional" or any(k not in asset for k in GEN_FIELDS):
                continue
            id_ = asset["id"]
            plan = recipe(asset)
            tuned = [k for k in TUNING_KEYS if k in plan]
            if tuned:
                errors.append(f"media_manifest.json: {id_} asks for tuning ({', '.join(tuned)}); the media rule is the default flags")
            if plan["candidates"] > rule["max_candidates"]:
                errors.append(f"media_manifest.json: {id_} asks for {plan['candidates']} candidates; the media rule allows {rule['max_candidates']}")
            if asset["status"] != "ready":
                continue
            why = rule_breaks(asset, rule)
            if why:
                broken.append(f"{id_} ({'; '.join(why)})")
            report_path = TOOLS / "media" / f"{id_}.report.json"
            cands = sorted((TOOLS / "media" / f"{id_}.cands").glob("cand_*.png"))
            if not report_path.is_file() or not cands:
                errors.append(f"media_manifest.json: {id_} is ready but its gen report or its candidates are not in site/tools/media/")
                continue
            report = json.loads(report_path.read_text(encoding="utf-8"))
            if report.get("seed") != asset["seed"]:
                errors.append(f"media_manifest.json: {id_} says seed {asset['seed']}, its gen report says {report.get('seed')}")
            want = (asset.get("run") or {}).get("candidates")
            if want is not None and len(cands) != want:
                errors.append(f"media_manifest.json: {id_} says its run made {want} candidates, {len(cands)} are committed")
            shown = data.get("runs", {}).get(id_, {}).get("candidates", [])
            if len(shown) != len(cands):
                errors.append(f"showcase-data.js: {id_} shows {len(shown)} of the {len(cands)} candidates of its run")
            if id_ in data.get("media", {}) and id_ not in sheets:
                errors.append(f"index.html: nothing opens the run sheet of {id_} (no data-sheet button names it)")
        if broken and not args.allow_placeholders:
            errors.append(f"{len(broken)} generated images come from runs that break the media rule: {'; '.join(broken)}")
    unfinished = sorted(e["id"] for e in manifest["assets"] + manifest["derived"] if e["status"] == "placeholder")
    if unfinished and not args.allow_placeholders:
        errors.append(f"media_manifest.json: {len(unfinished)} entries are still placeholders: {', '.join(unfinished)}")

    # ---- nothing retired comes back
    for path in [SITE / "index.html", SITE / "404.html", TOOLS / "make_showcase.py", TOOLS / "media.py",
                 SITE / "assets" / "js" / "site.js", SITE / "assets" / "css" / "home.css",
                 SITE / "brand" / "src" / "og-card.html", DATA]:
        text = path.read_text(encoding="utf-8")
        for word in RETIRED:
            if word in text:
                errors.append(f"{path.relative_to(SITE)}: mentions retired `{word}`")

    print(json.dumps({"ok": not errors, "errors": errors, "media": len(data.get("media", {})),
                      "placeholders": sum(1 for m in data.get("media", {}).values() if m.get("placeholder")),
                      "pending": sum(1 for m in data.get("media", {}).values() if m.get("pending") and not m.get("placeholder"))}))
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
