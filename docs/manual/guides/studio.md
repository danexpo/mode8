---
title: The Studio
summary: A tour of mode8 studio, the local browser pixel editor and AI workbench that edits the same project files as the CLI and your agents.
order: 10
---

# The Studio

`mode8 studio` is a pixel editor that runs in your browser and works directly on a Mode 8 project folder. It knows about palettes, outlines, drafts, part maps, animation frames and layers, and it has an AI pane for generating and repainting with your local ComfyUI. It is also the human half of Mode 8's co-editing story: everything you do is journaled and undoable, and changes made by agents or scripts appear on your canvas live.

It works fully offline. Without ComfyUI you lose the AI pane and nothing else.

![The Studio editing the platformer starter's hero: assets and tools on the left, the canvas in the middle, lint and preview on the right, animation frames below](../images/studio/studio-workbench.png)

## Starting the Studio

Install the `studio` extra first (see [install](../getting-started/install.md#the-optional-extras)), then point the Studio at a project folder. A folder without a project is initialized for you.

```bash
$ mode8 studio ./my-platformer --no-browser
{"ok": true, "url": "http://127.0.0.1:8420/?token=...", "lan_url": null, "allowed_hosts": ["127.0.0.1", "::1", "localhost"], "host": "127.0.0.1", "port": 8420, "token": "...", "project_root": ".../my-platformer", "project_initialized": false, "comfy_url": "http://127.0.0.1:8188", "mode8_version": "1.0.0", "license": "AGPL-3.0-only", "source_url": "https://github.com/danexpo/mode8"}
```

The Studio prints one "ready" JSON line, opens your browser (unless you pass `--no-browser`) and keeps running until you stop it with <kbd>Ctrl</kbd>+<kbd>C</kbd>. Open the `url` from the ready line: it carries a per-session `token`.

| Option | Default | Use it to |
|---|---|---|
| `--port` | `8420` | Run on another port (1 to 65535) |
| `--no-browser` | off | Start without opening a browser tab |
| `--comfy-url` | `COMFY_URL`, then `comfy_url` in `mode8.toml`, then `http://127.0.0.1:8188` | Use a ComfyUI somewhere else (the same order as every other command; see [Set up ComfyUI](../getting-started/comfyui-setup.md#pointing-mode-8-at-another-comfyui)) |
| `--host` | `127.0.0.1` | Bind to another address |
| `--allow-host` | none | Accept extra `Host` names, such as a LAN hostname |

### Security

The Studio is local-only by default: it binds to `127.0.0.1`, every API call and the live-update socket need the session token, and requests whose `Host` or `Origin` is not a local name are rejected (HTTP 403). If you bind a non-loopback address with `--host`, Mode 8 prints a warning on stderr, because anyone who can reach that address and holds the token can edit your project. Add other host names with `--allow-host`.

## A tour of the screen

**Left column**

- **Assets**: every asset in the project, with its size, frame count and palette. Click one to open it. **+ New** creates one (see below).
- **Tools**: pencil, eraser, line, rectangle, fill, eyedropper, mask brush, pin brush, marquee select and the shade brush, plus brush size and the **Filled**, **Mirror**, **Dither** and **Perfect** (pixel-perfect 1px strokes) toggles.
- **Palette**: the locked palette of the asset. **Edit** opens the palette editor, **Import** adds a `.gpl` or `.hex` file, **Replace** recolors every pixel of the secondary color to the primary one. Below it, **Swap palette** remaps the whole asset to another palette, with a live **Preview** before you commit.

**Center**

- **Canvas tabs**: **Master** (the sprite; "hand edits are auto-pinned so they survive AI regeneration"), **Draft** (the 1x pose), **Parts** (the painted part map), **Pins** (the pin mask) and **Frame** (a per-frame override).
- **View toggles**: **Tiled** (a 3x3 wrap preview, on by default for tile assets), **Ghost** (the draft under the canvas), **Lint** (squiggles on problem pixels), **Onion** (onion skin on frames) and **Pins**.
- **Timeline**: play the animation at any fps, pick an animation, toggle onion skin, choose a rig and facing, and **Re-Rig Frames** from the current master (optionally "Use painted parts"). A **STALE** tag appears when the frames no longer match the master.

**Right column**

- **Lint & Preview**: a 1x and 2x in-context preview, PASS or FAIL, draft and mirrored IoU meters, an interior-black check and optional quality checks, with **Re-lint** and **Auto-Fix**.
- **AI**: generation and masked repaint (see below).
- **Export**: one-click engine exports (see below).
- **Layers**: the layer stack of the asset, with add, duplicate, delete, up, down, merge and flatten.

The top bar has **Undo**, **Redo**, **Outline** (add the 1px black outline), **Auto-Fix**, zoom, **Grid** and the backdrop toggle.

## Creating an asset

**+ New** opens the New Asset dialog:

![The New Asset dialog: name, Start from presets, size, archetype draft and palette](../images/studio/studio-new-asset.png)

- **Start from** fills in size, draft and palette for an [art type](../concepts/art-types.md): Sprite, Top-Down, Portrait, Isometric, Scene / Title, Icon or Tile. Everything stays editable.
- **UI Kit** instead creates a palette-locked 9-slice piece (`dialog_box`, `panel`, `button`, `slot_frame` or `health_bar`, in the `bevel`, `flat`, `rounded` or `scifi` style). The piece's kind, style and margins are recorded under `ui` in its sidecar. See [UI kits](ui-kits.md).
- **Archetype draft** starts from one of the 20 [pose drafts](../concepts/drafts-rigs-and-parts.md), or a blank canvas.

Asset names are unique within a project. Creating one whose name is taken is refused with an `AssetExistsError` (HTTP 409), so an existing asset is never overwritten.

## Painting

The editor works in whole pixels at integer zoom. Everything you paint is snapped to the locked palette, and black stays reserved for the outline. Some highlights:

- **Marquee select** (<kbd>Q</kbd>): drag a box, drag inside it to move the pixels, nudge with the arrow keys (<kbd>Shift</kbd> for 8px), copy, cut and paste (the clipboard survives switching frames and assets), flip with <kbd>Shift</kbd>+<kbd>H</kbd> or <kbd>Shift</kbd>+<kbd>V</kbd>, then <kbd>Enter</kbd> to commit as one undo step or <kbd>Esc</kbd> to cancel. On touch screens these actions appear as buttons above the canvas.
- **Shade brush** (<kbd>U</kbd>): steps each touched pixel one ramp step darker in the palette; right-drag (or the **Lighten** toggle on touch) goes lighter.
- **Tiled canvas** (<kbd>T</kbd>): paint across the seams of a tile on a 3x3 wrap preview. **Offset ½** and the 1px wrap-shift arrows move the seams to the middle; master, layers, pins and parts shift together as one undo step.
- **Pins** (<kbd>P</kbd>): mark pixels the AI must never change. Your hand edits on the master are pinned automatically.
- **Frames**: open a frame in the **Frame** tab and paint a fix. It is stored as a sparse override, so it survives the next **Re-Rig Frames**.

### Keyboard shortcuts

Press <kbd>?</kbd> in the Studio for the full list. The essentials:

| Action | Keys |
|---|---|
| Pencil, eraser, line, rectangle, fill | <kbd>B</kbd>, <kbd>E</kbd>, <kbd>L</kbd>, <kbd>R</kbd>, <kbd>G</kbd> |
| Eyedropper | <kbd>I</kbd> or hold <kbd>Alt</kbd> |
| Mask brush, pin brush, marquee select, shade brush | <kbd>M</kbd>, <kbd>P</kbd>, <kbd>Q</kbd>, <kbd>U</kbd> |
| Dither, mirror-X, filled rectangle | <kbd>D</kbd>, <kbd>X</kbd>, <kbd>F</kbd> |
| Brush size | <kbd>[</kbd> and <kbd>]</kbd> |
| Swap primary and secondary color | <kbd>S</kbd> |
| Pan | <kbd>Space</kbd> + drag, or the middle mouse button |
| Zoom, fit | mouse wheel or <kbd>+</kbd> / <kbd>-</kbd>, <kbd>0</kbd> |
| Grid, backdrop cycle, tiled view | <kbd>H</kbd>, <kbd>K</kbd>, <kbd>T</kbd> |
| Draft ghost, lint squiggles, onion skin | <kbd>V</kbd>, <kbd>N</kbd>, <kbd>O</kbd> |
| Master, Draft, Parts, Pins, Frame tabs | <kbd>1</kbd> to <kbd>5</kbd> |
| Previous and next frame, play and pause | <kbd>,</kbd> and <kbd>.</kbd>, <kbd>Enter</kbd> |
| Undo, redo | <kbd>Ctrl</kbd>+<kbd>Z</kbd>, <kbd>Ctrl</kbd>+<kbd>Y</kbd> |

<kbd>K</kbd> cycles four backdrops (midnight sky, transparency checker, charcoal and light) so you can check the sprite against dark and light scenes.

## Palettes

The **Edit** button turns the palette into a working copy. Click a chip to recolor it, reorder with the arrows, remove colors, and grow a 4-step hue-shifted shading ramp around any color with **+ Ramp** (shadows drift cooler, highlights warmer). **Save** writes a project palette to `palettes/<name>.gpl`; a bundled palette is never overwritten, it is saved as `<name>_custom`. **Save & Apply** also remaps the open asset onto it.

**Import** (or dropping a file on the Palette panel) adds a GIMP `.gpl` or a `.hex` list to the project. Pure black entries are dropped and reported, since black is reserved for the outline. See [palettes](../concepts/palettes.md).

## The AI pane

![The AI pane while ComfyUI is offline: the badge says "Offline — Pixel Editor Ready" and the Generate button is disabled](../images/studio/studio-ai-pane.png)

With ComfyUI running (see [Set up ComfyUI](../getting-started/comfyui-setup.md)), the AI pane offers:

- **Generate**: a prompt plus the **Art type**, **Preset**, number of **Candidates**, **Seed**, an optional **Style reference** asset, and **Quantize & Tiling** controls (locked palette or auto colors, background handling, metric, dither, Tile X and Tile Y). **Guide with draft**, **Black outline** and **Respect pins** are checked for a sprite (the art type sets the defaults).
- **Mask Repaint**: paint a mask with the mask brush (<kbd>M</kbd>) and regenerate only that region. Pinned pixels survive.
- **Candidate Compare**: candidates land in a tray. Tap one to pin it over the canvas, drag the wipe divider to compare it with the current master, hold <kbd>\</kbd> to flash the master, and read each candidate's changed-pixel count. Accepting a candidate is one journaled, undoable step.

When ComfyUI is offline, the pane says so and **Recheck** tries again. Painting, lint, rigging and export keep working.

## Exporting

![The Export pane with format groups for Godot, Web and Other engines, plus FPS, GIF scale and emission settings](../images/studio/studio-export-pane.png)

The Export pane writes the open asset with the same engine as `mode8 export`:

- **Godot**: Atlas (sprite sheet + JSON), Godot (`SpriteFrames.tres`), GIF, plus opt-in Aseprite (and `<name>_layers.aseprite` for layered assets), Godot Scene (`.tscn` with hitboxes), Normal Map and Emission Map. Godot files reference `res://assets/`.
- **Web**: PixiJS, Phaser and CSS Sprite.
- **Other**: LÖVE, Indexed PNG (with an indexed-palette picker) and Unity (with a pixels-per-unit field; tagged *experimental*).

FPS, GIF scale and the emission glow preset are set at the bottom. Text exports (`.lua`, `.css`, `_demo.html`, `.meta`, `.hex`, `.fnt`) download as plain-text attachments, so an exported demo page never runs inside the Studio. See [exporting to engines](exporting-to-engines.md).

## Undo, history and live sync

Every change you make (a stroke, a layer edit, an accepted candidate, a palette swap) is one entry in the project journal. **Undo** and **Redo** walk the asset's shared history, which includes changes made by agents and scripts; see [layers and history](../concepts/layers-and-history.md).

The Studio watches the project folder. When an agent saves a sprite through MCP, or a script writes a file, the canvas updates on its own. If you both edit the same asset at once, whoever saves second gets a conflict instead of silently overwriting the other. [Humans and agents](../concepts/humans-and-agents.md) shows how that plays out.

## On tablets and phones

The layout collapses into drawers on small screens, and the canvas supports touch painting and pinch-to-zoom. To reach the Studio from another device on your network, start it with `--host 0.0.0.0`. The ready line then carries a `lan_url` (your machine's LAN address plus the token) to open on the other device, and Mode 8 prints a warning on stderr, because anyone who can reach that address and holds the token can edit the project.

## See also

- [Your first project](../getting-started/first-project.md)
- [Humans and agents](../concepts/humans-and-agents.md)
- [Layers and history](../concepts/layers-and-history.md)
- [Studio HTTP API](../reference/studio-http-api.md): the routes the Studio itself uses
