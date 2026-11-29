---
title: UI Kits
summary: Generate palette-locked 9-slice dialog boxes, panels, buttons, slots and health bars with mode8 ui, plus JSON margins and a ready Godot 4 Theme.
order: 90
---

# UI Kits

Menus and HUDs need frames that stretch to any size without blurring or distorting their corners. The standard trick is the *9-slice*: cut a small image into a 3x3 grid, keep the four corners as they are, and stretch or repeat the edges and the middle. `mode8 ui` draws a whole kit of such pieces on your palette (dialog boxes, panels, buttons in every state, inventory slots and a health bar) and writes the slice margins as JSON and as Godot 4 resources. It is deterministic and CPU-only, and it never diffuses a frame.

## Generate a kit

```bash
$ mode8 ui --kinds all --palette nes_master_gothic --style bevel --out-dir exports/ui --sheet exports/ui/ui_sheet.png
{"ok": true, "name": "ui", "out_dir": "exports/ui", "style": "bevel", "kinds": ["dialog_box", "panel", "button", "slot_frame", "health_bar"], "formats": ["png", "json", "godot"], "source": null, "pieces": {"dialog_box": "exports/ui/ui_dialog_box.png", "panel": "exports/ui/ui_panel.png", "button_normal": "exports/ui/ui_button_normal.png", ...}, "piece_meta": {"dialog_box": {"kind": "dialog_box", "style": "bevel", "state": null, "size": [48, 32], "margins": {"left": 8, "top": 8, "right": 8, "bottom": 8}, "content": {"left": 8, "top": 7, "right": 8, "bottom": 7}, "min_size": [16, 16], "tile_edges": true, "image": "ui_dialog_box.png", "stylebox": "ui_dialog_box_stylebox.tres"}, ...}, "files": [...], "lint": {"pass": true, "failed": {}}, "pass": true, "godot": {"theme": "exports/ui/ui_theme.tres", "theme_res_path": "res://assets/ui_theme.tres", ...}, "json": "exports/ui/ui_ui.json", "sheet": {"path": "exports/ui/ui_sheet.png", "size": [1512, 617], "scale": 4, "pieces": 9, "previews": 5}}
```

The `--sheet` contact sheet shows every piece at its native size, then each kind stretched with its 9-slice margins so you can check the corners hold:

![UI kit contact sheet in the bevel style: dialog box, panel, four button states, slot frame and health bar frame and fill, plus 9-slice stretch previews](../images/ui-kits/ui-kit-sheet.png)

### Kinds and pieces

| `--kinds` | Pieces written | Default size |
|---|---|---|
| `dialog_box` | `dialog_box` | 48x32 |
| `panel` | `panel` | 32x32 |
| `button` | `button_normal`, `button_hover`, `button_pressed`, `button_disabled` | 32x16 |
| `slot_frame` | `slot_frame` | 24x24 |
| `health_bar` | `health_bar_frame`, `health_bar_fill` | 48x10 |

`--kinds all` (the default) makes all five. `--size WxH` draws every requested kind at that size instead, up to 1024 per side:

```bash
$ mode8 ui --kinds panel --palette nes_master_gothic --size 64x48 --out-dir exports/big --formats png,json
{"ok": true, "name": "ui", "out_dir": "exports/big", "style": "bevel", "kinds": ["panel"], "formats": ["png", "json"], ..., "files": ["exports/big/ui_panel.png", "exports/big/ui_ui.json"], "lint": {"pass": true, "failed": {}}, "pass": true, "json": "exports/big/ui_ui.json"}
```

### Styles

`--style` picks the look: `bevel` (default), `flat`, `rounded` or `scifi`. Here is the same dialog box on the same palette in all four:

![A dialog box in the bevel, flat, rounded and scifi styles, at 4x](../images/ui-kits/dialog-styles.png)

Styles and palettes combine freely. A sci-fi HUD with only dialog boxes and buttons:

```bash
mode8 ui --kinds dialog_box,button --palette cyberpunk_neon --style scifi --out-dir exports/hud --name hud --sheet exports/hud/hud_sheet.png
```

![The scifi-style HUD sheet on the cyberpunk_neon palette: dialog box and four button states](../images/ui-kits/scifi-hud-sheet.png)

## What gets written

With the default `--formats png,json,godot` and `--name ui`:

| File | What it is |
|---|---|
| `ui_<piece>.png` | One PNG per piece |
| `ui_ui.json` | The manifest: per piece its size, 9-slice `margins`, `content` insets and `min_size` |
| `ui_<piece>_stylebox.tres` | One Godot 4 `StyleBoxTexture` per piece, with texture and content margins set and the edges tiled |
| `ui_theme.tres` | A Godot 4 `Theme` that wires the styleboxes into the built-in controls |

`margins` are how many pixels on each side stay fixed when the piece stretches. `content` is where text or child controls should sit inside the frame. Every piece is linted against the palette; the result is under `lint`, and a failing piece makes the command exit `1`.

## Use it in Godot 4

The theme styles `Panel`, `PanelContainer`, `PopupPanel`, `AcceptDialog`, `Button` (all four states) and `ProgressBar` (the health bar frame as background, the fill as fill). It also defines two type variations of `PanelContainer`: `DialogBox` and `SlotFrame`.

```gdscript
# exports/ui copied to res://assets/ui (or set --godot-res-prefix)
theme = load("res://assets/ui/ui_theme.tres")
$Dialog.theme_type_variation = &"DialogBox"   # a PanelContainer
```

The `.tres` files point at their PNGs by `res://` path, built from `--godot-res-prefix` (default `res://assets`). Pass the folder the kit will really live in, for example `--godot-res-prefix res://assets/ui`, so the paths resolve without editing.

## Re-export a piece you edited

Generated pieces are a starting point. Paint over one in [Studio](studio.md) or any editor, then hand it back with `--source` and its margins (left, top, right, bottom). Name the piece in `--kinds`:

```bash
$ mode8 ui --kinds panel --source exports/ui/ui_panel.png --margins 4,4,4,4 --out-dir exports/ui_edit
{"ok": true, "name": "ui", "out_dir": "exports/ui_edit", "style": null, "kinds": ["panel"], "formats": ["png", "json", "godot"], "source": {"path": "exports/ui/ui_panel.png", "copied": true}, "pieces": {"panel": "exports/ui_edit/ui_panel.png"}, ..., "files": ["exports/ui_edit/ui_panel.png", "exports/ui_edit/ui_panel_stylebox.tres", "exports/ui_edit/ui_panel_ui.json"], "lint": {"pass": true, "failed": {}}, "pass": true, ...}
```

For a single button state, name the piece itself, such as `--kinds button_hover`. Note that the manifest of a re-export is named `<name>_<piece>_ui.json` (here `ui_panel_ui.json`), and no theme is written. A re-export keeps the PNG's own size and look, so `--style` and `--size` are refused:

```bash
$ mode8 ui --kinds panel --source exports/ui/ui_panel.png --margins 4,4,4,4 --style flat --out-dir exports/ui_edit
{"ok": false, "error": {"type": "InputError", "msg": "--style cannot be combined with --source (a re-export keeps the hand-edited PNG's size and look)"}}
```

> [!TIP]
> Every [starter template](../getting-started/starter-templates.md) already includes a full UI kit in `exports/ui/` and one project asset per UI kind, so you can start by editing those.

## See also

- [Bitmap Fonts](bitmap-fonts.md): pixel text to put inside the frames
- [Godot 4 Scenes](godot.md)
- [Palettes](../concepts/palettes.md)
- [CLI Reference](../reference/cli.md)
