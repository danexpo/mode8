---
title: FAQ
summary: Short answers to the questions people ask most about Mode 8, from GPUs to palettes to agents, each with a link to the full story.
order: 120
---

# FAQ

Quick answers, each with a pointer to the page that has the whole story. If a command just failed, [Troubleshooting](troubleshooting.md) is faster.

## Getting started

### Do I need a GPU?

Only for AI generation. `mode8 gen`, `mode8 inpaint` and `mode8 cast` (except `--dry-run`), and the Studio's generate jobs, send work to a local ComfyUI on your GPU. Everything else runs on the CPU with no network: drafts, tiles and autotiles, animation, effects, UI kits, the font, palette swaps, lighting maps, imports, checks, exports, the Studio's editor and the starters. Try the [quickstart](../start/quickstart.md), then [set up local AI](../start/ai-setup.md) when you want to generate.

### Does anything go to a cloud service?

No. Your GPU already paid rent. Generation runs on your own ComfyUI with open-weight models, and nothing else needs the network. `mode8 setup` downloads the model files once.

### How do I see every option of a command?

`mode8 <command> --help`, or the [CLI reference](cli.md). `mode8 list` prints the names flags accept (palettes, archetypes, tile kinds, rigs, templates, art types, effects, materials). Scripts and agents read the same facts as JSON from `mode8 schema --section cli`.

### How do I point Mode 8 at a ComfyUI on another machine?

Pass `--comfy-url`, set `COMFY_URL`, or put `comfy_url` in the project's `mode8.toml`; they win in that order. `mode8 doctor` reports the address it used. See [Troubleshooting](troubleshooting.md#which-comfyui-is-used).

## Output and scripting

### Why do I sometimes get JSON instead of a summary?

On a terminal Mode 8 prints a short summary for people. When its output goes to a pipe or a file, it prints one JSON report for programs. `--human` and `--json` force one or the other. See [Skill and scripts](../agents/skill.md).

### Why did a command exit 1 when it printed `"ok": true`?

`ok` says the command worked; `pass` says whether the check it ran passed. Commands that check something (`lint`, `verify`, `doctor`, `gen` and others) exit `1` when `pass` is `false`. Read the report's `errors`.

### Is the output the same every time?

Everything drawn by code is: the same input and the same Mode 8 version give the same pixels and the same files, so exports diff cleanly in git. Generation depends on the model and the seed; pass `--seed` to repeat a run. A newer version of Mode 8 may draw better pixels from the same command: exact pixels are not part of the [contract](stability-and-versioning.md#what-is-not-part-of-the-contract).

## Art and palettes

### Why start from a draft?

A text prompt alone gives a different facing, scale and silhouette every time. A draft fixes all three before any AI runs, so candidates differ in detail, not in shape, and every sprite of a cast stands the same way. See [Sprites](../make/sprites.md#drafts).

### Can I use my own palette?

Yes. Anywhere a `--palette` is accepted, pass a file instead of a bundled name: a GIMP `.gpl`, or a `.hex` or `.txt` file with one `rrggbb` color per line (the format palette sites export):

```text file=sweetie-16.hex
1a1c2c
5d275d
b13e53
ef7d57
ffcd75
a7f070
38b764
257179
29366f
3b5dc9
41a6f6
73eff7
f4f4f4
94b0c2
566c86
333c57
```

```bash
$ mode8 draft slime --palette sweetie-16.hex --out slime.png
✓ Drafted slime (48x40) → slime.png

Next:
  mode8 gen 'slime, side view' --draft slime.png --out sprites/slime.png   # needs ComfyUI
  mode8 anim slime.png --rig blob --out-dir frames/slime
  mode8 studio .
```

In a project, palettes live in `palettes/`, and `default_palette` in `mode8.toml` names the one every command uses. See [Palettes](../make/palettes.md).

### Why is the outline not black?

Mode 8 adds a 1px outline only where a sprite has none, in the palette's darkest color, so it belongs to the art instead of sitting on top of it. `--outline-black` makes it pure black; `--no-outline-black` adds none.

### My fresh draft fails lint with off-palette colors. Why?

A draft made without `--palette` uses neutral default colors. Make it in the palette you check against. See [Troubleshooting](troubleshooting.md#lint-finds-off-palette-colors-in-a-fresh-draft).

### What does "boiling" mean?

The flicker you get when every frame of an animation is drawn separately, so a face or a color wobbles from frame to frame. Mode 8 animates by moving the approved master's pixels, so its frames do not boil. See [Animation](../make/animation.md).

### Can I bring in art I already have?

Yes. `mode8 import` turns a sprite sheet, a folder of frames or an Aseprite file into a project asset, and `mode8 pixelize` puts any image on a pixel grid and a palette. See [Bring in your art](../make/importing.md).

### Which engines can I export to?

Godot 4 (sprite frames, scenes with gameplay boxes, tile sets, themes, lighting), PixiJS, Phaser 3, LÖVE and Unity (experimental), plus CSS sprites, indexed PNGs, Aseprite files, Tiled tile sets, a plain atlas with JSON and preview GIFs. See [Exporting](../ship/exporting.md).

## Projects, agents and the Studio

### Can a person and an agent edit the same project at the same time?

Yes. Every edit from the Studio, the CLI or an agent goes through the project's journal, records who made it and can be undone. A write that would overwrite a change someone made since you read the file is refused. See [Co-editing](../agents/co-editing.md).

### How do I undo something an agent did?

Press <kbd>Ctrl</kbd>+<kbd>Z</kbd> in the Studio, or call `mode8_project_undo`. Undo reverts the newest change to the asset, whoever made it, and can be redone. See [Co-editing](../agents/co-editing.md#history-and-undo).

### Why does an asset say `"stale": true`?

Its animation frames were made from a different master, rig or part map than the current ones. Run the rig again (in the Studio, or with `mode8 anim`) to bring them up to date.

### Do animations keep their frame rates when I export them?

Yes. `mode8 anim` writes the timing of each animation next to the frames, and `mode8 export` and `mode8 import` read it, so an attack at 10 fps stays at 10 fps. Inside a project the timing lives in the asset's sidecar. See [Exporting](../ship/exporting.md).

### Is the Studio safe to run on my network?

By default it listens on `127.0.0.1` only and needs the secret token in the URL it prints. To reach it from another device you have to ask for that with `--host` and `--allow-host`. Anyone who can reach it with the token can edit the project, so only open it to networks you trust.

### How do I connect Claude Code or another agent?

Register `mode8 mcp` as a stdio MCP server in the client, and give the agent the skill. See [MCP server](../agents/mcp.md) and [Skill and scripts](../agents/skill.md).

## Versions and license

### Will updating Mode 8 break my scripts?

Releases fix and add. When a change would break something, the CHANGELOG lists it under *Breaking changes* with the replacement, and a renamed flag answers with its new name instead of failing silently. See [Stability and versioning](stability-and-versioning.md).

### A flag from an old tutorial does not exist. What happened?

It was renamed before the first release, so every idea has one name on every surface. Mode 8 tells you the new name when you use the old one. See [Coming from pre-release builds](stability-and-versioning.md#coming-from-pre-release-builds).

### What license is Mode 8 under?

The toolkit is `AGPL-3.0-only`. The Godot templates and the bundled palettes are MIT, so you can ship them in any game. Mode 8 claims nothing over the art you make with it.

## See also

- [Troubleshooting](troubleshooting.md) for specific error messages.
- [Glossary](glossary.md) for the words this manual uses.
