---
title: Bundled Palettes
summary: Every palette that ships with Mode 8, with each color's hex value.
order: 90
---

# Bundled Palettes

Mode 8 ships **17 palettes** that you can use anywhere a palette is accepted, by name: `--palette nes_crimson_hero`, `default_palette` in `mode8.toml`, MCP `palette`, Studio's palette picker. Why palettes matter so much in Mode 8 is explained in [Palettes](../make/palettes.md).

> [!NOTE]
> This page is generated from the bundled `.gpl` files (the `mode8://palettes` resource) by `docs/manual/_tools/gen_reference.py`. To change it, change Mode 8 (or the prose in the generator) and run the generator with `--write`; a test fails when this page is out of date.

## Using a bundled palette

```bash
mode8 draft knight_right --palette nes_crimson_hero --out knight.png
mode8 lint knight.png --palette nes_crimson_hero
```

> [!TIP]
> None of these palettes contains pure black (`#000000`), on purpose. Mode 8 reserves it for the 1px outer outline: `lint` accepts `#000000` on the outline by default and flags it inside the sprite only when you ask with `--check-interior-black`.

An unknown name is an `InputError` that lists every bundled palette, so a typo is easy to spot. The same list comes from the MCP resource `mode8://palettes` and Studio's `GET /api/palettes`.

## At a glance

| Palette | Colors | Title |
|---|---|---|
| `cozy_pastel_rpg` | 24 | Cozy Pastel RPG 24 (Non-Black Interior) |
| `cutscene_painterly_48` | 48 | Cutscene Painterly 48 (Non-Black Interior) |
| `cyberpunk_neon` | 24 | Cyberpunk Neon 24 (Non-Black Interior) |
| `gameboy_dmg` | 4 | 4-Shade Handheld Green (Non-Black Interior) |
| `isometric_terracotta` | 24 | Isometric Terracotta 24 (Non-Black Interior) |
| `monochrome_1bit` | 2 | Monochrome 1-Bit (Non-Black Interior) |
| `nes_bone_knight` | 8 | NES Bone Knight (Non-Black Interior) |
| `nes_cobalt_brick` | 8 | NES Cobalt Brick |
| `nes_crimson_hero` | 10 | NES Crimson Hero (Non-Black Interior) |
| `nes_ember_beast` | 8 | NES Ember Beast (Non-Black Interior) |
| `nes_flame_prop` | 8 | NES Flame & Props |
| `nes_gilded_boss` | 10 | NES Gilded Boss (Non-Black Interior) |
| `nes_master_gothic` | 32 | Master Gothic 32 (Non-Black Interior) |
| `nes_midnight_bg` | 7 | NES Midnight Background |
| `pc98_16` | 16 | PC-98 Noir 16 (Non-Black Interior) |
| `snes_16bit_overworld` | 32 | 16-Bit Overworld 32 (Non-Black Interior) |
| `vibrant_16` | 16 | Vibrant 16 (Non-Black Interior) |

## Palettes

### cozy_pastel_rpg

**Cozy Pastel RPG 24 (Non-Black Interior)**, 24 colors. Soft 24-color pastel palette for cozy farming/life-sim RPG characters, tiles and props (#000000 reserved for the 1px outer outline).

| # | Hex |
|---|---|
| 1 | `#402c38` |
| 2 | `#684848` |
| 3 | `#9c6858` |
| 4 | `#d0886c` |
| 5 | `#f0b08c` |
| 6 | `#fcd8b0` |
| 7 | `#f8ecd0` |
| 8 | `#ccbc94` |
| 9 | `#90a47c` |
| 10 | `#688c70` |
| 11 | `#9cc49c` |
| 12 | `#c4dcb4` |
| 13 | `#689c9c` |
| 14 | `#98c0bc` |
| 15 | `#c4dcd4` |
| 16 | `#70608c` |
| 17 | `#9c84ac` |
| 18 | `#ccb0cc` |
| 19 | `#e4ccdc` |
| 20 | `#e8bc68` |
| 21 | `#f8d88c` |
| 22 | `#e09478` |
| 23 | `#b87468` |
| 24 | `#fcf4e0` |

### cutscene_painterly_48

**Cutscene Painterly 48 (Non-Black Interior)**, 48 colors. 48-color painterly palette for portraits, cutscenes and illustrated backdrops (#000000 reserved for the 1px outer outline).

| # | Hex |
|---|---|
| 1 | `#141830` |
| 2 | `#282c58` |
| 3 | `#3c4884` |
| 4 | `#5868b0` |
| 5 | `#6890cc` |
| 6 | `#90bce4` |
| 7 | `#bcdcf0` |
| 8 | `#e8f0f8` |
| 9 | `#204834` |
| 10 | `#307040` |
| 11 | `#4c984c` |
| 12 | `#84bc60` |
| 13 | `#b8d884` |
| 14 | `#382434` |
| 15 | `#683840` |
| 16 | `#a0544c` |
| 17 | `#cc7860` |
| 18 | `#e8a080` |
| 19 | `#f4c4a0` |
| 20 | `#fce4cc` |
| 21 | `#643830` |
| 22 | `#984c2c` |
| 23 | `#cc6828` |
| 24 | `#f09030` |
| 25 | `#fcbc40` |
| 26 | `#fcdc70` |
| 27 | `#404450` |
| 28 | `#68707c` |
| 29 | `#949ca4` |
| 30 | `#c4ccd0` |
| 31 | `#e4e8e8` |
| 32 | `#482038` |
| 33 | `#84283c` |
| 34 | `#bc3044` |
| 35 | `#e04c58` |
| 36 | `#f48488` |
| 37 | `#503424` |
| 38 | `#804c2c` |
| 39 | `#b06c38` |
| 40 | `#d4944c` |
| 41 | `#e8b870` |
| 42 | `#f8d49c` |
| 43 | `#fcf0d8` |
| 44 | `#745870` |
| 45 | `#a084a4` |
| 46 | `#c8b0cc` |
| 47 | `#e4d4e4` |
| 48 | `#f8f4ec` |

### cyberpunk_neon

**Cyberpunk Neon 24 (Non-Black Interior)**, 24 colors. 24-color night-city palette: deep indigo shadows, neon magenta/cyan/lime glows, chrome greys (#000000 reserved for the 1px outer outline).

| # | Hex |
|---|---|
| 1 | `#181434` |
| 2 | `#2c2054` |
| 3 | `#48347c` |
| 4 | `#704ca0` |
| 5 | `#b43090` |
| 6 | `#f03498` |
| 7 | `#fc70c4` |
| 8 | `#20b4cc` |
| 9 | `#30ecf0` |
| 10 | `#78fce8` |
| 11 | `#80e438` |
| 12 | `#c4fc40` |
| 13 | `#fca430` |
| 14 | `#fc6420` |
| 15 | `#404458` |
| 16 | `#687088` |
| 17 | `#9ca8b8` |
| 18 | `#d8e0e8` |
| 19 | `#202c4c` |
| 20 | `#58308c` |
| 21 | `#9448bc` |
| 22 | `#dc84f4` |
| 23 | `#f8c878` |
| 24 | `#f4f0dc` |

### gameboy_dmg

**4-Shade Handheld Green (Non-Black Interior)**, 4 colors. Classic 4-shade green handheld LCD ramp, darkest to lightest (#000000 reserved for the 1px outer outline).

| # | Hex |
|---|---|
| 1 | `#0f380f` |
| 2 | `#306230` |
| 3 | `#8bac0f` |
| 4 | `#9bbc0f` |

### isometric_terracotta

**Isometric Terracotta 24 (Non-Black Interior)**, 24 colors. 24-color sun-baked palette for 2:1 isometric buildings: clay, brick, teal tile and olive (#000000 reserved for the 1px outer outline).

| # | Hex |
|---|---|
| 1 | `#3c3030` |
| 2 | `#68483c` |
| 3 | `#946044` |
| 4 | `#c08054` |
| 5 | `#e0a470` |
| 6 | `#f4cc94` |
| 7 | `#fce4b8` |
| 8 | `#e0bc84` |
| 9 | `#b08858` |
| 10 | `#845c3c` |
| 11 | `#9c3830` |
| 12 | `#c44c38` |
| 13 | `#e06844` |
| 14 | `#f09058` |
| 15 | `#20686c` |
| 16 | `#289090` |
| 17 | `#40b8b0` |
| 18 | `#90d8c8` |
| 19 | `#385c34` |
| 20 | `#58803c` |
| 21 | `#849c48` |
| 22 | `#b0b860` |
| 23 | `#584030` |
| 24 | `#846848` |

### monochrome_1bit

**Monochrome 1-Bit (Non-Black Interior)**, 2 colors. Strict 2-color 1-bit palette: near-black ink on warm paper (#000000 reserved for the 1px outer outline).

| # | Hex |
|---|---|
| 1 | `#141418` |
| 2 | `#f4f0e6` |

### nes_bone_knight

**NES Bone Knight (Non-Black Interior)**, 8 colors. Non-black interior palette for undead knights, skeletons, and armored troopers.

| # | Hex | Name |
|---|---|---|
| 1 | `#2c304c` | Slate Shadow |
| 2 | `#586084` | Iron Midtone |
| 3 | `#94a0c0` | Cold Steel |
| 4 | `#887c6c` | Aged Bone Shadow |
| 5 | `#c4b89c` | Bone Midtone |
| 6 | `#f4ecd4` | Ivory Bone |
| 7 | `#8c2024` | Rust Cloak Dark |
| 8 | `#d83c30` | Crimson Eye / Plume |

### nes_cobalt_brick

**NES Cobalt Brick**, 8 colors. Classic 8-bit gothic masonry palette with high readability against #080818 midnight sky.

| # | Hex | Name |
|---|---|---|
| 1 | `#101834` | Mortar Deep |
| 2 | `#203060` | Brick Shadow |
| 3 | `#3858a4` | Cobalt Masonry |
| 4 | `#6084cc` | Stone Edge |
| 5 | `#9cb8e8` | Moonlit Bevel |
| 6 | `#483028` | Timber Dark |
| 7 | `#805434` | Timber Warm |
| 8 | `#c08c54` | Brass Stud |

### nes_crimson_hero

**NES Crimson Hero (Non-Black Interior)**, 10 colors. Keep #000000 out of interior palettes; Mode 8 adds #000000 solely as a 1px outer outline.

| # | Hex | Name |
|---|---|---|
| 1 | `#440c18` | Oxblood Shadow |
| 2 | `#981820` | Dark Crimson |
| 3 | `#e03028` | Bright Crimson |
| 4 | `#343c5c` | Iron Blue Shadow |
| 5 | `#7c8cb0` | Steel Midtone |
| 6 | `#ccd8ec` | Silver Highlight |
| 7 | `#a8603c` | Warm Shadow Skin |
| 8 | `#ecb484` | Warm Skin Highlight |
| 9 | `#f8d44c` | Gilded Brass |
| 10 | `#fcf8e8` | Ivory Specular |

### nes_ember_beast

**NES Ember Beast (Non-Black Interior)**, 8 colors. Non-black interior palette for beasts, gargoyles, hounds, and bats.

| # | Hex | Name |
|---|---|---|
| 1 | `#381c2c` | Plum Shadow |
| 2 | `#683034` | Burnt Hide |
| 3 | `#9c4834` | Rust Fur |
| 4 | `#c46c38` | Ochre Fur |
| 5 | `#ec9c40` | Amber Flame |
| 6 | `#fce080` | Ember Core |
| 7 | `#5c607c` | Horn Shadow |
| 8 | `#c4ccdc` | Fang / Claw |

### nes_flame_prop

**NES Flame & Props**, 8 colors. High-visibility palette for sconces, shrines, pickups, weapons, and HUD accents.

| # | Hex | Name |
|---|---|---|
| 1 | `#342c44` | Iron Bracket |
| 2 | `#6c6884` | Forged Steel |
| 3 | `#bcc4dc` | Silver Blade |
| 4 | `#a42418` | Deep Flame |
| 5 | `#e44c1c` | Torch Orange |
| 6 | `#f8b820` | Gold Glow |
| 7 | `#fcf4b8` | Candle Ivory |
| 8 | `#3cbcfc` | Arcane Cyan |

### nes_gilded_boss

**NES Gilded Boss (Non-Black Interior)**, 10 colors. Non-black interior palette for large bosses and armored guardians.

| # | Hex | Name |
|---|---|---|
| 1 | `#302040` | Royal Indigo Shadow |
| 2 | `#603454` | Deep Plum |
| 3 | `#945444` | Bronze Shadow |
| 4 | `#c48438` | Antiqued Gold |
| 5 | `#f8c044` | Bright Gold |
| 6 | `#9c907c` | Aged Bone Shadow |
| 7 | `#d8ccb4` | Ivory Bone |
| 8 | `#fcf8e4` | Crown Ivory |
| 9 | `#d82c2c` | Ruby Accent |
| 10 | `#4cbce8` | Spectral Cyan Accent |

### nes_master_gothic

**Master Gothic 32 (Non-Black Interior)**, 32 colors. Unified 32-color 8-bit gothic palette without pure black (#000000 reserved for 1px outer outline).

| # | Hex | Name |
|---|---|---|
| 1 | `#101834` | Deep Slate |
| 2 | `#2f2d44` | Stone Shadow |
| 3 | `#4a4e67` | Stone Dark |
| 4 | `#6b748b` | Stone Mid |
| 5 | `#939fb1` | Stone Light |
| 6 | `#ced9e5` | Silver Bright |
| 7 | `#85ad5a` | Moss Light |
| 8 | `#1d438c` | Arcane Dark |
| 9 | `#2370bd` | Arcane Mid |
| 10 | `#50a7e2` | Arcane Light |
| 11 | `#a6ddfb` | Arcane Ice |
| 12 | `#450918` | Oxblood |
| 13 | `#86101f` | Crimson Dark |
| 14 | `#c22823` | Crimson |
| 15 | `#e26847` | Crimson Light |
| 16 | `#381f1b` | Timber Shadow |
| 17 | `#5a3526` | Timber Dark |
| 18 | `#815031` | Timber Mid |
| 19 | `#a77445` | Timber Light |
| 20 | `#8a3e29` | Rust |
| 21 | `#ac603e` | Clay |
| 22 | `#c78c65` | Clay Light |
| 23 | `#e76612` | Flame Orange |
| 24 | `#f9a726` | Amber |
| 25 | `#fbd452` | Gold |
| 26 | `#fff1cc` | Ivory |
| 27 | `#44234c` | Royal Plum |
| 28 | `#b4d178` | Leaf Bright |
| 29 | `#ebc29a` | Skin Light |
| 30 | `#133f2b` | Moss Dark |
| 31 | `#2e6337` | Moss Mid |
| 32 | `#558644` | Moss |

### nes_midnight_bg

**NES Midnight Background**, 7 colors. Low-contrast nocturnal sky and parallax silhouette ramp (pairs with #000000 1px sprite outlines).

| # | Hex | Name |
|---|---|---|
| 1 | `#080818` | Midnight Sky |
| 2 | `#10142c` | Distant Spire |
| 3 | `#1c2448` | Archway Shadow |
| 4 | `#2c3868` | Battlement Mid |
| 5 | `#44548c` | Cloud Rim |
| 6 | `#a4b0d4` | Moon Disk Dim |
| 7 | `#e4ecfc` | Full Moon |

### pc98_16

**PC-98 Noir 16 (Non-Black Interior)**, 16 colors. Classic 16-color NEC PC-9801 4-bit anime & noir cutscene palette (no #000000 interior).

| # | Hex | Name |
|---|---|---|
| 1 | `#0e1024` | PC98 Ink |
| 2 | `#1c244e` | Night Indigo |
| 3 | `#304884` | Twilight Blue |
| 4 | `#5486c4` | Neon Sky |
| 5 | `#94d6ee` | PC98 Cyan |
| 6 | `#eef2fa` | Phosphor White |
| 7 | `#401a34` | Noir Plum |
| 8 | `#8a244a` | Magenta Shadow |
| 9 | `#d6446e` | Neon Rose |
| 10 | `#783e2e` | Umber Shadow |
| 11 | `#b86c4e` | Warm Ochre |
| 12 | `#eaa67e` | Anime Skin Mid |
| 13 | `#fcd6b8` | Anime Skin Light |
| 14 | `#e2b03a` | Amber Lamp |
| 15 | `#1c5452` | Deep Teal |
| 16 | `#40a484` | Emerald CRT |

### snes_16bit_overworld

**16-Bit Overworld 32 (Non-Black Interior)**, 32 colors. 32-color 16-bit overworld palette: sky/water, foliage, earth, gold, skin and stone ramps (#000000 reserved for the 1px outer outline).

| # | Hex |
|---|---|
| 1 | `#14182c` |
| 2 | `#2c3058` |
| 3 | `#40609c` |
| 4 | `#5c94d0` |
| 5 | `#94c8ec` |
| 6 | `#d8ecf8` |
| 7 | `#205c34` |
| 8 | `#308c3c` |
| 9 | `#64b84c` |
| 10 | `#b0d468` |
| 11 | `#543828` |
| 12 | `#8c5830` |
| 13 | `#c48448` |
| 14 | `#e8b870` |
| 15 | `#f8dc9c` |
| 16 | `#ecbc30` |
| 17 | `#fce460` |
| 18 | `#b42834` |
| 19 | `#5050c0` |
| 20 | `#f4c49c` |
| 21 | `#dc9074` |
| 22 | `#b86858` |
| 23 | `#fcf0d4` |
| 24 | `#709cb8` |
| 25 | `#487c70` |
| 26 | `#84b89c` |
| 27 | `#74589c` |
| 28 | `#a884c4` |
| 29 | `#40405c` |
| 30 | `#78849c` |
| 31 | `#c8d0dc` |
| 32 | `#fcfcf4` |

### vibrant_16

**Vibrant 16 (Non-Black Interior)**, 16 colors. General-purpose 16-color palette with saturated primaries, greys and a warm brown (#000000 reserved for the 1px outer outline).

| # | Hex |
|---|---|
| 1 | `#202028` |
| 2 | `#4c5464` |
| 3 | `#949ca4` |
| 4 | `#f4f0dc` |
| 5 | `#fcfcf8` |
| 6 | `#cc2838` |
| 7 | `#f46428` |
| 8 | `#fcc030` |
| 9 | `#9cdc34` |
| 10 | `#209c48` |
| 11 | `#20a49c` |
| 12 | `#40b8e4` |
| 13 | `#4054c4` |
| 14 | `#8448b8` |
| 15 | `#e4488c` |
| 16 | `#845434` |

## See also

- [Palettes](../make/palettes.md) for project palettes and palette locking.
- [Palette Swaps](../make/palettes.md#palette-swaps) to recolor sprites onto another palette.
