# Mode 8 brand kit

Everything here is used by the website (`site/index.html`) and the manual (`site/manual/`), and is meant to be reused as is: social posts, release notes, talks, stickers.

One rule above all the others: **every piece of pixel art shown under the Mode 8 name is real Mode 8 output**, at an integer scale, never retouched. The logo follows that rule too.

## The idea

The SNES picture processor had background Modes 0 to 7. Mode 8 is the one after: the mode Nintendo never shipped, built for the way pixel art gets made now, with local models, coding agents and a human who still wants the last word on every pixel.

So the brand is a calm, modern tool page that happens to be fluent in 16-bit. Professional first; the retro is seasoning.

## Logo

The mark is a keycap with an 8 on it. It was made with Mode 8:

- the key is the `rounded` button from `mode8 ui`, 15x16 px, in the four-color palette `mode8_brand.gpl`;
- the 8 (and the letters of MODE) are glyphs of the built-in 5x7 font from `mode8 font`.

`python site/tools/make_brand.py` rebuilds every file below from those two commands. Do not redraw the logo by hand; change the palette or the script.

| File | Use |
| :--- | :--- |
| `wordmark.svg` | Primary logo. The letters use `currentColor`, so it follows the text color of whatever it sits in. |
| `wordmark-on-dark.svg` / `.png` (`@2x`, `@4x`, `@8x`) | Light letters, for dark backgrounds. |
| `wordmark-on-light.svg` / `.png` (`@2x`, `@4x`, `@8x`) | Dark letters, for light backgrounds. |
| `mark.svg`, `mark.png` (15x16, native), `mark-32/64/128/256/512.png` | The key alone, on a square canvas: avatars, app icons. |
| `favicon.ico` (16, 32, 48), `favicon.svg`, `apple-touch-icon.png` (180) | Browser and home-screen icons. |
| `og-card.png` (1200x630) | Social card. Source: `src/og-card.html`, rendered by `make_brand.py --og-card`. |
| `mode8_brand.gpl` | The logo's palette, in the format every `--palette` flag accepts. |

Logo rules:

- **Integer scales only.** The native wordmark is 65x16 px. Show it at 1x, 2x, 3x... and with nearest-neighbor scaling (`image-rendering: pixelated`). The SVGs are safe at any size that keeps pixels square and whole.
- **Clear space:** one key-width (15 px at 1x) on every side.
- **Minimum size:** 1x for the mark (16 px), 2x for the wordmark (130x32).
- **Backgrounds:** Ink (`#0d0f18`), Paper (`#f6f3ea`), or a flat color with enough contrast for the black key outline to read. Not on photographs or busy art.
- **Do not** recolor the letters outside Ink / Paper text colors, add glows or shadows, rotate it, stretch it, or smooth it.
- **The one sanctioned trick:** the key may wear another bundled Mode 8 palette (the site's logo does this on hover). Take the shadow, body and highlight from one real palette, in lightness order.

## Color

The palette comes from the Studio's own interface, so the site, the manual and the tool look like one thing.

### Brand constants

| Token | Hex | Role |
| :--- | :--- | :--- |
| Mint | `#5ee6c8` | The brand color. Primary buttons, the key, "this is the good path". |
| Mint Ink | `#06231d` | Text on Mint. |
| Coral | `#ff6b5e` | Errors, failed checks, exit codes 2 and 3. |
| Amber | `#ffb84d` | Warnings, exit code 1, "experimental". |
| Blue | `#5c9dff` | Information, the agent in human/agent diagrams. |
| Screen | `#080818` | The backdrop behind pixel art, in both themes. Art is always shown on a dark "display". |

Four accents, used one at a time. Mint leads; the other three carry meaning (status, section tags) and are never decoration for its own sake. A happy accident worth keeping: green, red, yellow and blue are also the four face-button colors of the console the name nods to.

### Themes

| Role | Dark (default) | Light |
| :--- | :--- | :--- |
| Background | Ink `#0d0f18` | Paper `#f6f3ea` |
| Raised surface | `#121522` | `#fffdf7` |
| Sunken / hover | `#181c2c` | `#ece8db` |
| Hairline | `#232842` | `#ddd7c7` |
| Strong line | `#323a5c` | `#beb7a4` |
| Text | `#e3e6f3` | `#171a26` |
| Secondary text | `#aab1cc` | `#434960` |
| Tertiary text | `#8089ab` | `#5d6480` |
| Accent text and links | Mint `#5ee6c8` | Deep Mint `#0a6654` |
| Coral / Amber / Blue as text | `#ff8b80` / `#ffc266` / `#8ab8ff` | `#b32a20` / `#855400` / `#1d57c2` |

Mint is too light to be text on Paper, so links and small accents use Deep Mint there. Mint itself stays for fills with Mint Ink text on top.

Every text pairing above meets WCAG AA (4.5:1 or better); the tightest are tertiary text on a sunken surface (4.9:1 dark, 4.8:1 light). Terminals stay dark in both themes: a terminal is a terminal.

All of this lives as CSS custom properties at the top of `site/assets/css/mode8.css`. Reuse the variables, not the hex values.

## Type

Three families, all SIL Open Font License 1.1, all self-hosted in `site/assets/fonts/` with their license files. The site loads no fonts (or anything else) from another origin.

| Family | Role | Notes |
| :--- | :--- | :--- |
| **Departure Mono** (Helena Zhang) | Pixel voice: the hero headline, section tags, stat numbers, small labels. | A true bitmap-style face on an 11 px grid. Use it at 11, 22, 33 or 44 px only, so every stroke lands on whole pixels. Small labels are 11 px, uppercase, letter-spacing 0.04em. |
| **Atkinson Hyperlegible Next** (Braille Institute) | Everything you actually read: body, headings, navigation. | Variable, 200 to 800. Body 400 at 17 px / 1.6; headings 700 with -0.015em tracking. |
| **Atkinson Hyperlegible Mono** (Braille Institute) | Code, commands, JSON. | Variable. 14 px / 1.6 in blocks. |

Departure Mono is the seasoning. One pixel headline per screen is plenty; never set a paragraph in it.

## Pixel art

- Nearest-neighbor, integer scale, always: `image-rendering: pixelated`, and sizes that are whole multiples of the native pixels. If a sprite does not fit at 2x, show it at 1x; do not show it at 1.5x.
- Always on Screen (`#080818`) or the checker backdrop, in both themes. Sprites are drawn with a black outer outline for dark game backgrounds.
- Say where it came from. Captions name the command (`--art-type scene`, `mode8 recolor`, `mode8 fx`) and the palette.
- Real output only. If something would make a better picture but Mode 8 did not make it, it does not go in. `site/tools/make_showcase.py` regenerates every image and every terminal block on the site from real runs.
- The critter: the small orange slime (`assets/showcase/slime_atlas.png`) is the unofficial mascot. It sits, bobs, and flares when poked. It does not talk.

## Voice and tone

Friendly, plain, precise. A senior engineer who likes their job, explaining it to a peer.

- **Short sentences. Concrete nouns.** "Draft a pose, generate the sprite, animate it without one boiling pixel."
- **Say what it does, then prove it.** A claim sits next to a command, a real report, or a demo that runs on the real export.
- **Second person.** "You approve one master sprite."
- **Dry wit, small doses.** The Mode 7 joke is the seed: "3 bits. 8 does not fit. Shipped anyway." One wink per section at most, and never where someone is trying to fix a problem (errors, install steps, reference pages stay straight).
- **Honest about edges.** Unity export is experimental and says so. The knight fails silhouette lint and the site shows the failing report. That honesty is part of the brand.
- **Numbers come from `mode8 schema`,** not from memory: 26 commands, 28 MCP tools, 45 Studio routes, 16 palettes, as of 1.0.0.

| Write this | Not this |
| :--- | :--- |
| Animation without the boil | Revolutionary AI-powered animation |
| Runs on your GPU. No account. | Seamless cloud-free experience |
| `mode8 lint` says the shape drifted | Our advanced quality engine detected an issue |
| Unity is experimental; the layout may change | Unity support (beta!!) |

Never: testimonials, logos of companies, made-up statistics, "blazingly", emoji in product copy, exclamation marks in headings.

Naming: **Mode 8** in prose (two words, capital M); `mode8` only for the command, the package and code. **Mode 8 Studio** for the editor. The contract is "the v1 contract".

## Trademarks

Mode 8 is an independent open-source project. It is not affiliated with or endorsed by Nintendo. "SNES" and "Super Nintendo" are Nintendo trademarks, used only to explain the name. Do not use Nintendo logos, console artwork, or any existing game's characters in Mode 8 material.

## Short copy bank

- **Tagline:** The SNES had Modes 0-7. This is Mode 8.
- **One line:** An offline, agent-first pixel-art studio and pipeline.
- **One paragraph:** Mode 8 is an open-source pixel-art studio and pipeline that runs entirely on your machine. Draft a pose, generate the sprite with local open-weight models, animate it without frame-to-frame boiling, and export it for Godot 4, PixiJS, Phaser, LÖVE or plain CSS. Coding agents and human artists edit the same files through one undo journal.
- **Sign-off:** Go make something small and square.
