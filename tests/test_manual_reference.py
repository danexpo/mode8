"""The manual's reference pages (docs/manual/reference/) are generated from `mode8 schema` and must never drift.

`docs/manual/_tools/gen_reference.py` renders the schema-derived pages; this test fails when a committed page
differs from the generator's output, and lints every reference page (generated or hand-written) against the
manual's Markdown subset: frontmatter, one H1, fenced-code languages, no raw HTML, well-formed tables, links
that resolve, and `mode8` commands / flags / MCP tool names that exist in this version.
"""
from __future__ import annotations

import importlib.util
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from mode8.schema import build_schema

ROOT = Path(__file__).resolve().parent.parent
MANUAL = ROOT / "docs" / "manual"
REFERENCE = MANUAL / "reference"
GENERATOR = MANUAL / "_tools" / "gen_reference.py"
REGEN = "python docs/manual/_tools/gen_reference.py --write"

# Final page paths of the manual (its content contract); links may point at pages other writers add later.
# Round 2 (T11-3): the manual is organised by task (Start, Make, Ship, Work with agents, Reference); the old
# concept / guide paths redirect (docs/manual/sections.json `redirects`) and are no longer pages.
MANUAL_PAGES = {
    "index.md",
    "start/install.md", "start/quickstart.md", "start/starters.md", "start/ai-setup.md", "start/first-character.md",
    "start/projects.md",
    "make/sprites.md", "make/animation.md", "make/terrain.md", "make/ui-and-fonts.md", "make/effects.md",
    "make/palettes.md", "make/studio.md", "make/importing.md",
    "ship/exporting.md", "ship/godot.md", "ship/unity.md", "ship/pixijs.md", "ship/phaser.md", "ship/love2d.md",
    "ship/other-formats.md", "ship/lighting.md", "ship/checks.md",
    "agents/mcp.md", "agents/skill.md", "agents/co-editing.md",
    "reference/cli.md", "reference/mcp-tools.md", "reference/studio-http-api.md", "reference/python-api.md",
    "reference/output-envelope.md", "reference/limits.md", "reference/project-format.md",
    "reference/engine-formats.md", "reference/bundled-palettes.md", "reference/stability-and-versioning.md",
    "reference/troubleshooting.md", "reference/faq.md", "reference/glossary.md",
}
HAND_WRITTEN = ("stability-and-versioning.md", "troubleshooting.md", "faq.md", "glossary.md")
# Deliberate mistakes that troubleshooting.md shows next to the error they cause, and identifiers that look like
# MCP tool names but are report keys / cookies.
DELIBERATE = {"--colour", "mode8_nope"}
NOT_TOOLS = {"mode8_version", "mode8_token", "mode8_actor",  # mode8_actor: the mode8_actor.gd script (BC13)
             "mode8_sprite"}  # the LÖVE runtime mode8_sprite.lua (round 2, T5-4)
FENCE_LANGS = {"bash", "json", "python", "toml", "gdscript", "lua", "js", "css", "html", "text"}


def _load_generator():
    spec = importlib.util.spec_from_file_location("gen_reference", GENERATOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _slug(heading: str) -> str:
    text = heading.strip().lower().replace("`", "")
    return re.sub(r"[^\w\- ]", "", text).replace(" ", "-")


def _split(text: str) -> tuple[list[str], list[tuple[str, list[str]]]]:
    """(prose lines outside fenced code, [(fence language, code lines)])."""
    prose, blocks, fence = [], [], None
    for line in text.splitlines():
        if fence is None and line.startswith("```"):
            # the language is the info string's first word (T11: `bash exit=2`, `text file=x` carry attributes)
            fence = ((line[3:].split() or [""])[0], [])
        elif fence is not None and line.startswith("```"):
            blocks.append(fence)
            fence = None
        elif fence is not None:
            fence[1].append(line)
        else:
            prose.append(line)
    if fence is not None:
        raise AssertionError("unclosed code fence")
    return prose, blocks


def _strip_code_spans(line: str) -> str:
    return re.sub(r"`[^`]*`", "``", line)


def _commands(schema: dict) -> dict[str, set[str]]:
    """``{"draft": {"--out", ...}, "layers add": {...}}``: every command path with its option strings."""
    out: dict[str, set[str]] = {}
    # --json / --human are global (accepted anywhere on the line): schema lists them once, under global_flags
    switches = {f for a in schema["cli"]["global_flags"] if a.get("dest") == "format" for f in a.get("flags", [])}

    def walk(path: str, cmd: dict) -> None:
        out[path] = {f for a in cmd["arguments"] for f in a.get("flags", [])} | {"-h", "--help"} | switches
        for name, sub in cmd.get("subcommands", {}).items():
            walk(f"{path} {name}", sub)

    for name, cmd in schema["cli"]["commands"].items():
        walk(name, cmd)
    return out


@unittest.skipUnless(GENERATOR.is_file(), "docs/manual/_tools/gen_reference.py is not part of this tree")
class TestManualReference(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.gen = _load_generator()
        cls.pages = cls.gen.render_all()
        cls.schema = build_schema()

    def _reference_pages(self) -> dict[str, str]:
        names = sorted(set(self.pages) | set(HAND_WRITTEN))
        out = {}
        for name in names:
            path = REFERENCE / name
            self.assertTrue(path.is_file(), f"docs/manual/reference/{name} is missing; run: {REGEN}")
            out[name] = path.read_text(encoding="utf-8")
        return out

    def test_generated_pages_are_in_sync(self) -> None:
        for name, text in self.pages.items():
            with self.subTest(page=name):
                path = REFERENCE / name
                self.assertTrue(path.is_file(), f"docs/manual/reference/{name} is missing; run: {REGEN}")
                self.assertEqual(path.read_text(encoding="utf-8"), text,
                                 f"docs/manual/reference/{name} is out of date; review the change, then run: {REGEN}")

    def test_generator_is_deterministic(self) -> None:
        self.assertEqual(self.gen.render_all(), self.pages)

    def test_check_mode(self) -> None:
        ok = subprocess.run([sys.executable, str(GENERATOR), "--check"], capture_output=True, text=True)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "cli.md").write_text("stale\n", encoding="utf-8")
            bad = subprocess.run([sys.executable, str(GENERATOR), "--check", "--dir", tmp],
                                 capture_output=True, text=True)
            self.assertEqual(bad.returncode, 1)
            self.assertIn("out of date", bad.stderr)
            self.assertIn("cli.md", bad.stderr)
            wrote = subprocess.run([sys.executable, str(GENERATOR), "--write", "--dir", tmp],
                                   capture_output=True, text=True)
            self.assertEqual(wrote.returncode, 0, wrote.stderr)
            again = subprocess.run([sys.executable, str(GENERATOR), "--check", "--dir", tmp],
                                   capture_output=True, text=True)
            self.assertEqual(again.returncode, 0, again.stderr)

    def test_pages_follow_the_manual_markdown_subset(self) -> None:
        for name, text in self._reference_pages().items():
            with self.subTest(page=name):
                m = re.match(r"---\ntitle: (.+)\nsummary: (.+)\norder: (\d+)\n---\n", text)
                self.assertIsNotNone(m, "frontmatter must be title / summary / order between --- lines")
                title = m.group(1)
                prose, blocks = _split(text[m.end():])
                h1 = [ln for ln in prose if re.match(r"# ", ln)]
                self.assertEqual(h1, [f"# {title}"], "exactly one H1, equal to the title")
                for lang, _lines in blocks:
                    self.assertIn(lang, FENCE_LANGS, f"code fence language {lang!r}")
                for ln in prose:
                    self.assertFalse(re.match(r"#{5,} ", ln), f"heading deeper than ####: {ln}")
                    bare = _strip_code_spans(ln)
                    self.assertIsNone(re.search(r"<(?!/?kbd>)[A-Za-z/!?]", bare), f"raw HTML: {ln}")
                rows = [ln for ln in prose if ln.startswith("|")]
                for ln in rows:
                    self.assertTrue(ln.rstrip().endswith("|"), f"table row must end with |: {ln}")
                self._check_tables(prose)

    def _check_tables(self, prose: list[str]) -> None:
        width = None
        for ln in prose:
            if not ln.startswith("|"):
                width = None
                continue
            cells = len(re.findall(r"(?<!\\)\|", _strip_code_spans(ln).replace("\\|", "")))
            if width is None:
                width = cells
            self.assertEqual(cells, width, f"table row has a different number of cells: {ln}")

    def test_links_resolve(self) -> None:
        pages = self._reference_pages()
        anchors = {name: {_slug(ln.lstrip("#")) for ln in _split(text)[0] if re.match(r"#{1,4} ", ln)}
                   for name, text in pages.items()}
        for name, text in pages.items():
            prose, _blocks = _split(text)
            for ln in prose:
                for target in re.findall(r"\]\(([^)\s]+)\)", _strip_code_spans(ln)):
                    with self.subTest(page=name, link=target):
                        if target.startswith(("https://", "http://")):
                            continue
                        path, _, anchor = target.partition("#")
                        if not path:
                            rel = f"reference/{name}"
                        else:
                            self.assertTrue(path.endswith(".md"), "links point at .md pages")
                            rel = _normalize(f"reference/{path}")
                        self.assertTrue(rel in MANUAL_PAGES or (MANUAL / rel).is_file(), f"unknown page {rel}")
                        if anchor and rel.startswith("reference/") and rel[len("reference/"):] in anchors:
                            self.assertIn(anchor, anchors[rel[len("reference/"):]], f"no heading for #{anchor}")

    def test_commands_flags_and_tools_exist(self) -> None:
        commands = _commands(self.schema)
        tools = set(self.schema["mcp"]["tools"])
        for name, text in self._reference_pages().items():
            prose, blocks = _split(text)
            for lang, lines in blocks:
                if lang != "bash":
                    continue
                transcript = any(ln.startswith("$ ") for ln in lines)
                for ln in lines:
                    if transcript and not ln.startswith("$ "):
                        continue  # an output line
                    cmd = ln[2:] if transcript else ln
                    if not cmd.startswith("mode8 "):
                        continue
                    with self.subTest(page=name, command=cmd):
                        self._check_command(cmd, commands)
            for tool in sorted(set(re.findall(r"\bmode8_[a-z_]+\b", text)) - NOT_TOOLS - DELIBERATE):
                with self.subTest(page=name, tool=tool):
                    self.assertIn(tool, tools, f"{name} mentions an MCP tool that does not exist")
            for ln in prose:
                for span in re.findall(r"`(mode8 [^`]+)`", ln):
                    with self.subTest(page=name, span=span):
                        words = span.split()
                        self.assertTrue(words[1].startswith("-") or words[1] in commands
                                        or words[1] in ("...", "<command>"), f"unknown subcommand in `{span}`")

    def _check_command(self, cmd: str, commands: dict[str, set[str]]) -> None:
        tokens = shlex.split(cmd.split(" | ")[0].split(" > ")[0])
        if tokens[1] in ("--version", "--help", "-h"):
            return
        self.assertIn(tokens[1], commands, "unknown subcommand")
        path = tokens[1]
        if len(tokens) > 2 and f"{path} {tokens[2]}" in commands:
            path = f"{path} {tokens[2]}"
        for tok in tokens[2:]:
            if tok.startswith("--") and tok not in DELIBERATE:
                self.assertIn(tok.split("=")[0], commands[path], f"`mode8 {path}` has no flag {tok}")

    def test_hand_written_pages_cover_the_experimental_items(self) -> None:
        text = (REFERENCE / "stability-and-versioning.md").read_text(encoding="utf-8")
        for fmt, info in self.schema["formats"]["export"].items():
            if info["stability"] == "experimental":
                self.assertIn(f"`{fmt}`", text, f"experimental format {fmt} missing from stability-and-versioning.md")
        if self.schema["formats"]["quality"]["result_keys"].get("score") == "experimental":
            self.assertIn("`score`", text)
        stable = [f for f, i in self.schema["formats"]["export"].items() if i["stability"] != "experimental"]
        for fmt in stable:
            self.assertNotIn(f"`{fmt}` export format", text, f"{fmt} is stable")


def _normalize(rel: str) -> str:
    parts: list[str] = []
    for part in rel.split("/"):
        if part == "..":
            if parts:
                parts.pop()
        elif part and part != ".":
            parts.append(part)
    return "/".join(parts)


if __name__ == "__main__":
    unittest.main()
