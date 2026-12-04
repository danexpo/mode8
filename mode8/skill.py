"""mode8.skill: Bundled agent skill installer and MCP client configuration helper.

Ships ``SKILL.md`` and its on-demand reference guides (``skill/cli.md``, ``skill/mcp.md``,
``skill/recipes.md``) inside the wheel so ``uv tool install`` and ``pip install`` users can
install Mode 8's agent skill and configure MCP clients without cloning the repository.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from ._fsio import write_text
from .errors import InputError

SKILL_TARGETS: tuple[str, ...] = ("claude", "codex", "cursor", "opencode", "pi", "project")
MCP_CONFIG_TARGETS: tuple[str, ...] = ("claude", "codex", "cursor", "mcp-json", "all")

_REFERENCE_FILES: tuple[str, ...] = ("cli.md", "mcp.md", "recipes.md")


def bundled_skill_dir() -> Path:
    """Return the directory containing the bundled ``SKILL.md`` and ``skill/`` reference files."""
    pkg_data = Path(__file__).resolve().parent / "data"
    if (pkg_data / "SKILL.md").is_file():
        return pkg_data
    repo_root = Path(__file__).resolve().parent.parent
    if (repo_root / "SKILL.md").is_file():
        return repo_root
    raise RuntimeError("bundled SKILL.md is missing from this Mode 8 installation")


def skill_text() -> str:
    """Return the full text of the bundled ``SKILL.md``."""
    return (bundled_skill_dir() / "SKILL.md").read_text(encoding="utf-8")


def _resolved_mode8_command() -> str:
    """Preferred executable name/path for MCP client configuration."""
    on_path = shutil.which("mode8")
    if on_path:
        return "mode8"
    exe_dir = Path(sys.executable).resolve().parent
    for name in ("mode8.exe", "mode8"):
        cand = exe_dir / name
        if cand.is_file():
            return str(cand)
    return "mode8"


def _quote_cmd(cmd: str) -> str:
    if any(ch.isspace() for ch in cmd):
        return f'"{cmd}"'
    return cmd


def mcp_config_snippets(target: str = "all") -> dict[str, Any]:
    """Return copy-pasteable MCP registration commands and JSON snippets for coding agents."""
    if target not in MCP_CONFIG_TARGETS:
        raise InputError(
            f"unknown MCP config target {target!r}; choose from {', '.join(MCP_CONFIG_TARGETS)}",
            param="mcp_config",
        )
    cmd = _resolved_mode8_command()
    qcmd = _quote_cmd(cmd)
    mcp_json = {"mcpServers": {"mode8": {"command": cmd, "args": ["mcp"]}}}
    all_entries: dict[str, Any] = {
        "claude": {"command": f"claude mcp add mode8 -- {qcmd} mcp"},
        "codex": {"command": f"codex mcp add mode8 -- {qcmd} mcp"},
        "cursor": {
            "path": ".cursor/mcp.json",
            "json": mcp_json,
        },
        "mcp-json": {
            "path": ".mcp.json",
            "json": mcp_json,
        },
    }
    selected = all_entries if target == "all" else {target: all_entries[target]}
    return {
        "target": target,
        "mode8_command": cmd,
        "configs": selected,
    }


def _strip_frontmatter(text: str) -> str:
    if not text.startswith("---\n"):
        return text
    end = text.find("\n---\n", 4)
    if end == -1:
        return text
    return text[end + 5:].lstrip("\n")


def _cursor_rule_text(skill_md: str) -> str:
    body = _strip_frontmatter(skill_md)
    header = (
        "---\n"
        "description: Mode 8 offline pixel-art studio, CLI, and MCP pipeline for 2D games\n"
        "alwaysApply: false\n"
        "---\n\n"
    )
    return header + body


def _target_root(target: str, directory: str | Path, global_install: bool) -> Path:
    if global_install:
        home = Path.home()
        mapping = {
            "claude": home / ".claude" / "skills" / "mode8",
            "codex": home / ".agents" / "skills" / "mode8",
            "opencode": home / ".config" / "opencode" / "skills" / "mode8",
            "pi": home / ".pi" / "agent" / "skills" / "mode8",
        }
        if target not in mapping:
            raise InputError(
                f"target {target!r} is project-scoped and cannot be installed with --global",
                param="global_install",
                hint=f"Omit --global to install into a project directory, or use one of: {', '.join(mapping)}.",
            )
        return mapping[target]
    base = Path(os.path.expanduser(str(directory))).resolve()
    if target == "claude":
        return base / ".claude" / "skills" / "mode8"
    if target in ("codex", "opencode", "pi"):
        return base / ".agents" / "skills" / "mode8"
    if target == "cursor":
        return base / ".cursor" / "rules"
    return base


def install_skill(target: str, directory: str | Path = ".", *, global_install: bool = False) -> dict[str, Any]:
    """Install the bundled Mode 8 agent skill into a project or user-global agent directory."""
    if target not in SKILL_TARGETS:
        raise InputError(
            f"unknown skill target {target!r}; choose from {', '.join(SKILL_TARGETS)}",
            param="install",
        )
    src = bundled_skill_dir()
    dest = _target_root(target, directory, global_install)
    written: list[str] = []
    total_bytes = 0

    if target == "cursor":
        rule_path = dest / "mode8.mdc"
        content = _cursor_rule_text((src / "SKILL.md").read_text(encoding="utf-8"))
        write_text(rule_path, content)
        written.append(str(rule_path))
        total_bytes += len(content.encode("utf-8"))
    else:
        skill_dst = dest / "SKILL.md"
        content = (src / "SKILL.md").read_text(encoding="utf-8")
        write_text(skill_dst, content)
        written.append(str(skill_dst))
        total_bytes += len(content.encode("utf-8"))
        ref_src_dir = src / "skill"
        if ref_src_dir.is_dir():
            for name in _REFERENCE_FILES:
                rf = ref_src_dir / name
                if rf.is_file():
                    ref_dst = dest / "skill" / name
                    rc = rf.read_text(encoding="utf-8")
                    write_text(ref_dst, rc)
                    written.append(str(ref_dst))
                    total_bytes += len(rc.encode("utf-8"))

    return {
        "target": target,
        "scope": "global" if global_install else "project",
        "root": str(dest),
        "files": written,
        "bytes": total_bytes,
    }


def skill_info() -> dict[str, Any]:
    """Return metadata about the bundled skill, available install targets, and MCP setup snippets."""
    src = bundled_skill_dir()
    refs = [str(src / "skill" / name) for name in _REFERENCE_FILES if (src / "skill" / name).is_file()]
    return {
        "skill_path": str(src / "SKILL.md"),
        "references": refs,
        "targets": list(SKILL_TARGETS),
        "mcp_targets": list(MCP_CONFIG_TARGETS),
        "mcp_config": mcp_config_snippets("all"),
    }


def format_mcp_config_human(info: dict[str, Any]) -> list[str]:
    """Format MCP config snippets into concise copy-paste lines for terminal output."""
    lines: list[str] = []
    for name, entry in (info.get("configs") or {}).items():
        if "command" in entry:
            lines.append(f"{name}:  {entry['command']}")
        elif "json" in entry:
            lines.append(f"{name} ({entry['path']}):")
            lines.append(json.dumps(entry["json"], indent=2))
    return lines
