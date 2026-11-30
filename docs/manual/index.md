---
title: Mode 8 Manual
summary: Install Mode 8, make your first game art in two minutes, then find the page for the task in front of you.
order: 0
---

# Mode 8 Manual

Mode 8 makes the 2D pixel art of a game and keeps it consistent: sprites, animation, terrain, UI, fonts and effects, locked to one palette and exported straight into Godot, Unity, PixiJS, Phaser or LÖVE. It is a command-line tool, a pixel editor in your browser (the Studio) and an MCP server for coding agents, and all three work on the same files. Everything except AI generation runs on a laptop with no GPU.

## Install

You need Python 3.11 or newer.

```bash norun=install
git clone https://github.com/danexpo/mode8.git
cd mode8
python3 -m venv .venv
. .venv/bin/activate
pip install -e ".[all]"
```

[Install Mode 8](start/install.md) covers Windows, the optional extras and updating.

## Your first result

Create a starter game. It takes a few seconds, needs no GPU, and gives you a palette-locked hero, enemy, tiles, props, a UI kit, a font and a Godot 4 project that runs:

```bash
$ mode8 init my-game --template platformer
✓ Created the platformer starter in my-game/
  19 assets · palette nes_master_gothic · lint 19/19 passed
  hero, slime, ground, wall, window, pillar, ledge, stairs, door, torch, +4 more + 5 UI pieces
  UI kit → my-game/godot/art/ui/ · font → my-game/godot/art/font/
  Godot project → my-game/godot/ (runs main.tscn)

Next:
  cd my-game
  godot -e --path godot
  mode8 studio .
  mode8 export assets/hero/frames --out-dir godot/art/hero --name hero --formats godot,godot_scene --animations assets/hero/master.m8.json
```

![The platformer starter running in Godot 4: the knight on castle ground with stairs, torches, a slime and the HUD](images/start/platformer-godot.png "The platformer starter, as Godot 4 runs it")

Open `my-game/godot` in Godot 4 and press <kbd>F5</kbd>, or paint on the hero in the Studio with `mode8 studio my-game`. The [quickstart](start/quickstart.md) walks through what you just made and how to change it.

## Find your task

| I want to | Go to |
|---|---|
| Try it without a GPU, start from a genre template, set up the local AI | [Start](start/quickstart.md): [quickstart](start/quickstart.md), [starters](start/starters.md), [set up local AI](start/ai-setup.md), [your first character](start/first-character.md), [projects](start/projects.md) |
| Make sprites, animation, terrain, UI, fonts, effects or palette swaps | [Make](make/sprites.md): [sprites](make/sprites.md), [animation](make/animation.md), [terrain and props](make/terrain.md), [UI and fonts](make/ui-and-fonts.md), [effects](make/effects.md), [palettes](make/palettes.md), [the Studio](make/studio.md), [bring in your art](make/importing.md) |
| Put the art in a game and check it | [Ship](ship/exporting.md): [exporting](ship/exporting.md), [Godot](ship/godot.md), [Unity](ship/unity.md), [PixiJS](ship/pixijs.md), [Phaser](ship/phaser.md), [LÖVE](ship/love2d.md), [other formats](ship/other-formats.md), [lighting](ship/lighting.md), [checks](ship/checks.md) |
| Let Claude Code or another agent drive it | [Work with agents](agents/mcp.md): [MCP server](agents/mcp.md), [skill and scripts](agents/skill.md), [co-editing](agents/co-editing.md) |
| Look up a flag, a report key or an error | [Reference](reference/cli.md): [CLI](reference/cli.md), [MCP tools](reference/mcp-tools.md), [troubleshooting](reference/troubleshooting.md), [FAQ](reference/faq.md), [glossary](reference/glossary.md) |

## How Mode 8 works

Mode 8 never asks a model to invent a sprite from nothing, and it never redraws a frame it already approved.

1. **Draft.** A small shaded blockout fixes the pose, the facing and the size. Mode 8 draws one for 20 archetypes, or turns your own concept into one.
2. **Generate.** A local model repaints the draft as finished pixel art. Mode 8 snaps it to a real pixel grid and your palette, checks it against measured quality rules and keeps the best of several candidates. This is the one step that needs a GPU.
3. **Animate.** The approved sprite becomes the master. Walk, attack and idle frames move its pixels rather than repainting them, so faces and colors never flicker from frame to frame.
4. **Ship.** One command packs the frames into an atlas and writes the engine's own resources: Godot `SpriteFrames` and scenes, Unity, PixiJS, Phaser and LÖVE data, preview GIFs.

Tiles, autotiles, props, UI kits, the font, effects, palette swaps and lighting maps are drawn by code: they run on the CPU and give the same pixels every time.

Every command prints a short summary on a terminal and one JSON report when a program reads it, with a stable exit code: `0` done, `1` a check failed, `2` your input is wrong, `3` something outside Mode 8 failed. That is what makes it easy to script and safe for agents.
