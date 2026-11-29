---
title: Mode 8 Manual
summary: What Mode 8 is, who it is for, and where to find everything in this manual.
order: 0
---

# Mode 8 Manual

The SNES picture processor had Modes 0 to 7. Mode 8 is the one they never shipped: an offline, agent-first pixel-art studio and pipeline. It is a Python command-line tool, an MCP server for coding agents, and a browser-based pixel editor, and all three work on the same files on your disk.

![The starter knight's nine animation frames, exported as a 4x preview GIF by mode8 export](images/index/hero.gif)

## What Mode 8 does

Mode 8 makes and maintains the 2D art of a game:

- **Sprites in any genre**: side-view characters, top-down RPG heroes, dialogue portraits, 2:1 isometric buildings, widescreen scenes and title screens, inventory icons, and seamless tiles. Pick an [art type](concepts/art-types.md) and the defaults follow.
- **Animation without "boiling"**: you approve *one* master sprite, and Mode 8 moves its pixels into walk, jump, attack and hurt frames. No frame is re-diffused, so faces and colors never flicker.
- **Deterministic helpers**: tiles, autotiles, palette swaps, VFX strips, 9-slice UI kits, a bitmap font, lighting maps. These run on the CPU and give the same pixels every time.
- **Engine-ready output**: packed atlases, Godot 4 `SpriteFrames` and playable scenes, PixiJS, Phaser 3, LÖVE, CSS sprites, indexed PNGs, Aseprite files, and Unity `.meta` files (experimental).
- **Generation on your own machine**: the AI part runs on a local ComfyUI with open-weight Apache-2.0 models (FLUX.2 Klein 4B or Z-Image-Turbo). Nothing goes to a cloud service.

> [!TIP]
> Only four commands ever need ComfyUI: `mode8 gen`, `mode8 inpaint`, `mode8 cast` (unless you pass `--dry-run`) and `mode8 setup`. Everything else, including the Studio editor, works on a laptop with no GPU and no network. The [offline quickstart](getting-started/quickstart-offline.md) shows you around in about five minutes.

## Who it is for

- **Game developers** who want consistent, palette-locked art that drops straight into an engine.
- **Pixel artists** who want a fast editor that understands palettes, outlines, animation frames and layers, and that happily works with no AI at all.
- **Coding agents** such as Claude Code. Every command prints exactly one JSON object and exits with a stable code. The whole surface is described by `mode8 schema`. Agents can edit the same project as a human, safely, through a shared undo journal.

That last point is the big idea. Mode 8 is *agent-first*: a human in the [Studio](guides/studio.md) and an agent over [MCP](guides/agents-and-mcp.md) can work on the same sprite at the same time, and neither can silently overwrite the other's work. [Humans and agents](concepts/humans-and-agents.md) explains how.

## How the manual is organized

### Getting started

1. [Install Mode 8](getting-started/install.md): Python, the optional extras, and a quick check that it works.
2. [Offline quickstart](getting-started/quickstart-offline.md): a starter project, lint, export, palette swap and VFX, with no GPU.
3. [Set up ComfyUI](getting-started/comfyui-setup.md): `mode8 doctor`, `mode8 setup` and the models.
4. [Your first project](getting-started/first-project.md): init, draft, generate, animate and export a hero from start to finish.
5. [Starter templates](getting-started/starter-templates.md): ready-made platformer, top-down, isometric and sci-fi projects.

### Concepts

- [Projects](concepts/projects.md): `mode8.toml`, assets, masters, sidecars and the format version guard.
- [Art types](concepts/art-types.md): the seven profiles and the defaults they choose.
- [Palettes](concepts/palettes.md): locked palettes, the reserved black outline, and where palettes come from.
- [Drafts, rigs and parts](concepts/drafts-rigs-and-parts.md): pose drafts, animation rigs and painted part maps.
- [Layers and history](concepts/layers-and-history.md): layer stacks, undo and redo, and conflict detection.
- [Humans and agents](concepts/humans-and-agents.md): co-editing the same files, the journal, and why Mode 8 is agent-first.

### Guides

Task-by-task walkthroughs: [the Studio](guides/studio.md), [agents and MCP](guides/agents-and-mcp.md), [generating sprites](guides/generating-sprites.md), [animation](guides/animation.md), [tiles and autotiles](guides/tiles-and-autotiles.md), [palette swaps](guides/palette-swaps.md), [VFX](guides/vfx.md), [lighting maps](guides/lighting-maps.md), [UI kits](guides/ui-kits.md), [bitmap fonts](guides/bitmap-fonts.md), [exporting to engines](guides/exporting-to-engines.md), [Godot](guides/godot.md), [importing art](guides/importing-art.md), [Aseprite](guides/aseprite.md) and [quality checks](guides/quality-checks.md).

### Reference

The exact, frozen details: [CLI](reference/cli.md), [MCP tools](reference/mcp-tools.md), [Studio HTTP API](reference/studio-http-api.md), [Python API](reference/python-api.md), [output envelope](reference/output-envelope.md), [limits](reference/limits.md), [project format](reference/project-format.md), [engine formats](reference/engine-formats.md), [bundled palettes](reference/bundled-palettes.md), [stability and versioning](reference/stability-and-versioning.md), [troubleshooting](reference/troubleshooting.md), [FAQ](reference/faq.md) and the [glossary](reference/glossary.md).

## The contract in one paragraph

Mode 8 1.0 froze its public surface under Semantic Versioning. Every command prints `{"ok": true, ...}` on success or `{"ok": false, "error": {"type", "msg", ...}}` on failure. Exit codes are `0` (done), `1` (a check failed), `2` (your input is wrong) and `3` (a runtime or backend error). When in doubt, ask the tool itself:

```bash
$ mode8 schema --section exit_codes
{"exit_codes": {"CHECK_FAILED": {"code": 1, "description": "The command ran but a check it reports failed (lint, quality-strict, verify, doctor, gen, inpaint, cast, autotile, ui lint, starter lint, setup download); ...
```

See [the output envelope](reference/output-envelope.md) and [stability and versioning](reference/stability-and-versioning.md) for the full story.

## See also

- [Install Mode 8](getting-started/install.md)
- [Offline quickstart](getting-started/quickstart-offline.md)
- [Humans and agents](concepts/humans-and-agents.md)
- [Glossary](reference/glossary.md)
