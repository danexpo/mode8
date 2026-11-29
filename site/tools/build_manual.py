#!/usr/bin/env python3
"""Build the Mode 8 manual: docs/manual/**/*.md  ->  site/manual/**/*.html

Python standard library only, deterministic (same input, same bytes), no network.

    python site/tools/build_manual.py            # build into site/manual
    python site/tools/build_manual.py --check    # build, and exit 1 on any contract error
    python site/tools/build_manual.py --out DIR  # build somewhere else

It renders exactly the Markdown subset of the manual content contract:

  * frontmatter (title, summary, order), one H1 per page, ATX headings to ####
  * paragraphs, **bold**, *italic*, `code`, [links](page.md#anchor), ![images](path), <kbd>
  * unordered and ordered lists (one nesting level), GFM tables, horizontal rules
  * fenced code in bash, json, python, toml, gdscript, lua, js, css, html, text
    (a bash block whose lines start with "$ " is a terminal transcript)
  * GitHub callouts (> [!NOTE] / [!TIP] / [!WARNING] / [!IMPORTANT]) and plain blockquotes

Pages are ordered by docs/manual/sections.json and each page's `order`. Files and folders
starting with "_" are not listed in the navigation or the search index; `_*.md` files directly in
docs/manual (the designer's `_kitchen-sink.md`) are still built so they can be opened by URL.

--check fails on: broken internal links, missing anchors, missing images, missing or malformed
frontmatter, and pages without exactly one H1. Softer contract drift (an H1 that differs from the
title, an unlisted code language, raw HTML, a skipped heading level) is reported as a warning;
add --strict to fail on warnings too.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import posixpath
import re
import shutil
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "docs" / "manual"
SITE = ROOT / "site"
DEFAULT_OUT = SITE / "manual"
REPO_URL = "https://github.com/danexpo/mode8"
EDIT_URL = REPO_URL + "/blob/main/docs/manual/"
BLOB_URL = REPO_URL + "/blob/main/"
MARKER = ".mode8-manual"            # written into the output dir; only dirs holding it are wiped
LANGS = {"bash", "json", "python", "toml", "gdscript", "lua", "js", "css", "html", "text"}
CALLOUTS = {"NOTE": "Note", "TIP": "Tip", "WARNING": "Warning", "IMPORTANT": "Important"}
BOX_DRAWING = re.compile(r"[\u2190-\u21ff\u2500-\u259f]")   # not in the self-hosted mono font subset


# =============================================================================== problems

class Problems:
    def __init__(self) -> None:
        self.errors: list[str] = []
        self.warnings: list[str] = []

    def error(self, page: str, line: int | None, msg: str) -> None:
        self.errors.append(f"{page}{':' + str(line) if line else ''}: {msg}")

    def warn(self, page: str, line: int | None, msg: str) -> None:
        self.warnings.append(f"{page}{':' + str(line) if line else ''}: {msg}")


# =============================================================================== markdown: blocks

FENCE = re.compile(r"^(`{3,}|~{3,})\s*([A-Za-z0-9_+-]*)\s*$")
HEADING = re.compile(r"^(#{1,6})[ \t]+(.*?)[ \t]*#*[ \t]*$")
HR = re.compile(r"^ {0,3}(-{3,}|\*{3,}|_{3,})[ \t]*$")
LIST_ITEM = re.compile(r"^( *)([-*+]|\d{1,9}[.)])[ \t]+(.*)$")
TABLE_SEP = re.compile(r"^ *\|?[ \t]*:?-+:?[ \t]*(\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$")
CALLOUT = re.compile(r"^\[!([A-Za-z]+)\][ \t]*$")
RAW_HTML = re.compile(r"</?[A-Za-z][A-Za-z0-9-]*(\s[^<>]*)?/?>")


def split_row(line: str) -> list[str]:
    """Split a GFM table row on unescaped pipes; `\\|` becomes a literal pipe (also in code)."""
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|") and not line.endswith("\\|"):
        line = line[:-1]
    cells, cur, i = [], "", 0
    while i < len(line):
        if line[i] == "\\" and i + 1 < len(line) and line[i + 1] == "|":
            cur += "|"
            i += 2
        elif line[i] == "|":
            cells.append(cur.strip())
            cur = ""
            i += 1
        else:
            cur += line[i]
            i += 1
    cells.append(cur.strip())
    return cells


def parse_blocks(lines: list[str], base: int, page: str, problems: Problems) -> list[dict]:
    """Turn Markdown lines into block nodes. `base` is the source line number of lines[0]."""
    blocks: list[dict] = []
    i, n = 0, len(lines)

    def starts_block(line: str) -> bool:
        return bool(FENCE.match(line) or HEADING.match(line) or HR.match(line)
                    or line.startswith(">") or LIST_ITEM.match(line))

    while i < n:
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        here = base + i

        m = FENCE.match(line)
        if m:
            marker, lang = m.group(1), m.group(2).lower()
            body, i = [], i + 1
            while i < n and not (lines[i].strip().startswith(marker[0] * len(marker))
                                 and not lines[i].strip().strip(marker[0])):
                body.append(lines[i])
                i += 1
            if i >= n:
                problems.error(page, here, "code fence is never closed")
            i += 1
            if not lang:
                problems.warn(page, here, "code fence has no language (use `text`)")
            elif lang not in LANGS:
                problems.warn(page, here, f"code language `{lang}` is not in the contract; shown unhighlighted")
            blocks.append({"t": "code", "lang": lang or "text", "text": "\n".join(body), "line": here})
            continue

        m = HEADING.match(line)
        if m:
            level = len(m.group(1))
            if level > 4:
                problems.warn(page, here, f"heading level {level} is deeper than the contract's ####")
            blocks.append({"t": "heading", "level": level, "text": m.group(2), "line": here})
            i += 1
            continue

        if HR.match(line):
            blocks.append({"t": "hr", "line": here})
            i += 1
            continue

        if line.startswith(">"):
            quote = []
            while i < n and lines[i].startswith(">"):
                quote.append(re.sub(r"^> ?", "", lines[i]))
                i += 1
            kind = None
            m = CALLOUT.match(quote[0]) if quote else None
            if m:
                name = m.group(1).upper()
                if name in CALLOUTS:
                    kind, quote = name, quote[1:]
                else:
                    problems.warn(page, here, f"unknown callout [!{name}]; rendered as a plain quote")
            blocks.append({"t": "callout" if kind else "quote", "kind": kind, "line": here,
                           "blocks": parse_blocks(quote, here + (1 if kind else 0), page, problems)})
            continue

        if "|" in line and i + 1 < n and TABLE_SEP.match(lines[i + 1]) and "-" in lines[i + 1]:
            header = split_row(line)
            aligns = []
            for cell in split_row(lines[i + 1]):
                cell = cell.strip()
                aligns.append("center" if cell.startswith(":") and cell.endswith(":")
                              else "right" if cell.endswith(":") else "left" if cell.startswith(":") else "")
            rows, i = [], i + 2
            while i < n and lines[i].strip() and "|" in lines[i]:
                row = split_row(lines[i])
                if len(row) != len(header):
                    problems.warn(page, base + i, f"table row has {len(row)} cells, the header has {len(header)}")
                rows.append((row + [""] * len(header))[:len(header)])
                i += 1
            blocks.append({"t": "table", "header": header, "aligns": (aligns + [""] * len(header))[:len(header)],
                           "rows": rows, "line": here})
            continue

        m = LIST_ITEM.match(line)
        if m and len(m.group(1)) <= 3:
            ordered = m.group(2)[0].isdigit()
            indent = len(m.group(1))
            items, loose = [], False
            start = int(m.group(2)[:-1]) if ordered else None
            while i < n:
                m = LIST_ITEM.match(lines[i])
                if not m or len(m.group(1)) != indent or m.group(2)[0].isdigit() != ordered:
                    break
                offset = len(lines[i]) - len(m.group(3))            # column where the item text starts
                item_line = base + i
                item = [m.group(3)]
                i += 1
                while i < n:
                    cur = lines[i]
                    if not cur.strip():
                        # a blank line stays in the item only if indented content follows it
                        j = i
                        while j < n and not lines[j].strip():
                            j += 1
                        if j < n and len(lines[j]) - len(lines[j].lstrip(" ")) > indent and not (
                                LIST_ITEM.match(lines[j]) and len(LIST_ITEM.match(lines[j]).group(1)) == indent):
                            item.extend([""] * (j - i))
                            i = j
                            loose = True
                            continue
                        break
                    lead = len(cur) - len(cur.lstrip(" "))
                    if lead > indent:
                        item.append(cur[min(lead, offset):])
                    elif LIST_ITEM.match(cur) or starts_block(cur):
                        break
                    else:
                        item.append(cur.strip())                     # lazy continuation line
                    i += 1
                items.append({"line": item_line, "blocks": parse_blocks(item, item_line, page, problems)})
                # blank lines between items make the list loose
                j = i
                while j < n and not lines[j].strip():
                    j += 1
                if j > i and j < n and LIST_ITEM.match(lines[j]) and len(LIST_ITEM.match(lines[j]).group(1)) == indent:
                    loose = True
                    i = j
            blocks.append({"t": "list", "ordered": ordered, "start": start, "items": items,
                           "tight": not loose, "line": here})
            continue

        para = [line.strip()]
        i += 1
        while i < n and lines[i].strip() and not starts_block(lines[i]):
            if "|" in lines[i] and i + 1 < n and TABLE_SEP.match(lines[i + 1]) and "-" in lines[i + 1]:
                break
            para.append(lines[i].strip())
            i += 1
        blocks.append({"t": "para", "text": "\n".join(para), "line": here})
    return blocks


# =============================================================================== markdown: inline

ESCAPABLE = set("\\`*_{}[]()#+-.!|<>~\"'&$:")
AUTOLINK = re.compile(r"https://[^\s<>()\[\]`\"']*[^\s<>()\[\]`\"'.,;:!?]")
HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


class Inline:
    """Renders inline Markdown to HTML. `resolve(kind, target, line)` maps link and image
    targets to final URLs (and records broken ones); in `plain` mode it returns text only."""

    def __init__(self, resolve, page: str, problems: Problems, plain: bool = False):
        self.resolve = resolve
        self.page = page
        self.problems = problems
        self.plain = plain

    def render(self, s: str, line: int | None = None) -> str:
        out, i, n = [], 0, len(s)
        esc = (lambda t: t) if self.plain else html.escape
        while i < n:
            c = s[i]
            if c == "\\" and i + 1 < n and s[i + 1] in ESCAPABLE:
                out.append(esc(s[i + 1]))
                i += 2
            elif c == "\n":
                out.append(" " if self.plain else "\n")
                i += 1
            elif c == "`":
                run = len(s) - len(s[i:].lstrip("`")) - i
                end = self._code_end(s, i + run, run)
                if end < 0:
                    out.append(esc("`" * run))
                    i += run
                    continue
                code = s[i + run:end].replace("\n", " ")
                if len(code) > 1 and code[0] == " " and code[-1] == " " and code.strip():
                    code = code[1:-1]
                if self.plain:
                    out.append(code)
                elif HEX_COLOR.match(code):
                    out.append(f'<code class="swatch"><i style="background:{code.lower()}"></i>{html.escape(code)}</code>')
                else:
                    out.append(f"<code>{html.escape(code)}</code>")
                i = end + run
            elif c == "!" and s.startswith("![", i):
                parsed = self._bracket(s, i + 1)
                if parsed:
                    alt, target, j = parsed
                    out.append(alt if self.plain else self.resolve("image", target, line, alt))
                    i = j
                else:
                    out.append("!")
                    i += 1
            elif c == "[":
                parsed = self._bracket(s, i)
                if parsed:
                    text, target, j = parsed
                    inner = self.render(text, line)
                    out.append(inner if self.plain else self.resolve("link", target, line, inner))
                    i = j
                else:
                    out.append("[")
                    i += 1
            elif c == "*" and s.startswith("***", i) and self._closing(s, i + 3, "***") > i + 3:
                end = self._closing(s, i + 3, "***")
                inner = self.render(s[i + 3:end], line)
                out.append(inner if self.plain else f"<strong><em>{inner}</em></strong>")
                i = end + 3
            elif c == "*" and s.startswith("**", i):
                end = self._closing(s, i + 2, "**")
                if end > i + 2:
                    inner = self.render(s[i + 2:end], line)
                    out.append(inner if self.plain else f"<strong>{inner}</strong>")
                    i = end + 2
                else:
                    out.append("**")
                    i += 2
            elif c == "*" and i + 1 < n and not s[i + 1].isspace():
                end = self._closing(s, i + 1, "*")
                if end > i + 1 and not s[end - 1].isspace():
                    inner = self.render(s[i + 1:end], line)
                    out.append(inner if self.plain else f"<em>{inner}</em>")
                    i = end + 1
                else:
                    out.append("*")
                    i += 1
            elif c == "<":
                if s.startswith("<kbd>", i) and "</kbd>" in s[i:]:
                    end = s.index("</kbd>", i)
                    key = s[i + 5:end]
                    out.append(key if self.plain else f"<kbd>{html.escape(key)}</kbd>")
                    i = end + 6
                else:
                    m = RAW_HTML.match(s, i)
                    if m and not self.plain and re.match(r"</?(a|b|i|em|strong|br|div|span|img|p|sub|sup|details|summary|table|tr|td|th|code|pre|h[1-6]|ul|ol|li)\b", m.group(0), re.I):
                        self.problems.warn(self.page, line, f"raw HTML `{m.group(0)}` is not in the contract; shown as text")
                    out.append(esc("<"))
                    i += 1
            elif c == "h" and s.startswith("https://", i) and (i == 0 or not s[i - 1].isalnum()):
                m = AUTOLINK.match(s, i)
                if m:
                    url = m.group(0)
                    out.append(url if self.plain else f'<a href="{html.escape(url)}" rel="noopener">{html.escape(url)}</a>')
                    i = m.end()
                else:
                    out.append("h")
                    i += 1
            else:
                out.append(esc(c))
                i += 1
        return "".join(out)

    @staticmethod
    def _code_end(s: str, start: int, run: int) -> int:
        """Index of the closing backtick run of exactly `run` backticks, or -1."""
        i = start
        while True:
            i = s.find("`" * run, i)
            if i < 0:
                return -1
            j = i + run
            while j < len(s) and s[j] == "`":
                j += 1
            if j - i == run:
                return i
            i = j

    def _closing(self, s: str, start: int, delim: str) -> int:
        """Next `delim` at or after `start` that is not inside a code span or escaped, or -1."""
        i = start
        while i < len(s):
            if s[i] == "\\":
                i += 2
            elif s[i] == "`":
                run = len(s) - len(s[i:].lstrip("`")) - i
                end = self._code_end(s, i + run, run)
                i = end + run if end >= 0 else i + run
            elif s.startswith(delim, i):
                if delim == "*" and s.startswith("**", i):   # skip a bold run inside italics
                    close = self._closing(s, i + 2, "**")
                    i = close + 2 if close >= 0 else i + 2
                    continue
                return i
            else:
                i += 1
        return -1

    def _bracket(self, s: str, start: int):
        """Parse `[text](target)` at `start`; returns (text, target, end index) or None."""
        depth, i = 0, start
        while i < len(s):
            ch = s[i]
            if ch == "\\":
                i += 2
                continue
            if ch == "`":
                run = len(s) - len(s[i:].lstrip("`")) - i
                end = self._code_end(s, i + run, run)
                i = end + run if end >= 0 else i + run
                continue
            if ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        if i >= len(s) or i + 1 >= len(s) or s[i + 1] != "(":
            return None
        j, paren = i + 2, 1
        while j < len(s) and paren:
            if s[j] == "(":
                paren += 1
            elif s[j] == ")":
                paren -= 1
            elif s[j] in "\n":
                return None
            j += 1
        if paren:
            return None
        target = s[i + 2:j - 1].strip()
        target = re.sub(r'\s+"[^"]*"$', "", target)          # drop an optional "title"
        return s[start + 1:i], target, j


def slugify(text: str, used: dict[str, int]) -> str:
    """GitHub-style heading anchor: lowercase, spaces to hyphens, keep letters, digits, - and _."""
    slug = "".join(ch for ch in text.strip().lower() if ch.isalnum() or ch in " -_")
    slug = slug.replace(" ", "-")
    if slug in used:
        used[slug] += 1
        slug = f"{slug}-{used[slug]}"
    else:
        used[slug] = 0
    return slug


# =============================================================================== highlighting

def _lexer(*rules: tuple[str, str]):
    names = [f"g{i}" for i in range(len(rules))]
    regex = re.compile("|".join(f"(?P<{n}>{pattern})" for n, (pattern, _) in zip(names, rules)), re.M | re.S)
    classes = {n: cls for n, (_, cls) in zip(names, rules)}

    def run(code: str) -> str:
        out, pos = [], 0
        for m in regex.finditer(code):
            if m.start() > pos:
                out.append(html.escape(code[pos:m.start()]))
            cls = classes[m.lastgroup]
            text = html.escape(m.group(0))
            out.append(f'<span class="tok-{cls}">{text}</span>' if cls else text)
            pos = m.end()
        out.append(html.escape(code[pos:]))
        return "".join(out)
    return run


def _words(*words: str) -> str:
    return r"\b(?:" + "|".join(words) + r")\b"


STR = r'"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\''
NUM = r"(?<![\w.])-?(?:0x[0-9a-fA-F]+|\d+\.?\d*(?:[eE][+-]?\d+)?)\b"

HIGHLIGHT = {
    "json": _lexer(
        (r'"(?:[^"\\\n]|\\.)*"(?=\s*:)', "key"), (r'"(?:[^"\\\n]|\\.)*"', "str"), (NUM, "num"),
        (_words("true", "false", "null"), "const"), (r"\.\.\.", "ell"), (r"[{}\[\],:]", "punct")),
    "bash": _lexer(
        (r"(?:(?<=\s)|^)#[^\n]*", "com"), (STR, "str"), (r"\$\{[^}\n]*\}|\$[A-Za-z_]\w*", "const"),
        (r"(?<![\w-])--?[A-Za-z][\w-]*", "num"),
        (r"(?:(?<=\n)|^)[ \t]*(?:sudo[ \t]+)?[A-Za-z_./~][\w./~+-]*", "fn"),
        (r"(?<=[|;&(])[ \t]*[A-Za-z_./~][\w./~+-]*", "fn"), (r"\\$|[|&;<>]+", "punct")),
    "python": _lexer(
        (r"#[^\n]*", "com"), (r'[rRbBfFuU]{0,2}(?:"""(?:.|\n)*?"""|\'\'\'(?:.|\n)*?\'\'\')', "str"),
        (r"[rRbBfFuU]{0,2}(?:" + STR + ")", "str"), (r"@[\w.]+", "const"),
        (_words("False", "None", "True"), "const"),
        (_words("and", "as", "assert", "async", "await", "break", "class", "continue", "def", "del", "elif",
                "else", "except", "finally", "for", "from", "global", "if", "import", "in", "is", "lambda",
                "nonlocal", "not", "or", "pass", "raise", "return", "try", "while", "with", "yield"), "kw"),
        (r"(?<=\bdef )\w+|(?<=\bclass )\w+", "fn"), (NUM, "num")),
    "toml": _lexer(
        (r"#[^\n]*", "com"), (r"^[ \t]*\[\[?[^\]\n]+\]\]?", "kw"), (r'"""(?:.|\n)*?"""', "str"), (STR, "str"),
        (r"^[ \t]*[\w.-]+(?=[ \t]*=)", "key"), (_words("true", "false"), "const"), (NUM, "num")),
    "gdscript": _lexer(
        (r"#[^\n]*", "com"), (r'[&^]?(?:' + STR + ")", "str"), (r"@\w+", "const"), (r"\$[\w/%]+", "const"),
        (_words("true", "false", "null", "self", "PI", "INF"), "const"),
        (_words("and", "as", "await", "break", "class", "class_name", "const", "continue", "elif", "else", "enum",
                "extends", "for", "func", "if", "in", "is", "match", "not", "or", "pass", "return", "signal",
                "static", "super", "var", "while", "preload"), "kw"),
        (r"(?<=\bfunc )\w+", "fn"), (NUM, "num")),
    "lua": _lexer(
        (r"--\[\[(?:.|\n)*?\]\]|--[^\n]*", "com"), (STR, "str"), (_words("true", "false", "nil"), "const"),
        (_words("and", "break", "do", "else", "elseif", "end", "for", "function", "goto", "if", "in", "local",
                "not", "or", "repeat", "return", "then", "until", "while"), "kw"),
        (r"(?<=\bfunction )[\w.:]+", "fn"), (NUM, "num")),
    "js": _lexer(
        (r"//[^\n]*|/\*(?:.|\n)*?\*/", "com"), (STR + r"|`(?:[^`\\]|\\.)*`", "str"),
        (_words("true", "false", "null", "undefined", "this"), "const"),
        (_words("async", "await", "break", "case", "catch", "class", "const", "continue", "default", "delete",
                "do", "else", "export", "extends", "finally", "for", "from", "function", "if", "import", "in",
                "instanceof", "let", "new", "of", "return", "static", "switch", "throw", "try", "typeof", "var",
                "while", "yield"), "kw"),
        (r"(?<=\bfunction )\w+|(?<=\bclass )\w+|\b\w+(?=\()", "fn"), (NUM, "num")),
    "css": _lexer(
        (r"/\*(?:.|\n)*?\*/", "com"), (STR, "str"), (r"@[\w-]+", "kw"), (r"#[0-9a-fA-F]{3,8}\b", "num"),
        (r"(?<=[{;\s])[\w-]+(?=\s*:[^:])", "key"), (r"-?\d+\.?\d*(?:px|em|rem|%|ms|s|deg|vh|vw|fr)?\b", "num"),
        (r"[.#][\w-]+", "fn")),
    "html": _lexer(
        (r"<!--(?:.|\n)*?-->", "com"), (r"</?[A-Za-z][\w-]*", "kw"), (r"/?>", "kw"),
        (r"[\w:-]+(?==)", "key"), (STR, "str")),
}


def highlight(code: str, lang: str) -> str:
    fn = HIGHLIGHT.get(lang)
    return fn(code) if fn else html.escape(code)


def render_code(block: dict) -> str:
    code, lang = block["text"], block["lang"]
    sys_font = " sys" if BOX_DRAWING.search(code) else ""
    lines = code.split("\n")
    first = next((l for l in lines if l.strip()), "")
    if lang == "bash" and first.startswith("$ "):
        # terminal transcript: "$ " lines are commands (with their "\" continuations), the rest is output
        out, commands, in_cmd = [], [], False
        for l in lines:
            if l.startswith("$ "):
                commands.append(l[2:])
                in_cmd = l.rstrip().endswith("\\")
                out.append(f'<span class="ps">$ </span><span class="cmd">{highlight(l[2:], "bash")}</span>')
            elif in_cmd:
                commands[-1] += "\n" + l
                in_cmd = l.rstrip().endswith("\\")
                out.append(f'<span class="cmd">{highlight(l, "bash")}</span>')
            else:
                # JSON reports are highlighted; any other output stays plain
                shown = highlight(l, "json") if l.lstrip().startswith(("{", "[", "}", "]", '"', "...")) else html.escape(l)
                out.append(f'<span class="out">{shown}</span>' if l else "")
        copy = html.escape("\n".join(commands), quote=True)
        return (f'<div class="term{sys_font}"><div class="term-head px"><span class="dots" aria-hidden="true">'
                f'<i></i><i></i><i></i></span><span class="title">terminal</span>'
                f'<button class="copy-btn" type="button" data-copy="{copy}" aria-label="Copy the commands">Copy</button></div>'
                f'<pre tabindex="0"><code>{chr(10).join(out)}</code></pre></div>')
    return (f'<div class="code{sys_font}"><div class="code-head px"><span class="lang">{html.escape(lang)}</span>'
            f'<button class="copy-btn" type="button" data-copy aria-label="Copy the code">Copy</button></div>'
            f'<pre tabindex="0"><code>{highlight(code, lang)}</code></pre></div>')


# =============================================================================== pages

def image_size(path: Path) -> tuple[int, int] | None:
    """Width and height of a PNG or GIF, read from its header."""
    try:
        with path.open("rb") as f:
            head = f.read(32)
    except OSError:
        return None
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return struct.unpack(">II", head[16:24])
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return struct.unpack("<HH", head[6:10])
    return None


# The manual shows two kinds of image. Pixel art (sprites, sheets, atlases) is drawn 1:1 with
# nearest-neighbor sampling and scrolls sideways when it is wider than the column, because scaling
# it by a fraction would smear the pixels. Screenshots of the Studio or any other UI are scaled
# smoothly to fit the column and open at full size on click. A screenshot is recognized by where
# it lives: a `studio` or `screenshots` folder, or a file named `studio-*` / `screenshot-*`.
UI_SHOT_DIRS = {"studio", "screenshots"}
UI_SHOT_PREFIXES = ("studio-", "screenshot-")


def is_ui_screenshot(rel: str) -> bool:
    parts = posixpath.normpath(rel).split("/")
    return bool(UI_SHOT_DIRS.intersection(parts[:-1])) or parts[-1].startswith(UI_SHOT_PREFIXES)


class Page:
    def __init__(self, src: Path, problems: Problems):
        self.src = src
        self.rel = src.relative_to(SRC).as_posix()                    # e.g. guides/animation.md
        self.url = self.rel[:-3] + ".html"                            # e.g. guides/animation.html
        self.section = self.rel.split("/")[0] if "/" in self.rel else None
        self.listed = not any(part.startswith("_") for part in self.rel.split("/"))
        self.meta: dict[str, str] = {}
        self.order = 0
        self.anchors: set[str] = set()
        self.toc: list[tuple[int, str, str]] = []                     # (level, id, plain text)
        self.h1: str | None = None
        text = src.read_text(encoding="utf-8").replace("\r\n", "\n")
        lines = text.split("\n")
        body_start = 0
        if lines and lines[0].strip() == "---":
            try:
                end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
            except StopIteration:
                problems.error(self.rel, 1, "frontmatter is never closed with ---")
                end = 0
            for k, raw in enumerate(lines[1:end], start=2):
                if not raw.strip():
                    continue
                if ":" not in raw:
                    problems.error(self.rel, k, f"frontmatter line is not `key: value`: {raw!r}")
                    continue
                key, value = raw.split(":", 1)
                value = value.strip()
                if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
                    value = value[1:-1]
                self.meta[key.strip()] = value
            body_start = end + 1 if end else 0
        else:
            problems.error(self.rel, 1, "missing frontmatter (the page must start with ---)")
        for key in ("title", "summary", "order"):
            if not self.meta.get(key):
                problems.error(self.rel, 1, f"frontmatter is missing `{key}`")
        try:
            self.order = int(self.meta.get("order", "0"))
        except ValueError:
            problems.error(self.rel, 1, f"frontmatter `order` is not an integer: {self.meta.get('order')!r}")
        self.title = self.meta.get("title") or src.stem.replace("-", " ").title()
        self.summary = self.meta.get("summary", "")
        self.blocks = parse_blocks(lines[body_start:], body_start + 1, self.rel, problems)
        if self.blocks and self.blocks[0]["t"] == "hr":
            problems.warn(self.rel, self.blocks[0]["line"], "horizontal rule directly after the frontmatter")

        # headings: ids, table of contents, H1 rules
        plain = Inline(None, self.rel, problems, plain=True)
        used: dict[str, int] = {}
        h1s, prev_level = [], 1
        for block in self.walk(self.blocks):
            if block["t"] != "heading":
                continue
            block["plain"] = plain.render(block["text"]).strip()
            block["id"] = slugify(block["plain"], used)
            self.anchors.add(block["id"])
            if block["level"] == 1:
                h1s.append(block)
            elif block["level"] in (2, 3):
                self.toc.append((block["level"], block["id"], block["plain"]))
            if block["level"] > prev_level + 1:
                problems.warn(self.rel, block["line"], f"heading jumps from level {prev_level} to {block['level']}")
            prev_level = block["level"]
        if len(h1s) != 1:
            problems.error(self.rel, h1s[1]["line"] if len(h1s) > 1 else None,
                           f"page has {len(h1s)} H1 headings; the contract requires exactly one")
        if h1s:
            self.h1 = h1s[0]["plain"]
            if self.meta.get("title") and self.h1 != self.meta["title"]:
                problems.warn(self.rel, h1s[0]["line"], f"H1 {self.h1!r} differs from the frontmatter title {self.meta['title']!r}")

    @staticmethod
    def walk(blocks):
        for block in blocks:
            yield block
            if block["t"] in ("quote", "callout"):
                yield from Page.walk(block["blocks"])
            elif block["t"] == "list":
                for item in block["items"]:
                    yield from Page.walk(item["blocks"])


class Site:
    def __init__(self, out: Path, problems: Problems):
        self.out = out
        self.problems = problems
        self.pages: dict[str, Page] = {}
        self.assets: set[str] = set()         # files under docs/manual to copy (images)
        self.sections: list[dict] = []
        self.home = "index.md"
        self.version = ""
        m = re.search(r'__version__\s*=\s*"([^"]+)"', (ROOT / "mode8" / "__init__.py").read_text()) \
            if (ROOT / "mode8" / "__init__.py").exists() else None
        if m:
            self.version = m.group(1)
        self.wordmark = ""
        mark = SITE / "brand" / "wordmark.svg"
        if mark.exists():
            svg = mark.read_text().strip()
            svg = re.sub(r' width="\d+" height="\d+"', "", svg, count=1)
            self.wordmark = svg.replace('role="img"', 'aria-hidden="true" focusable="false"').replace("<title>Mode 8</title>", "")

    # ---------------------------------------------------------------- loading

    def load(self) -> None:
        cfg_path = SRC / "sections.json"
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            self.problems.error("sections.json", None, f"cannot read: {exc}")
            cfg = {"sections": []}
        self.home = cfg.get("home", "index.md")
        known = set()
        for path in sorted(SRC.rglob("*.md")):
            rel = path.relative_to(SRC).as_posix()
            parts = rel.split("/")
            if any(p.startswith("_") for p in parts[:-1]):
                continue                                              # _tools/ and friends: not pages
            if parts[-1].startswith("_") and len(parts) > 1:
                continue                                              # only top-level _*.md are built (unlisted)
            self.pages[rel] = Page(path, self.problems)
        for entry in cfg.get("sections", []):
            pages = sorted((p for p in self.pages.values() if p.section == entry["dir"] and p.listed),
                           key=lambda p: (p.order, p.rel))
            known.add(entry["dir"])
            self.sections.append({"dir": entry["dir"], "title": entry.get("title", entry["dir"]), "pages": pages})
            orders: dict[int, str] = {}
            for p in pages:
                if p.order in orders:
                    self.problems.warn(p.rel, 1, f"`order: {p.order}` is also used by {orders[p.order]}")
                orders[p.order] = p.rel
        for page in self.pages.values():
            if page.listed and page.section and page.section not in known:
                self.problems.warn(page.rel, None, f"folder `{page.section}/` is not in sections.json; page is unlisted")
                page.listed = False
        if self.home not in self.pages:
            self.problems.error("sections.json", None, f"home page {self.home!r} does not exist")
        self.order = ([self.pages[self.home]] if self.home in self.pages else []) + \
            [p for s in self.sections for p in s["pages"]]

    # ---------------------------------------------------------------- link resolution

    def relurl(self, page: Page, target_url: str) -> str:
        return posixpath.relpath(target_url, posixpath.dirname(page.url) or ".")

    def resolver(self, page: Page):
        def resolve(kind: str, target: str, line: int | None, inner: str) -> str:
            if kind == "image":
                return self.image(page, target, line, inner)
            if not target:
                self.problems.error(page.rel, line, "link has an empty target")
                return inner
            if re.match(r"^[a-z][a-z0-9+.-]*:", target, re.I):
                if not target.lower().startswith(("https://", "http://", "mailto:")):
                    self.problems.warn(page.rel, line, f"unusual link scheme: {target}")
                return f'<a href="{html.escape(target, quote=True)}" rel="noopener">{inner}</a>'
            path, _, anchor = target.partition("#")
            if not path:
                if anchor not in page.anchors:
                    self.problems.error(page.rel, line, f"link to missing anchor #{anchor}")
                return f'<a href="#{html.escape(anchor, quote=True)}">{inner}</a>'
            resolved = posixpath.normpath(posixpath.join(posixpath.dirname(page.rel), path))
            if resolved in self.pages:
                dest = self.pages[resolved]
                if anchor and anchor not in dest.anchors:
                    self.problems.error(page.rel, line, f"link to missing anchor {resolved}#{anchor}")
                href = self.relurl(page, dest.url) + (f"#{anchor}" if anchor else "")
                return f'<a href="{html.escape(href, quote=True)}">{inner}</a>'
            if resolved.startswith("../"):
                # outside docs/manual: a file in the repository, linked on GitHub
                repo_path = posixpath.normpath(posixpath.join("docs/manual", resolved))
                if not repo_path.startswith("..") and (ROOT / repo_path).exists():
                    href = BLOB_URL + repo_path + (f"#{anchor}" if anchor else "")
                    return f'<a href="{html.escape(href, quote=True)}" rel="noopener">{inner}</a>'
            elif (SRC / resolved).is_file() and not resolved.endswith(".md"):
                self.assets.add(resolved)
                return f'<a href="{html.escape(self.relurl(page, resolved), quote=True)}">{inner}</a>'
            self.problems.error(page.rel, line, f"broken link: {target}")
            return f'<a class="broken" href="{html.escape(target, quote=True)}">{inner}</a>'
        return resolve

    def image(self, page: Page, target: str, line: int | None, alt: str) -> str:
        if re.match(r"^[a-z][a-z0-9+.-]*:", target, re.I):
            self.problems.error(page.rel, line, f"image must be a local file, not {target}")
            return ""
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(page.rel), target))
        file = SRC / resolved
        if resolved.startswith("..") or not file.is_file():
            self.problems.error(page.rel, line, f"missing image: {target}")
            return f'<span class="broken">[missing image: {html.escape(target)}]</span>'
        self.assets.add(resolved)
        size = image_size(file)
        dims = f' width="{size[0]}" height="{size[1]}"' if size else ""
        if not alt.strip():
            self.problems.warn(page.rel, line, f"image has no alt text: {target}")
        src = html.escape(self.relurl(page, resolved), quote=True)
        if is_ui_screenshot(resolved):
            # A browser screenshot: scaled smoothly to the column, and a link to the full-size file
            # (manual.js turns the link into a zoom overlay; without JS it just opens the image).
            return (f'<a class="zoom" href="{src}" aria-label="Open the screenshot at full size">'
                    f'<img class="ui-shot" src="{src}" alt="{html.escape(alt, quote=True)}"{dims}'
                    f' loading="lazy" decoding="async"></a>')
        return (f'<img class="pixel-shot" src="{src}"'
                f' alt="{html.escape(alt, quote=True)}"{dims} loading="lazy" decoding="async">')

    # ---------------------------------------------------------------- rendering

    def render_blocks(self, blocks: list[dict], inline: Inline, tight: bool = False) -> str:
        out = []
        for b in blocks:
            t = b["t"]
            if t == "heading":
                level = min(b["level"], 6)
                text = inline.render(b["text"], b["line"])
                if level == 1:
                    out.append(f'<h1 id="{b["id"]}">{text}</h1>')
                else:
                    out.append(f'<h{level} id="{b["id"]}">{text}<a class="anchor" href="#{b["id"]}" '
                               f'aria-label="Link to this section: {html.escape(b["plain"], quote=True)}">#</a></h{level}>')
            elif t == "para":
                text = inline.render(b["text"], b["line"])
                if re.fullmatch(r'\s*<img class="pixel-shot"[^>]*>\s*', text):
                    out.append(f'<figure class="shot screen">{text.strip()}</figure>')
                elif re.fullmatch(r'\s*<a class="zoom"[^>]*><img class="ui-shot"[^>]*></a>\s*', text):
                    out.append(f'<figure class="shot ui">{text.strip()}</figure>')
                else:
                    out.append(text if tight else f"<p>{text}</p>")
            elif t == "code":
                out.append(render_code(b))
            elif t == "hr":
                out.append("<hr>")
            elif t == "quote":
                out.append(f"<blockquote>{self.render_blocks(b['blocks'], inline)}</blockquote>")
            elif t == "callout":
                kind = b["kind"].lower()
                out.append(f'<div class="callout {kind}" role="note"><p class="callout-title px">{CALLOUTS[b["kind"]]}</p>'
                           f'{self.render_blocks(b["blocks"], inline)}</div>')
            elif t == "list":
                tag = "ol" if b["ordered"] else "ul"
                start = f' start="{b["start"]}"' if b["ordered"] and b["start"] not in (None, 1) else ""
                items = []
                for item in b["items"]:
                    simple = b["tight"] and all(x["t"] in ("para", "list") for x in item["blocks"])
                    items.append(f"<li>{self.render_blocks(item['blocks'], inline, tight=simple)}</li>")
                out.append(f"<{tag}{start}>" + "".join(items) + f"</{tag}>")
            elif t == "table":
                def cell(tag: str, text: str, align: str) -> str:
                    style = f' style="text-align:{align}"' if align else ""
                    scope = ' scope="col"' if tag == "th" else ""
                    return f"<{tag}{scope}{style}>{inline.render(text, b['line'])}</{tag}>"
                head = "".join(cell("th", c, a) for c, a in zip(b["header"], b["aligns"]))
                rows = "".join("<tr>" + "".join(cell("td", c, a) for c, a in zip(r, b["aligns"])) + "</tr>"
                               for r in b["rows"])
                out.append('<div class="table-wrap" tabindex="0" role="region" aria-label="Table">'
                           f"<table><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table></div>")
        return ("" if tight else "\n").join(out)

    def nav_html(self, page: Page) -> str:
        home = self.pages.get(self.home)
        out = ['<ul class="nav-root">']
        if home:
            cur = ' aria-current="page"' if page is home else ""
            out.append(f'<li><a class="nav-home" href="{self.relurl(page, home.url)}"{cur}>Manual home</a></li>')
        out.append("</ul>")
        for section in self.sections:
            if not section["pages"]:
                continue
            out.append(f'<h2 class="px">{html.escape(section["title"])}</h2><ul>')
            for p in section["pages"]:
                cur = ' aria-current="page"' if p is page else ""
                out.append(f'<li><a href="{self.relurl(page, p.url)}" title="{html.escape(p.summary, quote=True)}"{cur}>'
                           f'{html.escape(p.title)}</a></li>')
            out.append("</ul>")
        return "".join(out)

    def toc_html(self, page: Page) -> str:
        if len(page.toc) < 2:
            return ""
        items = "".join(f'<li class="l{level}"><a href="#{anchor}">{html.escape(text)}</a></li>'
                        for level, anchor, text in page.toc)
        return f"<ol>{items}</ol>"

    def page_html(self, page: Page, site: str) -> str:
        inline = Inline(self.resolver(page), page.rel, self.problems)
        body = self.render_blocks(page.blocks, inline)
        summary = f'<p class="summary">{inline.render(page.summary)}</p>' if page.summary else ""
        # the summary sits right under the H1
        body = re.sub(r"(<h1 [^>]*>.*?</h1>)", lambda m: m.group(1) + "\n" + summary, body, count=1, flags=re.S) \
            if "<h1 " in body else summary + body
        root = self.relurl(page, "index.html")[:-len("index.html")] or "./"         # manual root, relative
        home = self.pages.get(self.home)
        section_title = next((s["title"] for s in self.sections if s["dir"] == page.section), None)
        crumbs = [f'<a href="{self.relurl(page, home.url) if home else "#"}">Manual</a>']
        if section_title:
            crumbs.append(f"<span>{html.escape(section_title)}</span>")
        idx = self.order.index(page) if page in self.order else -1
        prev = self.order[idx - 1] if idx > 0 else None
        nxt = self.order[idx + 1] if 0 <= idx < len(self.order) - 1 else None
        pager = ['<nav class="pager" aria-label="Previous and next page">']
        pager.append(f'<a class="prev" href="{self.relurl(page, prev.url)}"><span class="px">Previous</span>'
                     f'<b>{html.escape(prev.title)}</b></a>' if prev else "<span></span>")
        pager.append(f'<a class="next" href="{self.relurl(page, nxt.url)}"><span class="px">Next</span>'
                     f'<b>{html.escape(nxt.title)}</b></a>' if nxt else "<span></span>")
        pager.append("</nav>")
        toc = self.toc_html(page)
        title = page.title if page.rel == self.home else f"{page.title} - Mode 8 Manual"
        robots = "" if page.listed else '<meta name="robots" content="noindex">\n'
        version = f'<span class="chip px ver">v{html.escape(self.version)}</span>' if self.version else ""
        return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<meta name="description" content="{html.escape(page.summary, quote=True)}">
<meta name="color-scheme" content="dark light">
{robots}<link rel="icon" href="{site}brand/favicon.ico" sizes="any">
<link rel="icon" href="{site}brand/favicon.svg" type="image/svg+xml">
<link rel="stylesheet" href="{site}assets/css/mode8.css">
<link rel="stylesheet" href="{site}assets/css/manual.css">
<script src="{site}assets/js/theme.js"></script>
</head>
<body class="manual" data-root="{root}">
<a class="skip-link" href="#main">Skip to content</a>
<header class="site-header wide">
  <div class="wrap">
    <a class="brand" href="{site}index.html" aria-label="Mode 8 home">{self.wordmark}</a>
    <a class="brand-sub px" href="{self.relurl(page, home.url) if home else '#'}">Manual</a>
    {version}
    <div class="search" role="search">
      <label class="sr-only" for="search-input">Search the manual</label>
      <input id="search-input" type="search" placeholder="Search the manual" autocomplete="off" spellcheck="false"
             role="combobox" aria-expanded="false" aria-controls="search-results" aria-autocomplete="list">
      <kbd class="search-key" aria-hidden="true">/</kbd>
      <div class="search-results" id="search-results" role="listbox" aria-label="Search results" hidden></div>
    </div>
    <nav class="nav" aria-label="Site">
      <a class="nav-wide" href="{site}index.html">Home</a>
      <a class="nav-wide ext" href="{REPO_URL}" rel="noopener">GitHub</a>
    </nav>
    <button class="icon-btn theme-toggle" type="button" data-theme-toggle aria-label="Switch theme">
      <svg class="moon" viewBox="0 0 8 8" shape-rendering="crispEdges" aria-hidden="true"><path fill="currentColor" d="M3 0h3v1H3zM2 1h2v1H2zM1 2h2v3H1zM2 5h2v1H2zM3 6h3v1H3zM6 5h1v1H6zM4 5h2v1H4z"/></svg>
      <svg class="sun" viewBox="0 0 9 9" shape-rendering="crispEdges" aria-hidden="true"><path fill="currentColor" d="M3 3h3v3H3zM4 0h1v2H4zM4 7h1v2H4zM0 4h2v1H0zM7 4h2v1H7zM1 1h1v1H1zM7 1h1v1H7zM1 7h1v1H1zM7 7h1v1H7z"/></svg>
    </button>
    <a class="icon-btn menu-btn" href="#doc-nav" data-menu aria-label="Open the page list" aria-expanded="false" aria-controls="doc-nav">
      <svg viewBox="0 0 7 7" shape-rendering="crispEdges" aria-hidden="true"><path fill="currentColor" d="M0 0h7v1H0zM0 3h7v1H0zM0 6h7v1H0z"/></svg>
    </a>
  </div>
</header>
<div class="doc-layout">
  <nav class="doc-nav" id="doc-nav" aria-label="Manual pages">
    {self.nav_html(page)}
  </nav>
  <main class="doc-main" id="main">
    <p class="crumbs px">{' <i aria-hidden="true">/</i> '.join(crumbs)}</p>
    {f'<details class="toc-inline"><summary class="px">On this page</summary>{toc}</details>' if toc else ''}
    <article class="doc">
{body}
    </article>
    <footer class="doc-foot">
      <a class="edit" href="{EDIT_URL}{page.rel}" rel="noopener">Edit this page on GitHub</a>
      {''.join(pager)}
      <p class="fineprint">Mode 8{' ' + html.escape(self.version) if self.version else ''} manual. Toolkit AGPL-3.0-only; templates and ArtKit MIT. <a href="{site}index.html">mode8 home</a></p>
    </footer>
  </main>
  <aside class="doc-toc" aria-label="On this page">
    {f'<h2 class="px">On this page</h2>{toc}' if toc else ''}
  </aside>
</div>
<script src="{site}assets/js/manual.js"></script>
</body>
</html>
"""

    # ---------------------------------------------------------------- search index

    def plain_text(self, blocks: list[dict], plain: Inline) -> str:
        parts = []
        for b in blocks:
            t = b["t"]
            if t == "para":
                parts.append(plain.render(b["text"]))
            elif t == "code":
                parts.append(b["text"])
            elif t in ("quote", "callout"):
                parts.append(self.plain_text(b["blocks"], plain))
            elif t == "list":
                parts.extend(self.plain_text(item["blocks"], plain) for item in b["items"])
            elif t == "table":
                parts.append(" ".join(plain.render(c) for c in b["header"]))
                parts.extend(" ".join(plain.render(c) for c in row) for row in b["rows"])
        return re.sub(r"\s+", " ", " ".join(parts)).strip()

    def search_index(self) -> list[dict]:
        """One entry per page section (split at ## and ###), in reading order."""
        entries = []
        for page in self.order:
            plain = Inline(None, page.rel, Problems(), plain=True)
            section_title = next((s["title"] for s in self.sections if s["dir"] == page.section), "Manual")
            chunks: list[tuple[str, str, list[dict]]] = [("", "", [])]
            for b in page.blocks:
                if b["t"] == "heading":
                    if b["level"] in (2, 3):
                        chunks.append((b["id"], b["plain"], []))
                    continue
                chunks[-1][2].append(b)
            for anchor, heading, blocks in chunks:
                text = self.plain_text(blocks, plain)
                if not anchor:
                    text = (page.summary + " " + text).strip()
                elif not text:
                    continue
                entries.append({"u": page.url + (f"#{anchor}" if anchor else ""), "p": page.title,
                                "h": heading, "s": section_title, "x": text})
        return entries

    # ---------------------------------------------------------------- output

    def write(self) -> int:
        out = self.out
        if out.exists():
            if not (out / MARKER).exists() and any(out.iterdir()):
                sys.exit(f"refusing to overwrite {out}: it is not empty and was not created by build_manual.py")
            shutil.rmtree(out)
        out.mkdir(parents=True)
        (out / MARKER).write_text("Generated by site/tools/build_manual.py from docs/manual. Do not edit.\n")
        count = 0
        for page in sorted(self.pages.values(), key=lambda p: p.rel):
            dest = out / page.url
            dest.parent.mkdir(parents=True, exist_ok=True)
            site_root = os.path.relpath(SITE, dest.parent).replace(os.sep, "/") + "/"      # e.g. "../../"
            dest.write_text(self.page_html(page, site_root), encoding="utf-8")
            count += 1
        for rel in sorted(self.assets):
            dest = out / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(SRC / rel, dest)
        index = json.dumps(self.search_index(), ensure_ascii=False, separators=(",", ":"))
        (out / "search-index.json").write_text(index + "\n", encoding="utf-8")
        # the same index as a script, so search also works when the manual is opened from file://
        (out / "search-index.js").write_text(f"window.M8_SEARCH={index};\n", encoding="utf-8")
        return count


def main() -> None:
    global SRC
    ap = argparse.ArgumentParser(description="Build the Mode 8 manual from docs/manual into static HTML.")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT, help="output directory (default: site/manual)")
    ap.add_argument("--src", type=Path, default=SRC, help="manual source directory (default: docs/manual)")
    ap.add_argument("--check", action="store_true", help="exit 1 on broken links, anchors, images, frontmatter or H1 errors")
    ap.add_argument("--strict", action="store_true", help="with --check: also fail on warnings")
    ap.add_argument("--quiet", action="store_true", help="print only the summary line")
    args = ap.parse_args()

    SRC = args.src.resolve()
    problems = Problems()
    site = Site(args.out.resolve(), problems)
    site.load()
    count = site.write()
    if not args.quiet:
        for msg in problems.errors:
            print(f"error: {msg}", file=sys.stderr)
        for msg in problems.warnings:
            print(f"warning: {msg}", file=sys.stderr)
    failed = bool(problems.errors) or (args.strict and bool(problems.warnings))
    print(json.dumps({"ok": not (args.check and failed), "out": str(args.out), "pages": count,
                      "listed": len(site.order), "images": len(site.assets),
                      "errors": len(problems.errors), "warnings": len(problems.warnings)}))
    if args.check and failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
