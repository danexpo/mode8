---
title: Install Mode 8
summary: Install the Mode 8 CLI from source, add the Studio and MCP extras, and check that everything works.
order: 10
---

# Install Mode 8

Mode 8 is a Python package with a deliberately small core: Pillow and NumPy. The Studio editor and the MCP server are optional extras, so a build server or CI job can install just the CLI in seconds. This page gets you from nothing to a working `mode8` command.

## What you need

- **Python 3.11 or newer** (CI tests 3.11, 3.12 and 3.13).
- **git**, to clone the repository.
- **Nothing else** for the CLI and the Studio. A GPU and ComfyUI are only needed for AI generation, and you can add them later (see [Set up ComfyUI](comfyui-setup.md)).

The package is pure Python and marked OS-independent.

## Install from source

Clone the repository and install it into a virtual environment:

```bash
git clone https://github.com/danexpo/mode8.git
cd mode8
python3 -m venv .venv
source .venv/bin/activate

# Core CLI only (Pillow + NumPy)
pip install -e .

# Or: the CLI plus the Studio editor and the MCP server
pip install -e ".[all]"
```

On Windows, activate the environment with `.venv\Scripts\activate` instead of `source`.

> [!NOTE]
> The examples in this manual write the command as plain `mode8 ...`. That works whenever the virtual environment is active. Otherwise call it by its full path, for example `/path/to/mode8/.venv/bin/mode8`.

## The optional extras

The package is called `mode8` and has three extras:

| Extra | Adds | Needed for |
|---|---|---|
| `studio` | Starlette, Uvicorn, watchfiles, websockets | `mode8 studio`, the browser pixel editor |
| `mcp` | The MCP Python SDK | `mode8 mcp`, the server for coding agents |
| `all` | Both of the above | Everything |

From a source checkout, install an extra with `pip install -e ".[studio]"` or `pip install -e ".[mcp]"`.

If you run `mode8 studio` or `mode8 mcp` without its extra, Mode 8 answers with its usual error envelope (exit `3`) and an install hint that gives both forms, for example `pip install "mode8[studio]" (from a source checkout: pip install -e ".[studio]")`.

## Check that it works

Ask for the version:

```bash
$ mode8 --version
mode8 1.0.0
```

This is the one answer that is plain text rather than JSON. For the version in a JSON document, read `mode8_version` from `mode8 schema`.

Then make something. A pose draft runs on the CPU in a blink and needs no project:

```bash
$ mode8 draft knight_right --palette nes_crimson_hero --out drafts/hero.png
{"ok": true, "out": "drafts/hero.png", "archetype": "knight_right", "size": [32, 36]}
```

If you see `"ok": true`, the core is working. Every command answers like this: exactly one JSON object on stdout, and a stable exit code (`0` here).

Finally, the full contract. `mode8 schema` prints every command, flag, MCP tool, Studio route, exit code, format and limit as one JSON document. It is the source of truth when this manual and your memory disagree:

```bash
$ mode8 schema --section limits
{"limits": {"error": "A value over a limit is an InputError naming the parameter (error.param): CLI exit 2, MCP error.type \"InputError\", Studio HTTP 400.", ...
```

The sections are `cli`, `mcp`, `exit_codes`, `formats`, `project`, `http` and `limits`.

## Optional: the agent skill

The repository ships a `SKILL.md` that teaches coding agents (Claude Code and others) how to drive Mode 8. To install it for Claude Code:

```bash
mkdir -p ~/.claude/skills/mode8
cp SKILL.md ~/.claude/skills/mode8/SKILL.md
```

[Agents and MCP](../guides/agents-and-mcp.md) covers the skill and the MCP server in detail.

## Updating

Pull and reinstall:

```bash
git pull
pip install -e ".[all]"
```

From 1.0.0 on, minor releases only *add* commands, flags and report keys. Anything removed is deprecated for at least one minor release first. See [stability and versioning](../reference/stability-and-versioning.md).

> [!IMPORTANT]
> A project written by a newer Mode 8 refuses to open in an older one, with a `ProjectVersionError`. Upgrade Mode 8 when that happens. Never lower `version` in `mode8.toml` by hand. See [projects](../concepts/projects.md#the-format-version-guard).

## See also

- [Offline quickstart](quickstart-offline.md): your first ten minutes, no GPU needed
- [Set up ComfyUI](comfyui-setup.md): add local AI generation
- [CLI reference](../reference/cli.md)
- [Troubleshooting](../reference/troubleshooting.md)
