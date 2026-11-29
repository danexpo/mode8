---
title: Starter Templates
summary: Scaffold a ready-made platformer, top-down, isometric or sci-fi project with mode8 init --template, all on the CPU.
order: 50
---

# Starter Templates

A blank project is a lonely place. `mode8 init DIR --template NAME` creates a project that is already full of art: a hero with animation frames, tiles, props, a UI kit and a bitmap font, all in one palette and all made by Mode 8's deterministic generators. No ComfyUI, no network, and identical PNGs on every run. Use a starter to learn the tools, to prototype a game before the real art exists, or as a base you replace piece by piece.

## Pick a genre

```bash
$ mode8 init --list-templates
{"ok": true, "templates": ["platformer", "topdown", "isometric", "scifi"], "details": [
  {"template": "platformer", "palette": "nes_master_gothic", "ui_style": "bevel", "description": "Side-scrolling platformer: knight hero with humanoid frames, slime, gothic tiles and pickups.", "assets": [...], "outputs": {"ui_kit": "exports/ui", "font": "exports/font"}},
  ...]}
```

| Template | Palette | UI style | Default size | Assets (besides the UI pieces) |
|---|---|---|---|---|
| `platformer` | `nes_master_gothic` | `bevel` | 32x36 | `hero` (knight draft + 9 humanoid frames), `slime` (draft), tiles `brick`, `platform`, `stairs`, `torch` (2-frame flicker), `chest`, `heart`, `coin` |
| `topdown` | `snes_16bit_overworld` | `rounded` | 32x32 | `hero` (top-down draft + 9 frames), tiles `grass`, `dirt`, `water` (2-frame flow), `cobble`, `tree`, `chest`, `signpost` |
| `isometric` | `isometric_terracotta` | `flat` | 64x64 | `block` and `tower` (isometric drafts), tile `iso_tile` |
| `scifi` | `cyberpunk_neon` | `scifi` | 48x48 | `mech` (mech draft + 9 frames), `starfighter` (draft + 6 vehicle frames), tiles `scifi_panel`, `energy_cell` |

Here are the starter assets of each template (the masters packed into one atlas by `mode8 export`, then enlarged):

| Platformer | Top-down |
|---|---|
| ![Platformer starter: knight hero, slime, brick, platform, stairs, torch, chest, heart and coin](../images/starter-templates/platformer-assets.png) | ![Top-down starter: hero, grass, dirt, water, cobble, tree, chest and signpost](../images/starter-templates/topdown-assets.png) |

| Isometric | Sci-fi |
|---|---|
| ![Isometric starter: terracotta block, tower and floor tile](../images/starter-templates/isometric-assets.png) | ![Sci-fi starter: mech, starfighter, hull panel and energy cell](../images/starter-templates/scifi-assets.png) |

## Create one

```bash
$ mode8 init ./my-game --template platformer
{"ok": true, "project_root": ".../my-game", "template": "platformer", "palette": "nes_master_gothic", "palette_path": ".../my-game/palettes/nes_master_gothic.gpl", "project_palette": "nes_master_gothic", "warnings": [],
 "assets": ["hero", "slime", "brick", "platform", "stairs", "torch", "chest", "heart", "coin", "ui_dialog_box", "ui_panel", "ui_button", "ui_slot_frame", "ui_health_bar"],
 "skipped": [], "reset": [],
 "outputs": {"ui_kit": {"dir": "exports/ui", "written": true, "files": [...]}, "font": {"dir": "exports/font", "written": true, "files": ["exports/font/font.png", "exports/font/font.fnt", "exports/font/font_font.json"]}},
 "pass": true, "lint": {"pass": true, "checked": 14, "failed": []}, "next": [...]}
```

## What every template includes

- **The genre assets** from the table above, each in `assets/<name>/` with a `master.png` and a `master.m8.json` sidecar. Animated ones also have a `frames/` folder, and the animation timing is recorded in the sidecar.
- **Five UI assets**: `ui_dialog_box`, `ui_panel`, `ui_button` (its four states as frames), `ui_slot_frame` and `ui_health_bar` (frame and fill as frames). Each sidecar records the piece under `ui` (kind, style, state, 9-slice margins, content insets and minimum size).
- **The full UI kit** in `exports/ui/`: PNG pieces, a `ui_ui.json` manifest, one Godot `StyleBoxTexture` per piece and a `ui_theme.tres` Godot `Theme`. See [UI kits](../guides/ui-kits.md).
- **The bitmap font** in `exports/font/`: `font.png`, `font.fnt` (AngelCode BMFont) and `font_font.json`. See [bitmap fonts](../guides/bitmap-fonts.md).
- **The palette** copied to `palettes/<palette>.gpl`, and set as the project's `default_palette` in `mode8.toml`.
- **A journal entry per asset**: each one is recorded as a `create_asset` operation, so it shows up in the asset's history like any other edit.

Everything passes lint against the template palette. The report proves it: `"pass": true` and `"lint": {"pass": true, ...}`. The starter art also passes the stricter checks: `mode8 verify --assets-dir my-game/assets --palette my-game/palettes/nes_master_gothic.gpl --check-anim --check-interior-black` passes for every template.

## Placeholders and drafts

Characters and buildings (`hero`, `slime`, `block`, `tower`, `mech`, `starfighter`) keep their pose as `draft.png` next to a placeholder master. The placeholder is good enough to animate, export and play with. When ComfyUI is ready, replace it with a generated master guided by the same draft. The report's `next` list includes a ready-made command, for example:

```text
mode8 gen 'armored knight hero with plumed great helm, kite shield and sword, side view facing right' --draft .../assets/hero/draft.png --palette .../palettes/nes_master_gothic.gpl --size 32x36 --art-type sprite --out .../exports/gen/hero.png --sheet .../exports/gen/hero_sheet.png
```

It writes the candidate to `exports/gen/`, so nothing in `assets/` changes until you decide. To adopt a result, accept it in the Studio's AI pane, or have an agent save it with `mode8_project_save_master` (both are journaled and undoable). See [humans and agents](../concepts/humans-and-agents.md).

## Running it again

Re-running `mode8 init --template` never overwrites your work. Assets that already exist are listed under `skipped`, and the UI kit and font are not rewritten:

```bash
$ mode8 init ./my-game --template platformer
{..., "assets": [], "skipped": ["hero", "slime", "brick", ...], "reset": [], ..., "pass": true, ...}
```

To regenerate the starter assets on purpose, add `--force`. They are then listed under both `assets` and `reset`. Each reset is a journaled write, so the previous pixels stay reachable through undo.

> [!WARNING]
> You can scaffold a template into an existing project, but if the project's `default_palette` differs from the template's palette, Mode 8 keeps your `mode8.toml` and adds a `palette_mismatch` warning to the report: the new assets use the template palette while new work defaults to the project palette. Same-named assets (`hero`, `chest`, ...) are skipped, not merged.

## From an agent

The same scaffolder is the MCP tool `mode8_project_init` with `project_root`, `template`, and optionally `name` and `force`. It returns the same report, including `assets`, `skipped` and `next`.

## See also

- [Offline quickstart](quickstart-offline.md): a tour built on the platformer starter
- [Projects](../concepts/projects.md): what is inside the project folder
- [Generating sprites](../guides/generating-sprites.md): replacing placeholders with `mode8 gen`
- [UI kits](../guides/ui-kits.md) and [bitmap fonts](../guides/bitmap-fonts.md)
