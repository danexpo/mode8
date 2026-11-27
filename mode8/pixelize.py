"""mode8.pixelize: Snap high-res diffusion renders onto an exact pixel grid, key alpha BEFORE
palette quantization, and map every opaque pixel perceptually onto a locked game palette."""
from __future__ import annotations

import os
import re
from typing import Iterable

import numpy as np
from PIL import Image


def load_palette(path: str) -> np.ndarray:
    """Load a palette from .gpl, .hex, .txt, or an image's unique opaque colors as (N, 3) uint8."""
    if path.lower().endswith((".png", ".gif", ".bmp", ".webp")):
        arr = np.asarray(Image.open(path).convert("RGBA"))
        rgb = arr[..., :3][arr[..., 3] > 0]
        if len(rgb) == 0:
            raise ValueError(f"no opaque colors in palette image {path}")
        return np.unique(rgb.reshape(-1, 3), axis=0)
    cols: list[tuple[int, int, int]] = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            m = re.match(r"^\s*(\d+)\s+(\d+)\s+(\d+)", line)
            if m:
                cols.append(tuple(int(v) for v in m.groups()))
                continue
            m = re.match(r"^\s*#?([0-9a-fA-F]{6})\b", line)
            if m:
                h = m.group(1)
                cols.append((int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)))
    if not cols:
        raise ValueError(f"no colors found in palette {path}")
    return np.array(list(dict.fromkeys(cols)), dtype=np.uint8)


def load_palette_set(path: str) -> set[tuple[int, int, int]]:
    arr = load_palette(path)
    return {tuple(int(v) for v in row) for row in arr}


def estimate_block(rgb: np.ndarray) -> float:
    """Estimate native pixel block size from edge periodicity."""
    gray = rgb.mean(axis=2)
    h, w = gray.shape
    gx = np.abs(np.diff(gray, axis=1)).mean(axis=0)
    gy = np.abs(np.diff(gray, axis=0)).mean(axis=1)
    best_b, best_s = 1.0, -1.0
    for b in range(4, min(65, min(h, w) // 8)):
        sx = gx[b - 1 :: b].mean() / (gx.mean() + 1e-6)
        sy = gy[b - 1 :: b].mean() / (gy.mean() + 1e-6)
        score = sx + sy
        if score > best_s:
            best_s, best_b = score, float(b)
    return best_b


def downsample(rgb: np.ndarray, alpha: np.ndarray, bw: float, bh: float) -> tuple[np.ndarray, np.ndarray]:
    """Sample the central region of each grid cell using median RGB to avoid edge blur/mixels."""
    h, w = rgb.shape[:2]
    tw = max(1, int(round(w / bw)))
    th = max(1, int(round(h / bh)))
    out = np.zeros((th, tw, 3), dtype=np.uint8)
    out_a = np.full((th, tw), 255, dtype=np.uint8)
    for y in range(th):
        y0, y1 = int(round(y * bh)), int(round((y + 1) * bh))
        my = max(0, (y1 - y0) // 4)
        ys = slice(y0 + my, max(y0 + my + 1, y1 - my))
        for x in range(tw):
            x0, x1 = int(round(x * bw)), int(round((x + 1) * bw))
            mx = max(0, (x1 - x0) // 4)
            xs = slice(x0 + mx, max(x0 + mx + 1, x1 - mx))
            cell_a = alpha[ys, xs]
            if np.median(cell_a) < 128:
                out_a[y, x] = 0
            else:
                out[y, x] = np.median(rgb[ys, xs].reshape(-1, 3), axis=0).astype(np.uint8)
    return out, out_a


def nearest_palette(rgb: np.ndarray, pal: np.ndarray) -> np.ndarray:
    """Map every pixel to the nearest palette color via perceptual redmean RGB distance."""
    p = rgb.reshape(-1, 1, 3).astype(float)
    q = pal.reshape(1, -1, 3).astype(float)
    rmean = (p[..., 0] + q[..., 0]) * 0.5
    d = (
        (2.0 + rmean / 256.0) * (p[..., 0] - q[..., 0]) ** 2
        + 4.0 * (p[..., 1] - q[..., 1]) ** 2
        + (2.0 + (255.0 - rmean) / 256.0) * (p[..., 2] - q[..., 2]) ** 2
    )
    return pal[d.argmin(axis=1)].reshape(rgb.shape)


def kmeans_palette(rgb: np.ndarray, k: int, iters: int = 20) -> np.ndarray:
    px = rgb.reshape(-1, 3).astype(float)
    uniq = np.unique(px, axis=0)
    if len(uniq) <= k:
        return rgb
    rng = np.random.default_rng(0)
    cent = uniq[rng.choice(len(uniq), k, replace=False)]
    for _ in range(iters):
        lab = ((px[:, None] - cent[None]) ** 2).sum(axis=2).argmin(axis=1)
        for i in range(k):
            if (lab == i).any():
                cent[i] = px[lab == i].mean(axis=0)
    return nearest_palette(rgb, np.clip(cent.round(), 0, 255).astype(np.uint8))


def key_alpha(rgb: np.ndarray, alpha: np.ndarray, key: tuple[int, int, int], tol: int) -> np.ndarray:
    mask = np.abs(rgb.astype(int) - np.array(key)).max(axis=-1) <= tol
    out_a = alpha.copy()
    out_a[mask] = 0
    return out_a


def corner_alpha(rgb: np.ndarray, alpha: np.ndarray, tol: int = 18) -> np.ndarray:
    h, w = rgb.shape[:2]
    out_a = alpha.copy()
    seen = np.zeros((h, w), dtype=bool)
    stack = [(0, 0), (0, w - 1), (h - 1, 0), (h - 1, w - 1)]
    while stack:
        y, x = stack.pop()
        if seen[y, x]:
            continue
        seen[y, x] = True
        out_a[y, x] = 0
        for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            ny, nx = y + dy, x + dx
            if (
                0 <= ny < h
                and 0 <= nx < w
                and not seen[ny, nx]
                and np.abs(rgb[ny, nx].astype(int) - rgb[y, x].astype(int)).max() <= tol
            ):
                stack.append((ny, nx))
    return out_a


def pixelize(
    src: str,
    dst: str,
    size: tuple[int, int] | None = None,
    block: float | None = None,
    palette: np.ndarray | None = None,
    colors: int | None = None,
    key: tuple[tuple[int, int, int], int] | None = None,
    bg: str | None = None,
    preview: int = 0,
) -> dict:
    """Downsample, key background BEFORE palette quantization, and save crisp binary-alpha PNG."""
    im = Image.open(src).convert("RGBA")
    arr = np.asarray(im)
    rgb, alpha = arr[..., :3], arr[..., 3]
    h, w = rgb.shape[:2]
    if size:
        tw, th = size
        bw, bh = w / tw, h / th
    else:
        b = block or estimate_block(rgb)
        bw = bh = b
    out, out_a = downsample(rgb, alpha, bw, bh)
    # CRITICAL: Key background BEFORE palette quantization so magenta/corner colors never snap into sprite tones.
    if key is not None:
        out_a = key_alpha(out, out_a, key[0], key[1])
    elif bg == "corners":
        out_a = corner_alpha(out, out_a)
    if palette is not None:
        out = nearest_palette(out, palette)
    elif colors:
        out = kmeans_palette(out, colors)
    out[out_a == 0] = 0
    res = Image.fromarray(np.dstack([out, out_a]), "RGBA")
    os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
    res.save(dst)
    used = {tuple(int(v) for v in c) for c, a in zip(out.reshape(-1, 3), out_a.reshape(-1)) if a >= 128}
    info: dict = {
        "out": dst,
        "size": [res.width, res.height],
        "block": [round(bw, 2), round(bh, 2)],
        "colors_used": len(used),
    }
    if palette is not None:
        info["palette_colors"] = int(len(palette))
    if preview > 1:
        pv = dst.rsplit(".", 1)[0] + f"_x{preview}.png"
        res.resize((res.width * preview, res.height * preview), Image.NEAREST).save(pv)
        info["preview"] = pv
    return info
