---
title: FAQ
summary: Short answers to the questions people ask most about Mode 8, from GPUs to palettes to upgrades.
order: 120
---

# FAQ

Quick answers, each with a pointer to the page that has the whole story. If your question is "why did this command fail?", [Troubleshooting](troubleshooting.md) is the faster route.

## Getting started

### Do I need a GPU or ComfyUI?

Only for AI generation: `mode8 gen`, `mode8 inpaint`, `mode8 cast` (except `--dry-run`) and Studio's generation jobs talk to a ComfyUI backend, and `mode8 setup` / `mode8 doctor` help you set one up. Everything else runs offline on the CPU: `draft`, `tile`, `autotile`, `anim`, `parts`, `export`, `maps`, `recolor`, `fx`, `ui`, `font`, `import`, `pixelize`, `lint`, `verify`, `layers`, `aseprite` and `init --template`. Try [Quickstart (offline)](../getting-started/quickstart-offline.md), then [ComfyUI Setup](../getting-started/comfyui-setup.md) when you want generation.

### Why does `mode8 doctor` exit 1?

Because ComfyUI is not reachable (or a model or node is missing), and `doctor` exists to check exactly that. Its report has `"pass": false` and `hints` on what to do. If you only use the CPU commands, you can ignore it. See [Troubleshooting](troubleshooting.md#mode8-doctor-exits-1).

### How do I point Mode 8 at a ComfyUI on another machine or port?

Pass `--comfy-url` (on `gen`, `inpaint`, `cast` and `doctor`; MCP `comfy_url`), set the `COMFY_URL` environment variable, or put `comfy_url` in your project's `mode8.toml`. They win in that order, and without any of them Mode 8 uses `http://127.0.0.1:8188`. `mode8 doctor` reports the `comfy_url` it resolved, so run it to check. See [Troubleshooting](troubleshooting.md#which-comfyui-url-is-used).

### How do I see every option of a command?

`mode8 <command> --help`, or the [CLI Reference](cli.md). For scripts and agents, `mode8 schema --section cli` has the same information as JSON. Valid archetypes, rigs and tile kinds are also listed in each command's `--help` choices and in the MCP resource `mode8://archetypes`.

## Output and scripting

### Why does every command print JSON?

Mode 8 is built for agents and scripts as much as for people: every command (except the `mcp` and `studio` servers) prints exactly one JSON object on stdout, so a caller never has to scrape text. Diagnostics go to stderr. `--help` and `--version` are the only plain-text outputs. Pipe through `python -m json.tool` (or `jq`) when you want it pretty.

### How do I tell success from failure in a script?

Use the exit code first: `0` success, `1` a check failed, `2` bad input, `3` runtime error. Then read `ok` and, on failure, `error.type`. The full table is on [Output Envelope and Exit Codes](output-envelope.md#exit-codes).

### Why did a command exit 1 when it printed `"ok": true`?

`ok` says the command itself worked; `pass` says whether the check it ran passed. `lint`, `verify`, `doctor`, `gen`, `inpaint`, `cast`, `autotile`, `ui`, `setup` and `init --template` report `pass`, and exit `1` when it is `false`. Read `errors`, `issues`, `failed_assets` or `hints` in the report.

### Is the output deterministic?

The CPU generators are: the same inputs and the same Mode 8 version give the same pixels and the same files, which is what makes the exports diff-friendly in git. AI generation depends on the backend, model and `--seed`. The exact pixels are not part of the stability contract, so a new version may draw a slightly better sprite from the same command. See [Stability and Versioning](stability-and-versioning.md#what-is-not-part-of-the-contract).

## Palettes and art

### Why is there no black in the bundled palettes?

Pure black (`#000000`) is reserved for the 1px outer outline that Mode 8 sprites use. None of the bundled palettes contains it, `lint` accepts it on the outline by default, and `lint --check-interior-black` flags it inside the body. See [Bundled Palettes](bundled-palettes.md) and [Palettes](../concepts/palettes.md).

### Can I use my own palette?

Yes. Anywhere a `--palette` is accepted you can pass a file path instead of a bundled name: a GIMP `.gpl`, a `.hex` or `.txt` file of `rrggbb` lines, or even a PNG, whose opaque colors become the palette:

```bash
mode8 lint hero.png --palette my-game/palettes/hero.gpl
```

Inside a project, palettes live in `palettes/<name>.gpl`, and `default_palette` in `mode8.toml` can name one. Studio can import and edit project palettes. See [Palettes](../concepts/palettes.md).

### My fresh draft fails lint with off-palette colors. Why?

`mode8 draft` without `--palette` colors the pose with a default ramp. Make the draft with the palette you lint against: `mode8 draft knight_right --palette nes_crimson_hero --out hero.png`. See [Troubleshooting](troubleshooting.md#lint-finds-off-palette-colors-in-a-fresh-draft).

### What does "zero-boiling" animation mean?

"Boiling" is the flicker you get when every frame of an animation is generated separately and faces, colors and outlines drift from frame to frame. Mode 8 instead generates (or you paint) one master sprite and moves its pixels with a rig, so every frame reuses the master's exact pixels. See [Animation](../guides/animation.md) and [Drafts, Rigs and Parts](../concepts/drafts-rigs-and-parts.md).

### Can I bring in art I already have?

Yes. `mode8 import` takes a PNG sprite sheet or strip, a directory of frame PNGs, or an `.ase` / `.aseprite` file and turns it into a project asset, extracting a project palette when you do not name one. See [Importing Art](../guides/importing-art.md) and [Aseprite](../guides/aseprite.md).

### Which game engines can I export to?

Godot 4 (SpriteFrames, scenes with hitboxes, lighting maps), PixiJS, Phaser 3, LÖVE, plain CSS, palette-indexed PNGs, and Unity (experimental), plus a generic TexturePacker-style atlas and a GIF preview. See [Engine Formats](engine-formats.md) and [Exporting to Game Engines](../guides/exporting-to-engines.md).

## Projects, agents and Studio

### Can a human and an agent edit the same project at the same time?

Yes, that is what projects are for. Every edit from Studio, the CLI or an agent goes through the same journal, records who made it (`human`, `agent` or `cli`) and can be undone. Writes that pass `expected_sha256` are refused with a `ConflictError` if the file changed in the meantime, so nobody overwrites anyone by accident. Studio watches the files and updates live. See [Humans and Agents](../concepts/humans-and-agents.md).

### How do I undo something an agent did?

Press undo in Studio, call `mode8_project_undo`, or use `Mode8Project.undo` in Python. Undo reverts the most recent operation on the asset, whoever made it, and can itself be redone. `mode8_project_history` and Studio's history show who did what. See [Layers and History](../concepts/layers-and-history.md).

### Why does an asset say `"stale": true`?

Its animation frames were rendered from a different master, rig or parts map than the current ones. Re-run the rig (Studio, or `mode8 anim`) to bring them up to date.

### Do my animations keep their frame rates when I export them?

Yes. `mode8 anim` writes a timing sidecar, `<prefix>.anim.json`, next to the frames, and `mode8 export` and `mode8 import` of that folder read it, so an `attack` at 10 fps stays at 10 fps. See [Engine Formats](engine-formats.md#animation-timing).

### Is Studio safe to run on my network?

By default Studio listens on `127.0.0.1` only, refuses requests whose Host or Origin is not local, and requires a fresh session token that it prints at startup. Binding to another address with `--host` prints a warning on stderr, and `--allow-host` accepts extra Host names (such as a LAN hostname). Anyone who can reach it and has the token can edit the project, so only open it to networks you trust. See [Studio HTTP API](studio-http-api.md#connecting).

### How do I connect Mode 8 to Claude Code or another agent?

Install the extra (`pip install "mode8[mcp]"`) and register `mode8 mcp` as a stdio MCP server in your client. [Agents and MCP](../guides/agents-and-mcp.md) has the walkthrough, and [MCP Tools](mcp-tools.md) lists every tool.

## Versions and upgrades

### Will upgrading Mode 8 break my scripts?

Patch and minor releases fix bugs and add things. When output quality or a clear interface needs a breaking change, the CHANGELOG lists it under *Breaking changes* as `old -> new`, and a retired CLI flag answers with a usage error that names its replacement. Read that section before upgrading and pin the version you tested. See [Stability and Versioning](stability-and-versioning.md).

### A flag from an old tutorial does not exist. What happened?

Mode 8 1.0.0 renamed many 0.x names, without aliases, so every concept has one name on every surface: `--project` is now `--project-root`, for example. After 1.0 the report format moved to `--json` / `--human` (export file formats stay `--formats`) and `lint --min-iou` became `--min-pose-match`; Mode 8 tells you the new name when you use an old one. The [CHANGELOG](https://github.com/danexpo/mode8/blob/main/CHANGELOG.md) lists every rename under *Breaking changes*, and [Stability and Versioning](stability-and-versioning.md#coming-from-10) shows the common ones.

### What license is Mode 8 under?

The Mode 8 toolkit is `AGPL-3.0-only`. `mode8/templates/godot4/` and `mode8/palettes/` are MIT, so you can drop the Godot templates and the bundled palettes into any game. Mode 8 claims no copyright or license restrictions over the art you generate with it. The README's *License* section has the details, and Studio reports its license and source URL at `GET /source`.

## See also

- [Troubleshooting](troubleshooting.md) for specific error messages.
- [Glossary](glossary.md) for the terms used across the manual.
