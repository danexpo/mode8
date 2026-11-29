"""mode8.doctor: Preflight checks for the local ComfyUI backend and optional model setup.

`run_doctor` asks a running ComfyUI (`/system_stats`, `/object_info`) whether the node classes and model
files each Mode 8 preset needs are available. `setup_models` downloads missing model files straight into a
ComfyUI install's `models/` tree. Filenames honor the same `MODE8_*` overrides as `mode8.gen`.
"""
from __future__ import annotations

import json
import os
import shutil
import urllib.error
import urllib.request
from typing import Any

from .errors import InputError, failure_info
from .gen import MODEL_DEFAULTS, PRESETS, _comfy_url, _http, model_name

HF = "https://huggingface.co"

# Catalog of required ComfyUI models. `filename` is the default; `env_var` overrides it.
MODEL_MANIFEST: list[dict[str, Any]] = [
    {
        "key": "klein_unet",
        "filename": MODEL_DEFAULTS["MODE8_KLEIN_UNET"],
        "env_var": "MODE8_KLEIN_UNET",
        "subfolder": "diffusion_models",
        "loader": ("UNETLoader", "unet_name"),
        "hf_repo": "black-forest-labs/FLUX.2-klein-4b-fp8",
        "hf_path": "flux-2-klein-4b-fp8.safetensors",
        "license": "Apache-2.0",
        "presets": ["kleinedit"],
    },
    {
        "key": "klein_clip",
        "filename": MODEL_DEFAULTS["MODE8_KLEIN_CLIP"],
        "env_var": "MODE8_KLEIN_CLIP",
        "subfolder": "text_encoders",
        "loader": ("CLIPLoader", "clip_name"),
        "hf_repo": "Comfy-Org/z_image_turbo",
        "hf_path": "split_files/text_encoders/qwen_3_4b.safetensors",
        "license": "Apache-2.0",
        "presets": ["kleinedit"],
    },
    {
        "key": "klein_vae",
        "filename": MODEL_DEFAULTS["MODE8_KLEIN_VAE"],
        "env_var": "MODE8_KLEIN_VAE",
        "subfolder": "vae",
        "loader": ("VAELoader", "vae_name"),
        "hf_repo": "Comfy-Org/flux2-dev",
        "hf_path": "split_files/vae/flux2-vae.safetensors",
        "license": "Apache-2.0",
        "presets": ["kleinedit"],
    },
    {
        "key": "zimage_unet",
        "filename": MODEL_DEFAULTS["MODE8_ZIMAGE_UNET"],
        "env_var": "MODE8_ZIMAGE_UNET",
        "subfolder": "diffusion_models",
        "loader": ("UNETLoader", "unet_name"),
        "hf_repo": "Comfy-Org/z_image_turbo",
        "hf_path": "split_files/diffusion_models/z_image_turbo_bf16.safetensors",
        "license": "Apache-2.0",
        "presets": ["zctrl", "style"],
    },
    {
        "key": "zimage_clip",
        "filename": MODEL_DEFAULTS["MODE8_ZIMAGE_CLIP"],
        "env_var": "MODE8_ZIMAGE_CLIP",
        "subfolder": "text_encoders",
        "loader": ("CLIPLoader", "clip_name"),
        "hf_repo": "Comfy-Org/z_image_turbo",
        "hf_path": "split_files/text_encoders/qwen_3_4b.safetensors",
        "license": "Apache-2.0",
        "presets": ["zctrl", "style"],
    },
    {
        "key": "zimage_vae",
        "filename": MODEL_DEFAULTS["MODE8_ZIMAGE_VAE"],
        "env_var": "MODE8_ZIMAGE_VAE",
        "subfolder": "vae",
        "loader": ("VAELoader", "vae_name"),
        "hf_repo": "Comfy-Org/z_image_turbo",
        "hf_path": "split_files/vae/ae.safetensors",
        "license": "Apache-2.0",
        "presets": ["zctrl", "style"],
    },
    {
        "key": "zimage_controlnet",
        "filename": MODEL_DEFAULTS["MODE8_ZIMAGE_CN"],
        "env_var": "MODE8_ZIMAGE_CN",
        "subfolder": "model_patches",
        "loader": ("ModelPatchLoader", "name"),
        "hf_repo": "alibaba-pai/Z-Image-Turbo-Fun-Controlnet-Union",
        "hf_path": "Z-Image-Turbo-Fun-Controlnet-Union.safetensors",
        "license": "Apache-2.0",
        "presets": ["zctrl"],
    },
    {
        "key": "zimage_pixel_lora",
        "filename": MODEL_DEFAULTS["MODE8_ZIMAGE_LORA"],
        "env_var": "MODE8_ZIMAGE_LORA",
        "subfolder": "loras",
        "loader": ("LoraLoaderModelOnly", "lora_name"),
        "hf_repo": "tarn59/pixel_art_style_lora_z_image_turbo",
        "hf_path": "pixel_art_style_z_image_turbo.safetensors",
        "license": "Apache-2.0",
        "presets": ["zctrl", "style"],
    },
]
for _m in MODEL_MANIFEST:
    _m["url"] = f"{HF}/{_m['hf_repo']}/resolve/main/{_m['hf_path']}"

# Node classes each preset's bundled workflow uses.
REQUIRED_NODES: dict[str, list[str]] = {
    "kleinedit": [
        "UNETLoader", "CLIPLoader", "VAELoader", "CLIPTextEncode", "ConditioningZeroOut", "LoadImage",
        "VAEEncode", "ReferenceLatent", "CFGGuider", "KSamplerSelect", "Flux2Scheduler", "RandomNoise",
        "EmptyFlux2LatentImage", "SamplerCustomAdvanced", "VAEDecode", "SaveImage",
    ],
    "zctrl": [
        "UNETLoader", "LoraLoaderModelOnly", "ModelSamplingAuraFlow", "ModelPatchLoader", "VAELoader",
        "LoadImage", "Canny", "QwenImageDiffsynthControlnet", "CLIPLoader", "CLIPTextEncode",
        "ConditioningZeroOut", "EmptySD3LatentImage", "KSampler", "VAEDecode", "SaveImage",
    ],
    "style": [
        "UNETLoader", "LoraLoaderModelOnly", "ModelSamplingAuraFlow", "CLIPLoader", "CLIPTextEncode",
        "ConditioningZeroOut", "EmptySD3LatentImage", "KSampler", "VAELoader", "VAEDecode", "SaveImage",
    ],
}


def _presets_for(preset: str) -> list[str]:
    if preset == "all":
        return list(PRESETS)
    if preset not in PRESETS:
        raise InputError(f"unknown preset {preset!r}; expected one of {PRESETS + ('all',)}")
    return [preset]


def manifest_for(preset: str = "all") -> list[dict]:
    """Return manifest entries (with resolved `filename` honoring MODE8_* overrides) for a preset or `all`."""
    wanted = set(_presets_for(preset))
    out = []
    for m in MODEL_MANIFEST:
        if wanted & set(m["presets"]):
            e = dict(m)
            e["filename"] = model_name(m["env_var"])
            e["overridden"] = e["filename"] != m["filename"]
            out.append(e)
    return out


def _loader_choices(object_info: dict, cls: str, field: str) -> list[str] | None:
    """Extract the dropdown choices of a loader input from /object_info (None if the node is absent)."""
    node = object_info.get(cls)
    if not isinstance(node, dict):
        return None
    spec = (node.get("input", {}).get("required", {}) or {}).get(field)
    if not spec:
        return []
    first = spec[0] if isinstance(spec, list) and spec else spec
    if isinstance(first, list):
        return [str(x) for x in first]
    # Newer ComfyUI COMBO format: ["COMBO", {"options": [...]}]
    if isinstance(spec, list) and len(spec) > 1 and isinstance(spec[1], dict):
        return [str(x) for x in spec[1].get("options", [])]
    return []


def _matches(filename: str, choices: list[str]) -> bool:
    # ComfyUI lists models relative to their folder, possibly inside subdirectories.
    return any(c == filename or c.replace("\\", "/").rsplit("/", 1)[-1] == filename for c in choices)


def run_doctor(comfy_url: str | None = None, preset: str = "all") -> dict:
    """Check ComfyUI reachability, node classes and model availability per preset.

    ``pass`` is true when ComfyUI is reachable and every checked preset is ready (the CLI exits 1
    otherwise). A failed probe is reported as ``failure: {type, msg}`` (``null`` when none failed).
    """
    if comfy_url is not None and not isinstance(comfy_url, str):
        raise InputError(f"comfy_url must be a string, got {type(comfy_url).__name__}")
    url = (comfy_url or _comfy_url()).rstrip("/")
    presets = _presets_for(preset)
    report: dict[str, Any] = {
        "pass": False,
        "reachable": False,
        "comfy_url": url,
        "presets": {p: False for p in presets},
        "missing_nodes": {},
        "missing_models": [],
        "hints": [],
        "failure": None,
    }
    try:
        stats = json.loads(_http("/system_stats", timeout=5, base_url=url))
        report["reachable"] = True
        report["system"] = {
            "comfyui_version": (stats.get("system") or {}).get("comfyui_version"),
            "devices": [d.get("name") for d in stats.get("devices", []) if isinstance(d, dict)],
        }
    except Exception as exc:  # noqa: BLE001 - surface any connection failure as structured JSON
        report["failure"] = failure_info(exc)
        report["hints"].append(f"Start ComfyUI (e.g. `python main.py --listen 127.0.0.1 --port 8188`) or set COMFY_URL (tried {url}).")
        return report

    try:
        info = json.loads(_http("/object_info", timeout=30, base_url=url))
    except Exception as exc:  # noqa: BLE001
        report["failure"] = {"type": type(exc).__name__, "msg": f"/object_info failed: {exc}"}
        report["hints"].append("ComfyUI answered /system_stats but not /object_info; check the server log.")
        return report

    missing_models: dict[str, dict] = {}
    for p in presets:
        nodes = [n for n in REQUIRED_NODES[p] if n not in info]
        if nodes:
            report["missing_nodes"][p] = nodes
        models_ok = True
        for m in manifest_for(p):
            cls, field = m["loader"]
            choices = _loader_choices(info, cls, field)
            if choices is not None and _matches(m["filename"], choices):
                continue
            models_ok = False
            entry = missing_models.setdefault(m["filename"], {
                "filename": m["filename"],
                "env_var": m["env_var"],
                "subfolder": m["subfolder"],
                "url": m["url"],
                "presets": [],
            })
            if p not in entry["presets"]:
                entry["presets"].append(p)
        report["presets"][p] = not nodes and models_ok
    report["missing_models"] = list(missing_models.values())

    if report["missing_nodes"]:
        report["hints"].append(
            "Missing node classes: update ComfyUI to a recent release (FLUX.2 Klein and Z-Image nodes ship in core)."
        )
    if report["missing_models"]:
        report["hints"].append(
            "Download missing models with `mode8 setup --comfy-dir /path/to/ComfyUI`, place them under "
            "ComfyUI/models/<subfolder>/, or point MODE8_* env vars at filenames you already have."
        )
    report["pass"] = bool(report["reachable"]) and all(bool(v) for v in report["presets"].values())
    if report["pass"]:
        report["hints"].append("All checked presets are ready.")
    return report


def _download(url: str, dest: str, timeout: int = 60) -> int:
    """Stream `url` to `dest.part` and atomically move it into place. Returns bytes written."""
    headers = {"User-Agent": "mode8-doctor"}
    token = os.environ.get("HF_TOKEN")
    if token and url.startswith(HF):
        headers["Authorization"] = f"Bearer {token}"
    part = dest + ".part"
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp, open(part, "wb") as fh:
            shutil.copyfileobj(resp, fh, length=1 << 20)
        size = os.path.getsize(part)
        if size == 0:
            raise RuntimeError(f"empty download from {url}")
        os.replace(part, dest)
        return size
    except BaseException as exc:
        if isinstance(exc, urllib.error.HTTPError):
            exc.close()  # the error owns the response body; do not leak it
        if os.path.exists(part):
            os.remove(part)
        raise


def setup_models(comfy_dir: str, preset: str = "kleinedit", dry_run: bool = False) -> dict:
    """Download the models a preset needs into `<comfy_dir>/models/<subfolder>/`, skipping existing files."""
    models_root = os.path.join(os.path.abspath(comfy_dir), "models")
    report: dict[str, Any] = {
        "comfy_dir": os.path.abspath(comfy_dir),
        "preset": preset,
        "dry_run": dry_run,
        "files": [],
        "pass": True,
    }
    seen: set[str] = set()
    for m in manifest_for(preset):
        dest = os.path.join(models_root, m["subfolder"], m["filename"])
        if dest in seen:
            continue
        seen.add(dest)
        item = {"filename": m["filename"], "path": dest, "url": m["url"], "license": m["license"], "presets": m["presets"]}
        if os.path.isfile(dest) and os.path.getsize(dest) > 0:
            item["status"] = "exists"
        elif m["overridden"]:
            item["status"] = "skipped"
            item["reason"] = f"{m['env_var']} overrides the default filename; no known download URL for it"
        elif dry_run:
            item["status"] = "would_download"
        else:
            try:
                item["bytes"] = _download(m["url"], dest)
                item["status"] = "downloaded"
            except Exception as exc:  # noqa: BLE001
                item["status"] = "failed"
                item["failure"] = failure_info(exc)
                report["pass"] = False
        report["files"].append(item)
    if not os.path.isdir(os.path.abspath(comfy_dir)):
        report.setdefault("warnings", []).append(f"{comfy_dir} does not exist yet; it will be created on download")
    return report
