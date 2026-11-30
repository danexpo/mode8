"""`mode8 anim` on a master that already has an outline, and the humanoid rig's raised weapon (round 1, wave B).

Found while animating generated sprites for the website: every frame got a second, #000000 ring outside the
art's own dark outline, and the humanoid walk dropped a blade held above the shoulder line.
"""
from __future__ import annotations

import unittest

import numpy as np
from PIL import Image, ImageDraw

from mode8 import anim
from mode8.drafts import make_draft_image
from mode8.lint import add_outer_outline

NAVY = (16, 24, 56)
STEEL = (150, 160, 180)
RED = (170, 30, 40)


def outlined_knight(outline=NAVY) -> Image.Image:
    """A 32x36 stand-in for a generated sprite: body, legs and a raised blade, outlined in `outline`."""
    im = Image.new("RGBA", (32, 36), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rectangle([10, 3, 16, 9], fill=(*STEEL, 255))          # head
    d.rectangle([8, 10, 18, 24], fill=(*RED, 255))           # torso
    d.rectangle([9, 25, 12, 33], fill=(*STEEL, 255))         # legs
    d.rectangle([15, 25, 18, 33], fill=(*STEEL, 255))
    d.rectangle([19, 14, 25, 16], fill=(*STEEL, 255))        # arm
    d.rectangle([25, 3, 26, 14], fill=(*STEEL, 255))         # a blade raised above the shoulder line
    return add_outer_outline(im, outline)


def colors(im: Image.Image) -> set:
    a = np.asarray(im.convert("RGBA"))
    return {tuple(int(v) for v in c) for c in np.unique(a[a[..., 3] >= 128][:, :3], axis=0)}


class OwnOutlineTest(unittest.TestCase):
    def test_own_outline_color(self) -> None:
        self.assertEqual(anim.own_outline_color(outlined_knight()), NAVY)
        self.assertIsNone(anim.own_outline_color(outlined_knight((0, 0, 0))))       # black: the legacy path
        self.assertIsNone(anim.own_outline_color(make_draft_image("knight_right")))  # a blockout has no outline

    def test_frames_keep_the_masters_outline_color(self) -> None:
        master = outlined_knight()
        frames, _ = anim.animate_image(master, "humanoid", facing="right")
        for name, frame in frames.items():
            self.assertNotIn((0, 0, 0), colors(frame), f"{name} got a black ring outside the navy outline")
            self.assertIn(NAVY, colors(frame), name)
        self.assertTrue(np.array_equal(np.asarray(frames["idle"]), np.asarray(master)), "idle must be the master, untouched")

    def test_custom_rig_keeps_the_masters_outline_color(self) -> None:
        spec = {"name": "bob", "parts": {"top": {"box": [0.0, 0.0, 1.0, 0.5]}, "base": {"box": [0.0, 0.5, 1.0, 1.0]}},
                "frames": {"idle": {"ops": [{"part": "base"}, {"part": "top"}]},
                           "bob": {"ops": [{"part": "base"}, {"part": "top", "dy": 1}]}}}
        frames, _ = anim.animate_image(outlined_knight(), None, rig_spec=spec)
        for name, frame in frames.items():
            self.assertNotIn((0, 0, 0), colors(frame), name)

    def test_a_master_without_an_outline_still_gets_the_black_ring(self) -> None:
        frames, _ = anim.animate_image(make_draft_image("knight_right"), "humanoid", facing="right")
        for name, frame in frames.items():
            self.assertIn((0, 0, 0), colors(frame), name)

    def test_the_ink_does_not_leak_between_runs(self) -> None:
        anim.animate_image(outlined_knight(), "humanoid", facing="right")
        frames, _ = anim.animate_image(make_draft_image("knight_right"), "humanoid", facing="right")
        self.assertIn((0, 0, 0), colors(frames["idle"]))


class RaisedBladeTest(unittest.TestCase):
    def blade_pixels(self, frame: Image.Image, dy: int = 0) -> int:
        """Opaque pixels right of the arm line and above the neck line (moved down `dy` rows with the body):
        only the blade lives there."""
        w, h = frame.size
        return sum(1 for y in range(dy, round(h * 0.33) - 2 + dy) for x in range(round(w * 0.72) + 2, w)
                   if frame.getpixel((x, y))[3] >= 128)

    @staticmethod
    def body_dy(idle: Image.Image, frame: Image.Image) -> int:
        """How far the body sank in `frame`: the whole-pixel shift that best matches the helm (the head
        moves rigidly, A4), so the walk's bob (B-fix: the body dips at the contacts) is not read as a lost
        blade."""
        a, b = np.asarray(idle.convert("RGBA")), np.asarray(frame.convert("RGBA"))
        helm = a[6:20, 28:44]
        return max(range(0, 6), key=lambda d: int((b[6 + d:20 + d, 28:44] == helm).all(-1).sum()))

    def test_walk_jump_and_hurt_keep_a_blade_held_above_the_shoulder(self) -> None:
        for master in (outlined_knight(), make_draft_image("knight_right")):
            frames, _ = anim.animate_image(master, "humanoid", facing="right")
            want = self.blade_pixels(frames["idle"])
            self.assertGreater(want, 8)
            for name in ("walk_0", "walk_1", "walk_2", "walk_3", "jump", "hurt"):
                dy = self.body_dy(frames["idle"], frames[name])
                self.assertLessEqual(dy, 3, f"{name} sinks too far")
                # the sword arm swings 4 degrees with the stride, so a little of the blade leaves the window
                self.assertGreaterEqual(self.blade_pixels(frames[name], dy), min(want - 6, 0.8 * want),
                                        f"{name} lost the blade")


if __name__ == "__main__":
    unittest.main()
