---
title: Troubleshooting
summary: Real Mode 8 error messages, what they mean and how to fix them, grouped by where you meet them.
order: 110
---

# Troubleshooting

Something went wrong and Mode 8 printed a JSON error at you. Good news: that error is structured, so it tells you exactly what kind of problem you have. This page collects the messages you are most likely to see, each one copied from a real run, with the fix. Long outputs are trimmed with `...`.

## Read the error first

Every failure has the same shape, and three things in it do most of the diagnosis:

```json
{"ok": false, "error": {"type": "NotFoundError", "msg": "sprite not found: missing.png", "path": "missing.png"}}
```

1. **The exit code.** `2` means your input is wrong and nothing ran, `3` means a runtime or backend problem, and `1` is not an error at all: the command worked and a check failed.
2. **`error.type`.** It names the class of problem. The table on [Output Envelope and Exit Codes](output-envelope.md#error-types) lists them all.
3. **The extras.** `param`, `path`, `asset` or `layer_id` point at the culprit.

Check the exit code with `echo $?` right after the command.

## Backends and installation

### `mode8 mcp` or `mode8 studio` needs optional dependencies

The core install has no MCP SDK and no web server. Without them, both commands fail with exit `3` and the install hint:

```bash
$ mode8 mcp
{"ok": false, "error": {"type": "RuntimeError", "msg": "The Mode 8 MCP server requires the MCP Python SDK. Install it with: pip install \"mode8[mcp]\" (from a source checkout: pip install -e \".[mcp]\") (import error: ...)"}}
$ mode8 studio my-game
{"ok": false, "error": {"type": "RuntimeError", "msg": "mode8 studio needs optional dependencies: pip install \"mode8[studio]\" (from a source checkout: pip install -e \".[studio]\") (...)"}}
```

**Fix:** install the extra the message names, `pip install "mode8[mcp]"` or `pip install "mode8[studio]"` (or `"mode8[all]"` for both). In a source checkout, use the `pip install -e ".[mcp]"` form it shows. See [Installation](../getting-started/install.md).

### `mode8 doctor` exits 1

`doctor` checks your ComfyUI backend. When ComfyUI is not running, the report itself is fine (`"ok": true`) but the check fails:

```bash
$ mode8 doctor
{"ok": true, "pass": false, "reachable": false, "comfy_url": "http://127.0.0.1:8188", "presets": {"kleinedit": false, "style": false}, "missing_nodes": {}, "missing_models": [], "hints": ["Start ComfyUI (e.g. `python main.py --listen 127.0.0.1 --port 8188`) or point Mode 8 at it with --comfy-url / COMFY_URL / mode8.toml comfy_url (tried http://127.0.0.1:8188)."], "failure": {"type": "URLError", "msg": "<urlopen error [Errno 111] Connection refused>"}}
```

**Fix:** follow `hints`. Start ComfyUI, or point Mode 8 at the right server; see [Which ComfyUI URL is used](#which-comfyui-url-is-used). When ComfyUI is up but `missing_models` or `missing_nodes` is not empty, see [ComfyUI Setup](../getting-started/comfyui-setup.md) and `mode8 setup`.

> [!TIP]
> No GPU? You do not need ComfyUI for most of Mode 8. `draft`, `tile`, `anim`, `export`, `recolor`, `fx`, `ui`, `font`, `import`, `lint`, `verify`, `layers` and `init --template` all run on the CPU. See [Quickstart (offline)](../getting-started/quickstart-offline.md).

### `mode8 gen` says "ComfyUI not reachable"

```bash
$ mode8 gen "a knight" --out g.png --draft hero.png --json
{"ok": false, "error": {"type": "BackendError", "msg": "ComfyUI not reachable at http://127.0.0.1:8188 (no answer). Start ComfyUI (`python main.py --listen 127.0.0.1 --port 8188`), or point Mode 8 at it with --comfy-url / COMFY_URL / mode8.toml comfy_url; `mode8 doctor` checks the setup.", "hint": "Start ComfyUI (`python main.py --listen 127.0.0.1 --port 8188`), or point Mode 8 at it with --comfy-url / COMFY_URL / mode8.toml comfy_url; `mode8 doctor` checks the setup.", "start_command": "python main.py --listen 127.0.0.1 --port 8188"}}
```

Exit `3`: a backend problem, not a problem with your command. **Fix:** start ComfyUI with `start_command` (or point Mode 8 at it), check it with `mode8 doctor`, then run the same command again.

When ComfyUI stops answering *during* a run (a GPU memory fault stops the server, for example), `gen` waits `--backend-wait` seconds (default 30) for it to come back and retries the candidate once. Candidates that already finished are kept: the run still writes the best one and lists the failure under `warnings` and `failed_candidates`. Only when no candidate finished is it a `BackendError`; its `hint` says what to check, and `log_path` points at the ComfyUI log when `MODE8_COMFY_LOG` is set.

### Which ComfyUI URL is used

`gen`, `inpaint`, `cast`, `doctor` and Studio all pick the ComfyUI server the same way; the first match wins:

1. the `--comfy-url` flag (MCP: `comfy_url`),
2. the `COMFY_URL` environment variable,
3. `comfy_url` in the nearest `mode8.toml` at or above the current directory,
4. `http://127.0.0.1:8188`.

The report's `comfy_url` shows the one it used. Inside a project whose `mode8.toml` says `comfy_url = "http://127.0.0.1:9999"`:

```bash
$ mode8 doctor
{"ok": true, "pass": false, "reachable": false, "comfy_url": "http://127.0.0.1:9999", ...}
$ COMFY_URL=http://127.0.0.1:9998 mode8 doctor --comfy-url http://127.0.0.1:9997
{"ok": true, "pass": false, "reachable": false, "comfy_url": "http://127.0.0.1:9997", ...}
```

### `mode8 gen` asks for a draft

`gen` validates its inputs before it talks to ComfyUI, so this error appears even with no backend running:

```bash
$ mode8 gen "a knight" --out g.png --json
{"ok": false, "error": {"type": "InputError", "msg": "--preset kleinedit repaints a pose draft: pass --draft PNG, or draw from the prompt alone with --preset style (or an --art-type such as icon or scene)", "param": "draft", "hint": "make one: mode8 draft knight_right --out drafts/hero.png"}}
```

**Fix:** the default preset, `kleinedit`, repaints a 1x pose draft, so make one first with `mode8 draft` and pass `--draft`; or draw from the prompt alone with `--preset style` / an `--art-type`. A palette is optional: without `--palette` (and outside a project) `gen` clusters an auto palette of the art type's size. See [Generating Sprites](../guides/generating-sprites.md).

## Command-line mistakes

### "invalid choice" or "unrecognized arguments"

A command line argparse cannot parse is a `UsageError`, exit `2`. Nothing ran. The JSON carries the usage line, and the human message is also printed on stderr:

```bash
$ mode8 draft knight --out hero.png
{"ok": false, "error": {"type": "UsageError", "msg": "argument archetype: invalid choice: 'knight' (choose from 'humanoid_right', 'humanoid_left', ..., 'knight_right', 'knight_left', ...)", "usage": "usage: mode8 draft [-h] [--palette PALETTE] [--size SIZE] --out OUT\n ..."}}
$ mode8 draft knight_right --out hero.png --colour red
{"ok": false, "error": {"type": "UsageError", "msg": "unrecognized arguments: --colour red", "usage": "usage: mode8 draft [-h] [--palette PALETTE] [--size SIZE] --out OUT\n ..."}}
```

`error.usage` is always the usage of the command you ran, here `mode8 draft`. **Fix:** pick a value from the list in `msg`, or check the flag on the [CLI Reference](cli.md). `mode8 <command> --help` shows the same options.

### A file "not found"

Every input path is checked before the command runs:

```bash
$ mode8 lint missing.png
{"ok": false, "error": {"type": "NotFoundError", "msg": "sprite not found: missing.png", "path": "missing.png"}}
$ mode8 export walk/ --out-dir out
{"ok": false, "error": {"type": "NotFoundError", "msg": "input not found: walk/ (no such file or folder, and no walk/*.png)", "path": "walk/", "param": "inputs"}}
```

`export` accepts a directory, a glob, a file prefix or explicit PNGs, so its message says what it tried.

**Fix:** check `error.path`. Relative paths are relative to the directory you run `mode8` from.

### "no PNG frames found"

The folder exists but holds no PNG frames:

```bash
$ mode8 export empty/ --out-dir out
{"ok": false, "error": {"type": "InputError", "msg": "no PNG frames found for 'empty/'", "param": "inputs"}}
```

**Fix:** point it at a directory that holds your frame PNGs (for example the `--out-dir` of `mode8 anim`), or list the files.

### "palette ... not found as a file or bundled palette"

```bash
$ mode8 draft knight_right --out hero.png --palette crimson
{"ok": false, "error": {"type": "InputError", "msg": "palette 'crimson' not found as a file or bundled palette; available: cozy_pastel_rpg, cutscene_painterly_48, cyberpunk_neon, gameboy_dmg, ..., nes_crimson_hero, ...", "param": "palette"}}
```

**Fix:** use one of the names in `msg` (here `nes_crimson_hero`) or a path to a `.gpl`, `.hex` or `.txt` palette file. All bundled names are on [Bundled Palettes](bundled-palettes.md).

### "--out must end in .png"

Outputs with a fixed format are checked up front:

```bash
$ mode8 draft knight_right --out hero.jpg
{"ok": false, "error": {"type": "InputError", "msg": "--out must end in .png: hero.jpg", "path": "hero.jpg"}}
```

**Fix:** use the extension the message asks for.

### A value must be "within 1..N"

Sizes, frame rates, counts and scales have documented caps:

```bash
$ mode8 draft knight_right --out big.png --size 2000x2000
{"ok": false, "error": {"type": "InputError", "msg": "size sides must be within 1..1024, got 2000x2000", "param": "size"}}
$ mode8 export hero.png --out-dir out --fps 120
{"ok": false, "error": {"type": "InputError", "msg": "fps must be within 1..60, got 120", "param": "fps"}}
```

**Fix:** stay inside the range; `error.param` tells you which option to change. Every cap is on [Limits](limits.md).

### "unknown export format(s)"

```bash
$ mode8 export hero.png --out-dir out --formats atlas,spine
{"ok": false, "error": {"type": "InputError", "msg": "unknown export format(s) spine; choose from atlas, godot, gif, godot_scene, normal, emission, pixi, phaser, love2d, css, indexed, unity", "param": "formats"}}
```

**Fix:** use the formats listed in `msg`. What each one writes is on [Engine Formats](engine-formats.md).

### A command needs one of two options

Some commands accept alternatives and need at least one of them:

```bash
$ mode8 anim hero.png --out-dir frames
{"ok": false, "error": {"type": "InputError", "msg": "specify either --rig <name> or --rig-file <path.json>"}}
$ mode8 verify
{"ok": false, "error": {"type": "InputError", "msg": "specify --assets-dir DIR and/or --godot-project + --probe-scene"}}
$ mode8 tile hud_portrait --out p.png
{"ok": false, "error": {"type": "InputError", "msg": "hud_portrait requires a source sprite (--source master.png)", "param": "source"}}
```

**Fix:** add the option the message names, for example `mode8 anim hero.png --rig humanoid --out-dir frames`.

### `mode8 verify` finds nothing to check

`verify --assets-dir` walks the folder and its subfolders. A run that would check nothing is an error rather than a pass:

```bash
$ mode8 verify --assets-dir empty
{"ok": false, "error": {"type": "InputError", "msg": "nothing to verify: no PNG found under empty; point assets_dir at the folder holding the exported sprites (e.g. <project>/assets)", "param": "assets_dir", "path": "empty"}}
$ mode8 verify --assets-dir frames --check-anim
{"ok": false, "error": {"type": "InputError", "msg": "check_anim found no animation to compare under frames (an animation is a folder of 2+ PNG frames, e.g. assets/<name>/frames): pass include_root (--include-root) to check its 9 loose PNGs as one animation, or point assets_dir at the folder that holds the frame folders", "param": "include_root", "path": "frames"}}
```

**Fix:** point `--assets-dir` at the folder with your sprites. `--check-anim` compares the frames of each subfolder; for frames that sit directly in `--assets-dir` (like the output of `mode8 anim --out-dir frames`), add `--include-root`.

## Lint and checks

### Lint finds off-palette colors in a fresh draft

`mode8 draft` without `--palette` colors the pose with a neutral default ramp, so linting it against a palette reports off-palette colors. That is exit `1` (a failed check), not an error:

```bash
$ mode8 draft knight_right --out hero.png
{"ok": true, "out": "hero.png", "archetype": "knight_right", "size": [32, 36]}
$ mode8 lint hero.png --palette nes_crimson_hero
{"ok": true, "file": "hero.png", "size": [32, 36], "pass": false, "errors": [{"rule": "palette", "msg": "3 off-palette colors (#c82010, #f8b820, #fcdcc4), 325 px: (10,1) (8,2) (9,2) ... (+315 more)", "pixels": [[10, 1], [8, 2], ...]}], ...}
```

**Fix:** make the draft with the palette you lint against:

```bash
$ mode8 draft knight_right --palette nes_crimson_hero --out hero.png
{"ok": true, "out": "hero.png", "archetype": "knight_right", "size": [32, 36]}
$ mode8 lint hero.png --palette nes_crimson_hero
{"ok": true, "file": "hero.png", "size": [32, 36], "pass": true, "errors": [], "warnings": [], "metrics": {"opaque_pixels": 365, "colors": 4, "components": 1}}
```

For real art, `errors[].pixels` lists every offending pixel, and `mode8 lint --fix` can snap colors onto the palette. Note that `--fix` rewrites the sprite in place unless you pass `--out`. See [Quality Checks](../guides/quality-checks.md).

### `--quality-strict` exits 1 although lint passes

`--quality` adds advisory checks (orphan pixels, jaggies, ramp harmony) that never change the exit code. `--quality-strict` makes their warnings fail the command:

```bash
$ mode8 lint hero.png --palette nes_crimson_hero --quality-strict
{"ok": true, "file": "hero.png", "size": [32, 36], "pass": true, "errors": [], ..., "quality": {"pass": false, "score": 8.421, ...}}
```

The top-level `pass` is `true` (the hard lint rules passed) while `quality.pass` is `false`, and the exit code is `1`. **Fix:** read `quality.issues`, or drop `-strict` if the quality checks are only advice for you.

### `verify --check-anim` lists `skipped_checks`

That is expected, not a failure. Each animation is checked with its own anchor rule: grounded animations (idle, walk, attack, ...) must keep their feet on the `idle` foot line, while airborne ones (`jump`, `fall`, `hurt`, `hit`, `knockback`) leave the ground on purpose and are only checked for horizontal drift. Each frame reports its `anchor`, and the checks left out are listed:

```bash
$ mode8 verify --assets-dir frames --check-anim --include-root
{"ok": true, "assets_checked": 9, ..., "animations": {".": {..., "skipped_checks": [{"frame": "hero_hurt", "animation": "hero_hurt", "checks": ["foot_drift", "bbox_height"], "reason": "'hero_hurt' leaves the ground on purpose; only horizontal drift is checked"}, ...], "pass": true}}, "animation_pass": true, "pass": true}
```

Frames dropped by `--exclude` are listed in `excluded`. See [Animation](../guides/animation.md).

## Projects

### `mode8 init`: "already exists and differs"

`init` never rewrites an existing config. Asking for different settings in an existing project is an `InputError` with a `conflicts` map:

```bash
$ mode8 init my-game --default-palette gameboy_dmg
{"ok": false, "error": {"type": "InputError", "msg": ".../my-game/mode8.toml already exists and differs from --default-palette 'gameboy_dmg' (mode8.toml default_palette = 'nes_crimson_hero'); init never rewrites an existing config -- edit mode8.toml instead", "path": ".../my-game/mode8.toml", "conflicts": {"--default-palette": {"key": "default_palette", "given": "gameboy_dmg", "config": "nes_crimson_hero"}}}}
```

**Fix:** edit `mode8.toml` (here `default_palette`), or run `init` without the flag. Keys are on [Project Format](project-format.md).

### "asset already exists"

Importing or creating an asset under a name that is taken is an `AssetExistsError`, exit `2`:

```bash
$ mode8 import hero.png --project-root my-game --name hero
{"ok": false, "error": {"type": "AssetExistsError", "msg": "asset already exists: hero", "asset": "hero", "path": "assets/hero"}}
```

The same error comes from `mode8_import` and `mode8_project_create_asset` (MCP) and, as a 409, from Studio's `POST /api/assets`. Import and create never overwrite an asset. **Fix:** choose another `--name`, or edit the existing asset instead.

### `mode8 layers`: "has no layers" or "unknown layer id"

```bash
$ mode8 layers delete --project-root my-game --asset hero --layer-id base
{"ok": false, "error": {"type": "NotFoundError", "msg": "asset 'hero' has no layers", "asset": "hero"}}
```

The asset is still flat. `mode8 layers add` (or Studio, or `mode8_project_edit_layers` with `init`) turns it into a stack. When the asset has layers, a wrong id lists the real ones in `msg`. Run `mode8 layers list --project-root my-game --asset hero` to see them. See [Layers and History](../concepts/layers-and-history.md).

`layers list` only reads, so it refuses the flags of the editing subcommands:

```bash
$ mode8 layers list --project-root my-game --asset hero --actor agent
{"ok": false, "error": {"type": "InputError", "msg": "mode8 layers list does not take --actor (it only reads the layer stack; the flag applies to the editing subcommands)", "param": "actor"}}
```

### ConflictError

The message reads "conflict on ...: expected sha256 ..., found ...". You passed `--expected-sha256` (or `expected_sha256`) and the file changed since you read it, usually because someone edited it in Studio:

```bash
$ mode8 layers add --project-root my-game --asset hero --expected-sha256 0000
{"ok": false, "error": {"type": "ConflictError", "msg": "conflict on assets/hero/master.png: expected sha256 0000, found 75e411f3...", "conflict": true, "path": "assets/hero/master.png", "expected_sha256": "0000", "actual_sha256": "75e411f3..."}}
```

Exit `3`, and nothing was written. **Fix:** read the asset again (`mode8 layers list` shows `master_sha256`), redo your edit on the new pixels, and write with the new hash. Dropping `expected_sha256` to force the write would throw away the other person's work. See [Humans and Agents](../concepts/humans-and-agents.md).

### The project was made by a newer Mode 8

```bash
$ mode8 layers list --project-root my-game --asset hero
{"ok": false, "error": {"type": "ProjectVersionError", "msg": "project format version 2 in .../my-game/mode8.toml is newer than this Mode 8 supports (version 1); upgrade Mode 8 to open this project", "path": ".../my-game/mode8.toml", "project_version": 2, "supported_version": 1}}
```

Exit `3` (Studio: 409). **Fix:** upgrade Mode 8. Do not lower `version` in `mode8.toml` by hand: an older Mode 8 cannot know what the newer format changed. See [Stability and Versioning](stability-and-versioning.md#project-format-versions).

### "asset not found"

```bash
$ mode8 layers list --project-root my-game --asset ghost
{"ok": false, "error": {"type": "NotFoundError", "msg": "asset not found: ghost", "asset": "ghost"}}
```

**Fix:** check the name against the directories in `assets/`, or list assets with `mode8_project_info` (MCP) or `GET /api/assets` (Studio).

## Agents and MCP

MCP tools return the same envelope plus a `"tool"` key. Arguments are validated against each tool's input schema before the tool runs:

```json
{"ok": false, "tool": "mode8_draft", "error": {"type": "InputError", "msg": "mode8_draft got unknown argument(s) colour; accepted: archetype, out, palette, size", "param": "colour"}}
{"ok": false, "tool": "mode8_draft", "error": {"type": "InputError", "msg": "mode8_draft: archetype must be one of 'humanoid_right', 'humanoid_left', ..., got 'knight'", "param": "archetype"}}
{"ok": false, "tool": "mode8_export", "error": {"type": "InputError", "msg": "mode8_export: fps must be <= 60, got 120", "param": "fps"}}
```

**Fix:** correct the argument named in `error.param`. Parameter names, enums and ranges are on [MCP Tools](mcp-tools.md).

### UnknownToolError

```json
{"ok": false, "tool": "mode8_nope", "error": {"type": "UnknownToolError", "msg": "unknown tool 'mode8_nope'; available: mode8_draft, mode8_gen, mode8_anim, ..."}}
```

**Fix:** use a name from `msg`. Tool names start with `mode8_`.

### LayeredAssetError

Replacing the whole master of an asset that has a layer stack would silently drop the layers, so Mode 8 refuses:

```json
{"ok": false, "tool": "mode8_project_save_master", "error": {"type": "LayeredAssetError", "msg": "asset 'hero' has 2 layers; edit a layer or pass on_layers='flatten'", "layered": true, "asset": "hero", "layer_count": 2, "hint": "this asset has a layer stack: pass on_layers='flatten' to mode8_project_save_master to replace the master and drop the layers (one undo restores them), or edit a single layer with mode8_project_save_layer"}}
```

**Fix:** paint one layer with `mode8_project_save_layer`. Pass `on_layers="flatten"` only when you really mean to drop the stack; one undo restores it.

### NothingToUndoError / NothingToRedoError

```json
{"ok": false, "tool": "mode8_project_redo", "error": {"type": "NothingToRedoError", "msg": "nothing to redo for asset 'hero'", "asset": "hero", "can_undo": true, "can_redo": false}}
```

**Fix:** check `can_undo` / `can_redo` before calling undo or redo. `mode8_project_get_asset`, `mode8_project_history`, every undo / redo result and the error itself report them.

## Studio

### The port is busy

`mode8 studio` binds its port before it prints anything, so a busy port is just the error envelope, exit `3`:

```bash
$ mode8 studio my-game --port 18431 --no-browser
{"ok": false, "error": {"type": "OSError", "msg": "[Errno 98] Address already in use"}}
$ mode8 studio my-game --port 70000 --no-browser
{"ok": false, "error": {"type": "InputError", "msg": "port must be within 1..65535, got 70000", "param": "port"}}
```

**Fix:** stop the other Studio (or whatever holds the port) or pick another `--port`. The default is `8420`.

### HTTP 401 or 403

```json
{"ok": false, "error": {"type": "AuthError", "msg": "missing or invalid session token"}}
{"ok": false, "error": {"type": "ForbiddenError", "msg": "forbidden host (mode8 studio only answers on localhost)"}}
```

A 401 means the request had no valid token. Each Studio start prints a fresh `token` in its ready document; send it as the `X-Mode8-Token` header (or open the printed `url`, which sets a cookie). A 403 means the request's Host or Origin is not local: Studio only answers on localhost unless you allow a host with `--allow-host`. See [Studio HTTP API](studio-http-api.md#connecting).

### HTTP 400 with an unknown field or invalid JSON

```json
{"ok": false, "error": {"type": "InputError", "msg": "request body has unknown field(s) 'bogus'; accepted: actor", "fields": ["bogus"]}}
{"ok": false, "error": {"type": "InputError", "msg": "invalid JSON body: 'Expecting property name enclosed in double quotes: line 1 column 2 (char 1)'"}}
```

Unknown fields are refused, never ignored, so a typo like `expected_hash` cannot silently skip a conflict check. **Fix:** use the field names listed for the route on [Studio HTTP API](studio-http-api.md).

### HTTP 413 or 415

```json
{"ok": false, "error": {"type": "PayloadTooLargeError", "msg": "request body exceeds 2097152 bytes", "limit": 2097152}}
{"ok": false, "error": {"type": "UnsupportedMediaTypeError", "msg": "request body must be application/json, got Content-Type 'text/plain'"}}
```

**Fix:** send JSON with `Content-Type: application/json`, and keep bodies under the cap (2 MiB, or 96 MiB on the image routes; see [Limits](limits.md)).

### PaletteInUseError

```json
{"ok": false, "error": {"type": "PaletteInUseError", "msg": "palette 'hero' is still used by hero; send {\"force\": true} to delete anyway", "used_by": ["hero"]}}
```

A 409: an asset (or the project's `default_palette`) still uses the palette. **Fix:** move those assets to another palette first, or send `{"force": true}` if you really want it gone.

## Still stuck?

- `mode8 schema` prints every command, flag, tool, route and limit of your installed version. If something on this page disagrees with it, the schema wins.
- `mode8 <command> --help` lists a command's options.
- The [FAQ](faq.md) answers the common "why does Mode 8 do that?" questions.
- Report bugs at [github.com/danexpo/mode8/issues](https://github.com/danexpo/mode8/issues), with the command, the full JSON output and `mode8 --version`.

## See also

- [Output Envelope and Exit Codes](output-envelope.md) for every error type and exit code.
- [Limits](limits.md) for the caps behind "within 1..N" errors.
- [Agents and MCP](../guides/agents-and-mcp.md) for how an agent should react to each outcome.
