"""mode8.gen: Offline ComfyUI draft-guided pixel-art generator.

Supports open-weight local ComfyUI workflows (AMD ROCm or NVIDIA CUDA):
  - kleinedit (recommended for characters/enemies/bosses): FLUX.2 Klein 4B edit locked to --draft (+ optional --ref)
  - zctrl: Apache-2.0 Z-Image-Turbo + Fun ControlNet Union (Canny) + pixel LoRA locked to --draft
  - style: Apache-2.0 Z-Image-Turbo + pixel LoRA for parallax backdrops & environments

Configure ComfyUI address via COMFY_URL (default: http://127.0.0.1:8188).
"""
from __future__ import annotations

import json
import os
import pathlib
import random
import shutil
import tempfile
import time
import urllib.parse
import urllib.request
import uuid
from collections import Counter

from PIL import Image, ImageDraw

from .lint import add_outer_outline, clean_stray_islands, lint_sprite
from .pixelize import load_palette, load_palette_set, pixelize

KEY_MAGENTA = (255, 0, 255)


def _comfy_url() -> str:
    return os.environ.get("COMFY_URL", "http://127.0.0.1:8188").rstrip("/")


def _http(path: str, body: dict | None = None, timeout: int = 30) -> bytes:
    url = _comfy_url() + path
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    req = urllib.request.Request(url, data, headers)
    return urllib.request.urlopen(req, timeout=timeout).read()


def check_comfy() -> None:
    try:
        _http("/system_stats", timeout=3)
    except Exception as exc:
        raise RuntimeError(
            f"ComfyUI not reachable at {_comfy_url()} ({exc}). Start ComfyUI or set COMFY_URL."
        ) from exc


def _upload_draft(path: str, scale_to: int = 1024) -> tuple[str, tuple[int, int], tuple[int, int, int, int]]:
    """Center-pad a 1x draft on a square magenta canvas (nearest-upscaled) and upload to ComfyUI."""
    im = Image.open(path).convert("RGBA")
    side = max(im.size)
    k = max(1, round(scale_to / side))
    canvas = Image.new("RGBA", (side * k, side * k), KEY_MAGENTA + (255,))
    ox = ((side - im.width) // 2) * k
    oy = ((side - im.height) // 2) * k
    canvas.alpha_composite(im.resize((im.width * k, im.height * k), Image.NEAREST), (ox, oy))
    crop = (ox, oy, ox + im.width * k, oy + im.height * k)
    with tempfile.NamedTemporaryFile(prefix="mode8_", suffix=".png", delete=False) as tf:
        tmp_path = tf.name
    try:
        canvas.convert("RGB").save(tmp_path)
        boundary = uuid.uuid4().hex
        with open(tmp_path, "rb") as fh:
            raw_bytes = fh.read()
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="image"; filename="{os.path.basename(tmp_path)}"\r\n'
            f"Content-Type: image/png\r\n\r\n"
        ).encode() + raw_bytes + (
            f"\r\n--{boundary}\r\n"
            f'Content-Disposition: form-data; name="overwrite"\r\n\r\ntrue\r\n'
            f"--{boundary}--\r\n"
        ).encode()
        req = urllib.request.Request(
            _comfy_url() + "/upload/image",
            body,
            {"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        resp = json.loads(urllib.request.urlopen(req, timeout=60).read())
        return resp["name"], canvas.size, crop
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


def _klein_graph(prompt: str, seed: int, draft_name: str, ref_name: str | None, size: tuple[int, int]) -> dict:
    w, h = size
    g: dict = {
        "unet": {"class_type": "UNETLoader", "inputs": {"unet_name": "flux-2-klein-4b-fp8.safetensors", "weight_dtype": "default"}},
        "clip": {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen_3_4b.safetensors", "type": "flux2", "device": "default"}},
        "vae": {"class_type": "VAELoader", "inputs": {"vae_name": "flux2-vae.safetensors"}},
        "pos0": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["clip", 0], "text": prompt}},
        "neg0": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["pos0", 0]}},
    }
    pos, neg = ["pos0", 0], ["neg0", 0]
    for i, name in enumerate(n for n in (draft_name, ref_name) if n):
        g[f"img{i}"] = {"class_type": "LoadImage", "inputs": {"image": name}}
        g[f"enc{i}"] = {"class_type": "VAEEncode", "inputs": {"pixels": [f"img{i}", 0], "vae": ["vae", 0]}}
        g[f"rp{i}"] = {"class_type": "ReferenceLatent", "inputs": {"conditioning": pos, "latent": [f"enc{i}", 0]}}
        g[f"rn{i}"] = {"class_type": "ReferenceLatent", "inputs": {"conditioning": neg, "latent": [f"enc{i}", 0]}}
        pos, neg = [f"rp{i}", 0], [f"rn{i}", 0]
    g.update({
        "guider": {"class_type": "CFGGuider", "inputs": {"model": ["unet", 0], "positive": pos, "negative": neg, "cfg": 1.0}},
        "sampler": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}},
        "sigmas": {"class_type": "Flux2Scheduler", "inputs": {"steps": 4, "width": w, "height": h}},
        "noise": {"class_type": "RandomNoise", "inputs": {"noise_seed": seed}},
        "latent": {"class_type": "EmptyFlux2LatentImage", "inputs": {"width": w, "height": h, "batch_size": 1}},
        "sample": {"class_type": "SamplerCustomAdvanced", "inputs": {
            "noise": ["noise", 0], "guider": ["guider", 0], "sampler": ["sampler", 0],
            "sigmas": ["sigmas", 0], "latent_image": ["latent", 0],
        }},
        "decode": {"class_type": "VAEDecode", "inputs": {"samples": ["sample", 0], "vae": ["vae", 0]}},
        "save": {"class_type": "SaveImage", "inputs": {"images": ["decode", 0], "filename_prefix": "mode8"}},
    })
    return g


def _zctrl_graph(prompt: str, seed: int, draft_name: str, size: tuple[int, int], strength: float, lora_strength: float) -> dict:
    w, h = size
    return {
        "unet": {"class_type": "UNETLoader", "inputs": {"unet_name": "z_image_turbo_bf16.safetensors", "weight_dtype": "default"}},
        "lora": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["unet", 0], "lora_name": "pixel_art_style_z_image_turbo.safetensors", "strength_model": lora_strength}},
        "shift": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["lora", 0], "shift": 3}},
        "patch": {"class_type": "ModelPatchLoader", "inputs": {"name": "Z-Image-Turbo-Fun-Controlnet-Union.safetensors"}},
        "vae": {"class_type": "VAELoader", "inputs": {"vae_name": "ae.safetensors"}},
        "draft": {"class_type": "LoadImage", "inputs": {"image": draft_name}},
        "canny": {"class_type": "Canny", "inputs": {"image": ["draft", 0], "low_threshold": 0.1, "high_threshold": 0.32}},
        "ctrl": {"class_type": "QwenImageDiffsynthControlnet", "inputs": {"model": ["shift", 0], "model_patch": ["patch", 0], "vae": ["vae", 0], "image": ["canny", 0], "strength": strength}},
        "clip": {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen_3_4b.safetensors", "type": "lumina2", "device": "default"}},
        "pos": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["clip", 0], "text": f"Pixel art style. {prompt}"}},
        "neg": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["pos", 0]}},
        "latent": {"class_type": "EmptySD3LatentImage", "inputs": {"width": w, "height": h, "batch_size": 1}},
        "sample": {"class_type": "KSampler", "inputs": {
            "model": ["ctrl", 0], "positive": ["pos", 0], "negative": ["neg", 0], "latent_image": ["latent", 0],
            "seed": seed, "steps": 8, "cfg": 1.0, "sampler_name": "res_multistep", "scheduler": "simple", "denoise": 1.0,
        }},
        "decode": {"class_type": "VAEDecode", "inputs": {"samples": ["sample", 0], "vae": ["vae", 0]}},
        "save": {"class_type": "SaveImage", "inputs": {"images": ["decode", 0], "filename_prefix": "mode8"}},
    }


def _style_graph(prompt: str, seed: int, res: int, lora_strength: float) -> dict:
    return {
        "unet": {"class_type": "UNETLoader", "inputs": {"unet_name": "z_image_turbo_bf16.safetensors", "weight_dtype": "default"}},
        "lora": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["unet", 0], "lora_name": "pixel_art_style_z_image_turbo.safetensors", "strength_model": lora_strength}},
        "shift": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["lora", 0], "shift": 3}},
        "clip": {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen_3_4b.safetensors", "type": "lumina2", "device": "default"}},
        "pos": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["clip", 0], "text": f"Pixel art style. {prompt}"}},
        "neg": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["pos", 0]}},
        "latent": {"class_type": "EmptySD3LatentImage", "inputs": {"width": res, "height": res, "batch_size": 1}},
        "sample": {"class_type": "KSampler", "inputs": {
            "model": ["shift", 0], "positive": ["pos", 0], "negative": ["neg", 0], "latent_image": ["latent", 0],
            "seed": seed, "steps": 8, "cfg": 1.0, "sampler_name": "res_multistep", "scheduler": "simple", "denoise": 1.0,
        }},
        "vae": {"class_type": "VAELoader", "inputs": {"vae_name": "ae.safetensors"}},
        "decode": {"class_type": "VAEDecode", "inputs": {"samples": ["sample", 0], "vae": ["vae", 0]}},
        "save": {"class_type": "SaveImage", "inputs": {"images": ["decode", 0], "filename_prefix": "mode8"}},
    }


def _render_graph(graph: dict, raw_path: str, timeout_s: int = 600) -> None:
    pid = json.loads(_http("/prompt", {"prompt": graph, "client_id": str(uuid.uuid4())}))["prompt_id"]
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        time.sleep(1)
        hist = json.loads(_http(f"/history/{pid}"))
        if pid in hist:
            entry = hist[pid]
            status = entry.get("status", {})
            if status.get("status_str") == "error":
                raise RuntimeError(f"ComfyUI error: {json.dumps(status.get('messages'))[:1200]}")
            img = entry["outputs"]["save"]["images"][0]
            q = urllib.parse.urlencode({"filename": img["filename"], "subfolder": img["subfolder"], "type": img["type"]})
            with open(raw_path, "wb") as fh:
                fh.write(_http(f"/view?{q}", timeout=120))
            return
    raise TimeoutError(f"ComfyUI timed out after {timeout_s}s")


def _save_review_sheet(items: list[tuple[str, Image.Image, str]], out_path: str) -> None:
    sc = 4 if max(items[0][1].size) <= 44 else 2
    pad = 12
    cw = max(im.width * sc for _, im, _ in items) + 12
    ch = max(im.height * sc for _, im, _ in items) + 12
    sheet = Image.new("RGB", (pad + len(items) * (cw + pad), pad + ch + 30 + pad), (16, 18, 28))
    dr = ImageDraw.Draw(sheet)
    x = pad
    for lbl, im, st in items:
        col = (120, 235, 160) if st == "ok" else ((255, 110, 110) if st == "fail" else (200, 210, 240))
        dr.text((x + 2, pad), lbl, fill=col)
        z = im.resize((im.width * sc, im.height * sc), Image.NEAREST)
        box = Image.new("RGBA", (cw, ch), (8, 8, 24, 255))
        box.alpha_composite(z, ((cw - z.width) // 2, ch - z.height - 4))
        dr.rectangle([x - 1, pad + 17, x + cw, pad + 18 + ch], outline=(55, 62, 92))
        sheet.paste(box.convert("RGB"), (x, pad + 18))
        x += cw + pad
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    sheet.save(out_path)


def generate_asset(
    prompt: str,
    out_path: str,
    palette_path: str,
    preset: str = "kleinedit",
    draft_path: str | None = None,
    ref_path: str | None = None,
    size: tuple[int, int] | None = None,
    bg: str = "none",
    n: int = 3,
    seed: int | None = None,
    strength: float = 0.78,
    res: int = 1024,
    outline_black: bool = False,
    midnight_sky: bool = False,
    sheet_path: str | None = None,
) -> dict:
    """Generate N candidates via ComfyUI, auto-score with lint_sprite, and save the winning PNG."""
    check_comfy()
    if preset in ("kleinedit", "zctrl") and not draft_path:
        raise ValueError(f"--preset {preset} requires --draft <1x_pose.png>")
    if size is None:
        if draft_path:
            size = Image.open(draft_path).size
        else:
            raise ValueError("specify --size WxH or --draft PATH.png")
    tw, th = size
    pal_arr = load_palette(palette_path)
    pal_set = load_palette_set(palette_path)
    base_seed = seed if seed is not None else random.randrange(2**31)

    draft_name = ref_name = None
    render_size = (res, res)
    crop = (0, 0, res, res)
    if draft_path:
        draft_name, render_size, crop = _upload_draft(draft_path)
        if ref_path:
            ref_name, _, _ = _upload_draft(ref_path)

    transparent = preset in ("kleinedit", "zctrl") or bg == "corners"
    allowed_pal = (pal_set | {(0, 0, 0)}) if outline_black else set(pal_set)
    if midnight_sky:
        allowed_pal |= {(8, 8, 24)}

    sheet_items: list[tuple[str, Image.Image, str]] = []
    if draft_path:
        sheet_items.append(("DRAFT", Image.open(draft_path).convert("RGBA"), "draft"))

    scored = []
    with tempfile.TemporaryDirectory(prefix="mode8_gen_") as td:
        for idx in range(1, n + 1):
            raw_p = os.path.join(td, f"raw_{idx}.png")
            cand_p = os.path.join(td, f"cand_{idx}.png")
            if preset == "kleinedit":
                assert draft_name is not None
                _render_graph(_klein_graph(prompt, base_seed + idx - 1, draft_name, ref_name, render_size), raw_p)
                Image.open(raw_p).convert("RGB").resize(render_size).crop(crop).save(raw_p)
                pixelize(raw_p, cand_p, size=(tw, th), palette=pal_arr, key=(KEY_MAGENTA, 90))
            elif preset == "zctrl":
                assert draft_name is not None
                _render_graph(_zctrl_graph(prompt, base_seed + idx - 1, draft_name, render_size, strength, 1.0), raw_p)
                Image.open(raw_p).convert("RGB").resize(render_size).crop(crop).save(raw_p)
                pixelize(raw_p, cand_p, size=(tw, th), palette=pal_arr, key=(KEY_MAGENTA, 90))
            else:
                _render_graph(_style_graph(prompt, base_seed + idx - 1, res, 1.0), raw_p)
                pixelize(raw_p, cand_p, size=(tw, th), palette=pal_arr, bg="corners" if bg == "corners" else None)

            im = Image.open(cand_p).convert("RGBA")
            if transparent:
                im = add_outer_outline(im) if outline_black else clean_stray_islands(im)
            else:
                im = im.convert("RGB").convert("RGBA")
                if midnight_sky:
                    px = im.load()
                    for y in range(th):
                        for x in range(tw):
                            if px[x, y][:3] == (0, 0, 0):
                                px[x, y] = (8, 8, 24, 255)
            final_p = os.path.join(td, f"final_{idx}.png")
            im.save(final_p)

            res_lint = lint_sprite(final_p, size=(tw, th), palette=allowed_pal, draft=draft_path, allow_outline_black=outline_black)
            m = res_lint["metrics"]
            ok = res_lint["pass"]
            cols = m.get("colors", 0)
            if draft_path:
                iou = m.get("draft_iou", 0.0)
                miou = m.get("draft_iou_mirrored", 0.0)
                score = (10.0 if ok else 0.0) + iou * 5.0 + (iou - miou) * 3.0 + min(cols, 5) * 0.4
                lbl = f"#{idx} {'PASS' if ok else 'FAIL'} {iou:.2f}/{miou:.2f}"
            else:
                counts = Counter(im.convert("RGB").getdata())
                dark_r = sum(cnt for c, cnt in counts.items() if max(c) <= 28) / max(1, tw * th)
                score = (5.0 if ok else 0.0) + min(cols, 4) * 0.8 + (1.2 - abs(dark_r - 0.42) * 2.0)
                lbl = f"#{idx} {'PASS' if ok else 'FAIL'} c={cols}"
            sheet_items.append((lbl, im, "ok" if ok else "fail"))
            scored.append((score, final_p, idx, ok, res_lint))

        if sheet_path:
            _save_review_sheet(sheet_items, sheet_path)

        scored.sort(key=lambda x: x[0], reverse=True)
        best_score, best_p, best_idx, best_ok, best_lint = scored[0]
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        shutil.copy2(best_p, out_path)

    return {
        "out": out_path,
        "size": [tw, th],
        "preset": preset,
        "chosen_index": best_idx,
        "score": round(best_score, 3),
        "colors_used": best_lint["metrics"].get("colors", 0),
        "draft_iou": best_lint["metrics"].get("draft_iou"),
        "draft_iou_mirrored": best_lint["metrics"].get("draft_iou_mirrored"),
        "lint_pass": best_ok,
        "lint_errors": best_lint["errors"],
        "sheet": sheet_path,
    }
