---
title: Stability and Versioning
summary: What Mode 8's contract covers, what is experimental, and how versions, breaking changes and deprecations work.
order: 100
---

# Stability and Versioning

Mode 8 1.0.0 defined its public surface as a contract that tests pin. The release after it revised parts of that surface on purpose, because the quality of the art and the clarity of the interface came first (see [Coming from 1.0](#coming-from-10)). This page spells out what the contract covers, what it does not, and how changes are rolled out.

## The short version

- Patch releases fix bugs; minor releases add. A **breaking change** is made only when output quality or a clear interface needs it, and the CHANGELOG lists every one under *Breaking changes* as `old -> new`.
- **A retired CLI flag still answers**: using it is a usage error whose `suggestions` and `hint` name the replacement (`--format` points at `--json` / `--human`, `--min-iou` at `--min-pose-match`).
- **Never changed without a new major version**: the error envelope, the exit codes, and one name per concept (a CLI flag is the kebab-case of its MCP parameter).
- Two things are **experimental** and may change in any release: the `unity` export format and the quality `score`.
- The machine-readable truth is `mode8 schema`; the reference pages in this section are generated from it.

## What the contract covers

Everything below is the public contract: tests pin it, and every change to it is announced in the CHANGELOG.

| Surface | What is stable |
|---|---|
| CLI | Subcommand names, flag names, their types, defaults and choices; the one-JSON-object-on-stdout rule; the success and error document shapes; exit codes. See [CLI Reference](cli.md). |
| Errors | The envelope `{"ok": false, "error": {"type", "msg", ...}}`, the error type names and their documented extras, on every surface. See [Output Envelope and Exit Codes](output-envelope.md). |
| MCP | Tool names, parameter names, types, defaults, enums and ranges; result shapes; resources. See [MCP Tools](mcp-tools.md). |
| Studio HTTP | Routes (method and path), request body fields, response shapes, status codes, auth, body caps and WebSocket event names. See [Studio HTTP API](studio-http-api.md). |
| Python API | The names in `mode8.__all__`, their parameter names and defaults, the exception classes and their attributes. See [Python API](python-api.md). |
| Files | Output file names and formats per export format, manifest keys, and the project format (`mode8.toml`, asset layout, sidecar keys, layer stack, journal). See [Engine Formats](engine-formats.md) and [Project Format](project-format.md). |
| Limits | The documented caps. A limit may be raised in a minor release, never lowered. See [Limits](limits.md). |

## What is not part of the contract

These can change in any release, so do not build on them:

- Human-readable text: help strings, the wording of `msg`, warnings, anything on stderr.
- The exact pixels Mode 8 generates. Output is deterministic for a given version, but the algorithms may improve.
- Private names (anything starting with `_`) and modules or functions not listed on [Python API](python-api.md).
- The Studio web UI itself (its HTTP API *is* stable).
- Anything marked **experimental**.

> [!TIP]
> Branch on `ok`, `error.type` and the documented keys. Never parse `msg`: it is written for humans and may be reworded in a patch release.

## Experimental

| Item | Where | What may change |
|---|---|---|
| `unity` export format | `mode8 export --formats unity` (`<name>_atlas.png.meta`) | File contents and report keys, in any minor release. |
| Quality `score` | `mode8 lint --quality`, `mode8_lint` with `quality`, Python `check_quality` | The 0..10 score's weighting. The rules, metric keys, `issues` and `pass` are stable, and so is the `score_experimental` flag that marks it. |

`mode8 schema` marks both: the `unity` format has `"stability": "experimental"` and the quality section lists `score` as experimental. When an experimental item becomes stable, that is an additive change in a minor release.

## How releases work

| Release | Example | What it may contain |
|---|---|---|
| Patch | 1.0.1 | Bug fixes only. A fix may turn a crash or a mis-reported input into the documented error. |
| Minor | 1.1.0 | Additions: new subcommands, flags, MCP tools and parameters, Studio routes and body fields, report keys, export formats, error extras, higher limits. New optional parameters default to the old behaviour unless the change is listed as breaking. |
| Breaking | any | A change of output, default or name that quality needs, listed in the CHANGELOG under *Breaking changes* with its BC id and replacement. |
| Major | 2.0.0 | A change to the error envelope, the exit codes or the one-name-per-concept rule. |

When a replacement can live next to the old name for a while, the old one is deprecated first:

1. It keeps working for at least one minor release.
2. Its help text or description says `deprecated`.
3. Using it prints a warning on stderr (CLI) or adds one to the report's `warnings`.
4. The CHANGELOG lists it under *Deprecated* together with its replacement.
5. The next major release may remove it; the CHANGELOG then lists it under *Breaking changes* as `old -> new`.

## Writing clients that age well

- **Ignore keys you do not know.** Minor releases add report keys, so a strict "no extra keys" check breaks on upgrade.
- **Pin the version you tested** (`mode8==1.0.*` style pins, or read the CHANGELOG's *Breaking changes* before an upgrade), and run `mode8 schema` in CI to notice surface changes.
- **Pass optional Python arguments by keyword.** Keyword names are part of the contract; positional order is only guaranteed up to the first optional parameter.
- **Check the version at runtime** if you need a feature added in a later 1.x release:

```bash
$ mode8 --version
mode8 1.0.0
```

From Python:

```python
import mode8

print(mode8.__version__)
```

The schema document carries the same version next to its own `schema_version`:

```bash
mode8 schema --section limits
```

## Project format versions

Projects have their own format version, the `version` key in `mode8.toml` (currently `1`; a missing `version` means the current format). Mode 8 opens any project whose `version` is not newer than the format it supports. It refuses a project written in a newer format with a `ProjectVersionError` instead of silently damaging it. The fix is to upgrade Mode 8; do not edit `version` by hand. See [Project Format](project-format.md) and [Troubleshooting](troubleshooting.md#the-project-was-made-by-a-newer-mode-8).

Manifest files carry versions too: `<name>_ui.json` and `<name>_font.json` have `format_version` and `mode8_version`, and a layer stack's `layers.json` has `version`. A format version only increases in a major release, unless the change is purely additive.

## Coming from 1.0

The quality release after 1.0.0 changed these on purpose (the CHANGELOG has the full *Breaking changes* list, BC1 to BC21):

| 1.0 | Now |
|---|---|
| `--format human\|json` | `--json` / `--human`, anywhere on the command line (`MODE8_FORMAT` unchanged) |
| `mode8 lint --min-iou` (gate by default) | `--min-pose-match` (advisory unless given); `mode8_lint` `min_pose_match` |
| `mode8 gen` needs `--palette` or `--colors` | optional: an auto palette of the art type's size |
| `mode8 gen --res 1024`, `--strength` | `--res` auto (matched to `--size`); `--strength` removed with the `zctrl` preset |
| `zctrl` preset | removed; `kleinedit` and `style` remain |
| `--godot-res-prefix res://assets` | relative paths by default; pass `res://...` for absolute ones |
| `mode8 pixelize` fixed grid, `redmean` | the grid-aware pipeline `mode8 gen` uses, `oklab` |
| `mode8 export --formats gif` one GIF | one GIF per animation plus `<name>.gif` (the idle loop) |
| default canvases 32x36 sprite, 64x64 portrait | 64x72 sprite, 96x96 portrait, 32x32 icon, 240x135 scene; `mode8 init` default_size 64x72 |
| `artkit/palettes/*.gpl` | bundled palettes live in `mode8/palettes/` with `#ramp` metadata |

## Coming from 0.x

1.0.0 renamed many 0.x commands, flags, parameters, routes and report keys to one canonical name per concept, without aliases. A few examples from the CHANGELOG:

| 0.x | 1.0 |
|---|---|
| `mode8 export --format` | `mode8 export --formats` |
| `mode8 import --project DIR` | `mode8 import --project-root DIR` |
| `mode8 layers remove` / `order` / `merge` | `mode8 layers delete` / `reorder` / `merge-down` |
| `mode8 fx --frames N` | `mode8 fx --frame-count N` |
| `mode8_recolor` `from_palette` / `to_palette` | `source_palette` / `target_palette` |
| `mode8_doctor` `ready` | `pass` |

The full list is the *Breaking changes* section of the 1.0.0 entry in [CHANGELOG.md](https://github.com/danexpo/mode8/blob/main/CHANGELOG.md). (The report-format flag was later renamed again: see [Coming from 1.0](#coming-from-10).) The rule of thumb: a CLI flag is always the kebab-case of the MCP parameter and the Studio body field for the same concept (`--project-root`, `project_root`).

## How the contract is guarded

If you contribute to Mode 8, these files keep the promise honest:

- `tests/golden/schema_v1.json` pins the whole `mode8 schema` document.
- `tests/golden/outputs_v1.json` pins the key sets and value types of every offline command's report, representative MCP results and every Studio route's response.
- `docs/CONTRACT.md` is rendered from the schema by `python -m mode8.contract`, and `tests/test_contract_doc.py` fails when it is stale.
- The generated pages of this reference section come from `docs/manual/_tools/gen_reference.py`, and `tests/test_manual_reference.py` fails when they are stale.

A surface change makes these tests fail. After review, accept it with:

```bash
MODE8_REGEN_GOLDEN=1 python -m unittest tests.test_schema_contract tests.test_contract_v1
python -m mode8.contract --write docs/CONTRACT.md
python docs/manual/_tools/gen_reference.py --write
```

The reviewer checks that the diff only adds (a minor release) or fixes a bug (a patch release); anything else is a breaking change and gets a BC id and a CHANGELOG line with its replacement.

## See also

- [Output Envelope and Exit Codes](output-envelope.md) for the shapes the contract pins.
- [CLI Reference](cli.md), [MCP Tools](mcp-tools.md), [Studio HTTP API](studio-http-api.md) and [Python API](python-api.md) for the surfaces themselves.
- [FAQ](faq.md) for quick answers about upgrades.
