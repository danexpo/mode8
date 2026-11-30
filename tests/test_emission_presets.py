"""Foliage-safe emission presets (auto / neon / flame / none) for mode8.maps."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from mode8 import maps
from mode8.export import pack_atlas
from mode8.pixelize import resolve_palette
from mode8.tile import generate_tile_image


def _tile(kind: str, pal: str, size=None, variant: int = 0) -> Image.Image:
    return generate_tile_image(kind, resolve_palette(pal), size, variant=variant)[0].convert("RGBA")


def _count(im: Image.Image, **kw) -> int:
    return int((np.asarray(maps.emission_mask_image(im, **kw))[..., 3] > 0).sum())


def _swatch(colors: list[str]) -> Image.Image:
    """One 2x2 opaque block per color on a row, framed by a #000000 outline.

    2x2, because emission drops glowing regions under maps.MIN_EMISSIVE_AREA (4) pixels (T5): a lone
    glowing pixel is a speck, not a light."""
    a = np.zeros((4, 2 * len(colors) + 2, 4), dtype=np.uint8)
    a[..., 3] = 255
    for i, hx in enumerate(colors):
        a[1:3, 1 + 2 * i:3 + 2 * i, :3] = [int(hx[j : j + 2], 16) for j in (1, 3, 5)]
    return Image.fromarray(a, "RGBA")


def _lit(mask: np.ndarray) -> set[str]:
    return {"#%02x%02x%02x" % tuple(int(v) for v in c) for c in mask[mask[..., 3] == 255][:, :3]}


# (kind, palette, size, variant) -> expected emissive pixel counts per preset. `flame` includes the white-hot
# core, and glowing regions under 4 px are dropped (T5: maps.MIN_EMISSIVE_AREA). Round 2 (T3-3): the torch is
# drawn natively at 8x16 and the sconce is a candle; T3-6: hull variant 0 is a calm plate with no light, the
# feature variants (2, 7) carry a status light that glows under auto and neon at both sizes. Round 2 wave B
# (B-T9): flames burn from a white-hot core low in the flame through yellow and orange to dark-red tips, with
# 4+ hot pixels so they glow on every palette (torch: 16 px flame, 13 under auto; sconce: 15 and 12).
ACCEPTANCE = {
    ("tree", "snes_16bit_overworld", None, 0): {"auto": 0, "flame": 0, "neon": 0},
    ("grass", "snes_16bit_overworld", None, 0): {"auto": 0, "flame": 0, "neon": 0},
    ("torch", "nes_flame_prop", None, 0): {"auto": 13, "flame": 16, "neon": 0},
    ("sconce", "nes_flame_prop", None, 0): {"auto": 12, "flame": 15, "neon": 0},
    ("energy_cell", "cyberpunk_neon", None, 0): {"auto": 4, "flame": 0, "neon": 4},
    ("scifi_panel", "cyberpunk_neon", None, 0): {"auto": 0, "flame": 0, "neon": 0},
    ("scifi_panel", "cyberpunk_neon", (32, 32), 0): {"auto": 0, "flame": 0, "neon": 0},
    ("scifi_panel", "cyberpunk_neon", None, 2): {"auto": 5, "flame": 0, "neon": 5},
    ("scifi_panel", "cyberpunk_neon", (32, 32), 2): {"auto": 8, "flame": 0, "neon": 8},
}


class AcceptanceTableTests(unittest.TestCase):
    def test_every_cell(self) -> None:
        for (kind, pal, size, variant), expect in ACCEPTANCE.items():
            im = _tile(kind, pal, size, variant)
            for preset, n in expect.items():
                with self.subTest(kind=kind, palette=pal, size=size, variant=variant, preset=preset):
                    got = _count(im, emissive=preset)
                    self.assertEqual(got, n)
                    if n:
                        self.assertGreater(got, 0)
                with self.subTest(kind=kind, palette=pal, variant=variant, preset="none"):
                    self.assertEqual(_count(im, emissive="none"), 0)

    def test_light_sources_glow_on_every_palette(self) -> None:
        # B-T9: a light source must glow: the torch and sconce flames under `auto` and `flame`,
        # the sci-fi wall light under `auto` (its lamp is the palette's energy cyan, else its gold), on the default
        # palette and the review palettes, at both native sizes.
        for pal in (None, "nes_master_gothic", "snes_16bit_overworld", "cyberpunk_neon"):
            for kind, sizes, presets in (("torch", (None, (16, 32)), ("auto", "flame")),
                                         ("sconce", (None, (16, 32)), ("auto", "flame")),
                                         ("wall_light", (None, (16, 20)), ("auto",))):
                for size in sizes:
                    im, extras, _ = generate_tile_image(kind, resolve_palette(pal) if pal else None, size)
                    for i, frame in enumerate([im] + [f for _, f in extras]):
                        for preset in presets:
                            with self.subTest(kind=kind, palette=pal, size=size, frame=i, preset=preset):
                                self.assertGreaterEqual(_count(frame.convert("RGBA"), emissive=preset), 4)

    def test_acid_greens_and_neon_swatches_glow_under_auto(self) -> None:
        swatch = ["#c4fc40", "#39ff14", "#ffff00", "#30ecf0"]
        m = np.asarray(maps.emission_mask_image(_swatch(swatch), emissive="auto"))
        self.assertEqual(_lit(m), set(swatch))
        self.assertTrue(np.all(m[0, :, 3] == 0) and np.all(m[:, 0, 3] == 0))  # outline

    def test_sunlit_foliage_stays_dark(self) -> None:
        foliage = ["#64b84c", "#b0d468", "#308c3c"]
        for preset in ("auto", "neon", "flame"):
            m = np.asarray(maps.emission_mask_image(_swatch(foliage), emissive=preset))
            self.assertFalse(m[..., 3].any(), preset)

    def test_flame_and_neon_split_by_hue(self) -> None:
        im = _swatch(["#e44c1c", "#f8b820", "#ffff00", "#30ecf0", "#f03498", "#39ff14"])
        flame = _lit(np.asarray(maps.emission_mask_image(im, emissive="flame")))
        neon = _lit(np.asarray(maps.emission_mask_image(im, emissive="neon")))
        self.assertEqual(flame, {"#e44c1c", "#f8b820", "#ffff00"})
        self.assertEqual(neon, {"#30ecf0", "#f03498", "#39ff14"})
        self.assertFalse(flame & neon)
        auto = _lit(np.asarray(maps.emission_mask_image(im, emissive="auto")))
        self.assertEqual(auto, flame | neon)
        self.assertEqual(_lit(np.asarray(maps.emission_mask_image(im, emissive="neon,flame"))), auto)

    def test_black_outline_never_emissive_under_presets(self) -> None:
        # D5/BC21: props are outlined in #000000 only with outline="black"; black never glows, even with the
        # chroma / lightness gates off.
        im = generate_tile_image("torch", resolve_palette("nes_flame_prop"), outline="black")[0].convert("RGBA")
        black = np.all(np.asarray(im)[..., :3] == 0, axis=-1) & (np.asarray(im)[..., 3] == 255)
        self.assertTrue(black.any())
        for preset in ("auto", "neon", "flame"):
            m = np.asarray(maps.emission_mask_image(im, emissive=preset, min_chroma=0.0, min_lightness=0.0))
            self.assertTrue(np.all(m[black, 3] == 0), preset)
        # The default contour is the palette's darkest color: an ordinary dark color, dark under every preset.
        im, _, meta = generate_tile_image("torch", resolve_palette("nes_flame_prop"))
        a = np.asarray(im.convert("RGBA"))
        rgb = tuple(int(meta["outline_color"][i:i + 2], 16) for i in (1, 3, 5))
        contour = np.all(a[..., :3] == rgb, axis=-1) & (a[..., 3] == 255)
        self.assertTrue(contour.any())
        for preset in ("auto", "neon", "flame"):
            m = np.asarray(maps.emission_mask_image(im, emissive=preset))
            self.assertTrue(np.all(m[contour, 3] == 0), preset)


class SpecUnionExcludeTests(unittest.TestCase):
    def test_neon_plus_explicit_color_and_exclude(self) -> None:
        im = _swatch(["#30ecf0", "#ffcc00", "#f03498", "#e44c1c"])
        neon = _lit(np.asarray(maps.emission_mask_image(im, emissive="neon")))
        self.assertEqual(neon, {"#30ecf0", "#f03498"})
        both = _lit(np.asarray(maps.emission_mask_image(im, emissive="neon,#ffcc00")))
        self.assertEqual(both, {"#30ecf0", "#f03498", "#ffcc00"})
        listed = _lit(np.asarray(maps.emission_mask_image(im, emissive=["neon", (255, 204, 0)])))
        self.assertEqual(listed, both)
        cut = _lit(np.asarray(maps.emission_mask_image(im, emissive="neon,#ffcc00", exclude="#30ecf0")))
        self.assertEqual(cut, {"#f03498", "#ffcc00"})
        # exclude wins over explicit colors, and accepts lists / RGB tuples
        cut2 = _lit(np.asarray(maps.emission_mask_image(im, emissive="neon,#ffcc00",
                                                        exclude=["#30ecf0", (255, 204, 0)])))
        self.assertEqual(cut2, {"#f03498"})

    def test_exclude_on_real_tile(self) -> None:
        im = _tile("energy_cell", "cyberpunk_neon")
        self.assertEqual(_count(im, emissive="auto", exclude="#30ecf0"), 0)
        self.assertEqual(_count(im, emissive="none"), 0)

    def test_parse_emissive_structure(self) -> None:
        self.assertEqual(maps.EMISSIVE_PRESETS, ("auto", "neon", "flame", "none"))
        self.assertEqual(maps.parse_emissive("auto"), {"presets": ["auto"], "colors": []})
        self.assertEqual(maps.parse_emissive(" AUTO "), {"presets": ["auto"], "colors": []})
        self.assertEqual(maps.parse_emissive("none"), {"presets": ["none"], "colors": []})
        self.assertEqual(maps.parse_emissive("neon, #FFCC00, neon"), {"presets": ["neon"], "colors": [(255, 204, 0)]})
        self.assertEqual(maps.parse_emissive(["flame", "30ecf0", (1, 2, 3)]),
                         {"presets": ["flame"], "colors": [(48, 236, 240), (1, 2, 3)]})
        self.assertEqual(maps.parse_emissive((240, 52, 152)), {"presets": [], "colors": [(240, 52, 152)]})
        spec = maps.parse_emissive("neon,#ffcc00")
        self.assertEqual(maps.parse_emissive(spec), spec)  # idempotent

    def test_parse_emissive_errors(self) -> None:
        for bad in ("none,auto", "none,#ffcc00", ["none", "neon"], ["none", (1, 2, 3)]):
            with self.assertRaisesRegex(ValueError, "none", msg=repr(bad)):
                maps.parse_emissive(bad)
        for bad in ("glow", "neon,sparkle", ["auto", "nope"]):
            with self.assertRaises(ValueError, msg=repr(bad)) as cm:
                maps.parse_emissive(bad)
            for preset in maps.EMISSIVE_PRESETS:
                self.assertIn(preset, str(cm.exception))
        for bad in ("", " , ", [], "#12345", "#gggggg", 42, None, b"neon"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                maps.parse_emissive(bad)
        im = _swatch(["#30ecf0"])
        for bad_ex in ("neon", "#xyz", 5, [(1, 2)]):
            with self.assertRaises(ValueError, msg=repr(bad_ex)):
                maps.emission_mask_image(im, exclude=bad_ex)


class ReportTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)

    def tearDown(self) -> None:
        self._td.cleanup()

    def _save(self, kind: str, pal: str) -> str:
        p = self.tmp / f"{kind}.png"
        _tile(kind, pal).save(p)
        return str(p)

    def test_none_writes_transparent_emission(self) -> None:
        src = self._save("torch", "nes_flame_prop")
        rep = maps.generate_lighting_maps(src, str(self.tmp / "o"), emissive="none")
        self.assertEqual(rep["emissive_pixels"], 0)
        self.assertEqual(rep["emissive_coverage"], 0.0)
        self.assertEqual(rep["warnings"], [])
        self.assertEqual(rep["emissive"], "none")
        e = np.asarray(Image.open(rep["emission_files"][0]).convert("RGBA"))
        self.assertTrue(np.all(e == 0))

    def test_coin_coverage_warning(self) -> None:
        src = self._save("coin", "snes_16bit_overworld")
        # BC-T5b: under `auto` the shaded gold coin is a lit body, not a light source: nothing glows.
        rep_auto = maps.generate_lighting_maps(src, str(self.tmp / "auto"), emissive="auto")
        self.assertEqual((rep_auto["emissive_pixels"], rep_auto["warnings"]), (0, []))
        # `flame` takes every warm bright color, so the coin's two golds glow and trip the coverage warning.
        rep = maps.generate_lighting_maps(src, str(self.tmp / "o"), emissive="flame")
        opaque = int((np.asarray(Image.open(src).convert("RGBA"))[..., 3] >= 128).sum())
        self.assertEqual(rep["emissive_coverage"], round(rep["emissive_pixels"] / opaque, 4))
        self.assertGreater(rep["emissive_coverage"], 0.25)
        self.assertTrue(any(w.startswith("emission_coverage_high:") for w in rep["warnings"]), rep["warnings"])
        self.assertEqual(rep["maps"][0]["emissive_coverage"], rep["emissive_coverage"])

    def test_no_warning_for_safe_tiles_and_params_forwarded(self) -> None:
        srcs = [self._save("tree", "snes_16bit_overworld"), self._save("torch", "nes_flame_prop")]
        rep = maps.generate_lighting_maps(srcs, str(self.tmp / "o"), emissive="flame")
        self.assertEqual(rep["emissive_pixels"], ACCEPTANCE[("torch", "nes_flame_prop", None, 0)]["flame"])
        self.assertEqual(rep["warnings"], [])
        self.assertEqual(rep["emissive"], "flame")
        rep2 = maps.generate_lighting_maps(srcs, str(self.tmp / "o2"), emissive="neon,#e44c1c",
                                           emissive_exclude="#f8b820", emissive_min_chroma=0.5)
        torch_orange = int(np.all(np.asarray(Image.open(srcs[1]).convert("RGBA"))[..., :3] == (0xE4, 0x4C, 0x1C),
                                  axis=-1).sum())
        self.assertGreater(torch_orange, 0)
        self.assertEqual(rep2["emissive_pixels"], torch_orange)  # only the explicit torch orange survives
        self.assertEqual(rep2["emissive_exclude"], ["#f8b820"])
        self.assertEqual(rep2["emissive"], ["neon", "#e44c1c"])
        for kw in ({"emissive_min_chroma": -1}, {"emissive_min_lightness": 1.5}, {"emissive_exclude": "nope"},
                   {"emissive": "none,auto"}):
            with self.assertRaises(ValueError, msg=kw):
                maps.generate_lighting_maps(srcs, str(self.tmp / "bad"), **kw)

    def test_atlas_report_coverage_and_presets(self) -> None:
        frames = {"coin": _tile("coin", "snes_16bit_overworld"), "tree": _tile("tree", "snes_16bit_overworld")}
        _, meta = pack_atlas(frames)
        rep = maps.export_lighting_maps_for_atlas(frames, meta, str(self.tmp / "a"), name="mix", emit_normal=False)
        opaque = sum(int((np.asarray(im)[..., 3] >= 128).sum()) for im in frames.values())
        self.assertEqual(rep["emissive_coverage"], round(rep["emissive_pixels"] / opaque, 4))
        self.assertIn("warnings", rep)
        rep_n = maps.export_lighting_maps_for_atlas(frames, meta, str(self.tmp / "b"), name="mix",
                                                    emit_normal=False, emissive="none")
        self.assertEqual(rep_n["emissive_pixels"], 0)
        self.assertTrue(np.all(np.asarray(Image.open(rep_n["emission_atlas"])) == 0))
        coin_only = {"coin": frames["coin"]}
        _, meta_c = pack_atlas(coin_only)
        # BC-T5b: a shaded coin does not glow under `auto` (the default); `flame` lights its golds.
        rep_a = maps.export_lighting_maps_for_atlas(coin_only, meta_c, str(self.tmp / "ca"), name="coin",
                                                    emit_normal=False)
        self.assertEqual((rep_a["emissive_pixels"], rep_a["warnings"]), (0, []))
        rep_c = maps.export_lighting_maps_for_atlas(coin_only, meta_c, str(self.tmp / "c"), name="coin",
                                                    emit_normal=False, emissive="flame")
        self.assertGreater(rep_c["emissive_coverage"], 0.25)
        self.assertTrue(rep_c["warnings"] and rep_c["warnings"][0].startswith("emission_coverage_high:"))
        # Under `flame` the coin glows in two golds (body #ecbc30, highlight #fce460): excluding the body gold
        # drops the coverage under the warning threshold, excluding both turns the glow off.
        rep_x = maps.export_lighting_maps_for_atlas(coin_only, meta_c, str(self.tmp / "d"), name="coin",
                                                    emit_normal=False, emissive="flame", exclude="#ecbc30")
        self.assertGreater(rep_x["emissive_pixels"], 0)
        self.assertLess(rep_x["emissive_coverage"], rep_c["emissive_coverage"])
        self.assertEqual(rep_x["warnings"], [])
        rep_0 = maps.export_lighting_maps_for_atlas(coin_only, meta_c, str(self.tmp / "e"), name="coin",
                                                    emit_normal=False, emissive="flame",
                                                    exclude="#ecbc30,#fce460")
        self.assertEqual(rep_0["emissive_pixels"], 0)
        self.assertEqual(rep_0["warnings"], [])


if __name__ == "__main__":
    unittest.main()
