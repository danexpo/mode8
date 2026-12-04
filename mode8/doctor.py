"""mode8.doctor: Preflight checks for the local ComfyUI backend and optional model setup.

`run_doctor` asks a running ComfyUI (`/system_stats`, `/object_info`) whether the node classes and model
files each Mode 8 preset needs are available. `setup_models` downloads missing model files straight into a
ComfyUI install's `models/` tree. Filenames honor the same `MODE8_*` overrides as `mode8.gen`.
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from .errors import InputError, failure_info
from . import gen as _gen
from .gen import MODEL_DEFAULTS, PRESETS, _http, model_name
from .project import COMFY_URL_SOURCE_WORDS, comfy_url_setting, resolve_comfy_start

HF = "https://huggingface.co"

# Catalog of required ComfyUI models. `filename` is the default; `env_var` overrides it.
MODEL_MANIFEST: list[dict[str, Any]] = [
    {
        "key": "klein_unet",
        "size_bytes": 4070624520,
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
        "size_bytes": 8044982048,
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
        "size_bytes": 336213556,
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
        "size_bytes": 12309866400,
        "filename": MODEL_DEFAULTS["MODE8_ZIMAGE_UNET"],
        "env_var": "MODE8_ZIMAGE_UNET",
        "subfolder": "diffusion_models",
        "loader": ("UNETLoader", "unet_name"),
        "hf_repo": "Comfy-Org/z_image_turbo",
        "hf_path": "split_files/diffusion_models/z_image_turbo_bf16.safetensors",
        "license": "Apache-2.0",
        "presets": ["style"],
    },
    {
        "key": "zimage_clip",
        "size_bytes": 8044982048,
        "filename": MODEL_DEFAULTS["MODE8_ZIMAGE_CLIP"],
        "env_var": "MODE8_ZIMAGE_CLIP",
        "subfolder": "text_encoders",
        "loader": ("CLIPLoader", "clip_name"),
        "hf_repo": "Comfy-Org/z_image_turbo",
        "hf_path": "split_files/text_encoders/qwen_3_4b.safetensors",
        "license": "Apache-2.0",
        "presets": ["style"],
    },
    {
        "key": "zimage_vae",
        "size_bytes": 335304388,
        "filename": MODEL_DEFAULTS["MODE8_ZIMAGE_VAE"],
        "env_var": "MODE8_ZIMAGE_VAE",
        "subfolder": "vae",
        "loader": ("VAELoader", "vae_name"),
        "hf_repo": "Comfy-Org/z_image_turbo",
        "hf_path": "split_files/vae/ae.safetensors",
        "license": "Apache-2.0",
        "presets": ["style"],
    },
    {
        "key": "zimage_pixel_lora",
        "size_bytes": 170128328,
        "filename": MODEL_DEFAULTS["MODE8_ZIMAGE_LORA"],
        "env_var": "MODE8_ZIMAGE_LORA",
        "subfolder": "loras",
        "loader": ("LoraLoaderModelOnly", "lora_name"),
        "hf_repo": "tarn59/pixel_art_style_lora_z_image_turbo",
        "hf_path": "pixel_art_style_z_image_turbo.safetensors",
        "license": "Apache-2.0",
        "presets": ["style"],
    },
]
for _m in MODEL_MANIFEST:
    _m["url"] = f"{HF}/{_m['hf_repo']}/resolve/main/{_m['hf_path']}"
# `size_bytes` is the upstream file size when this manifest was written (for progress and the dry-run total);
# a download reports the real size it received.


def model_url(m: dict) -> str:
    """Download URL of manifest entry `m`; ``HF_ENDPOINT`` (the Hugging Face mirror variable) replaces
    https://huggingface.co, for mirrors and local caches."""
    base = (os.environ.get("HF_ENDPOINT") or HF).rstrip("/")
    return f"{base}/{m['hf_repo']}/resolve/main/{m['hf_path']}"

# Node classes each preset's bundled workflow uses.
REQUIRED_NODES: dict[str, list[str]] = {
    "kleinedit": [
        "UNETLoader", "CLIPLoader", "VAELoader", "CLIPTextEncode", "ConditioningZeroOut", "LoadImage",
        "VAEEncode", "ReferenceLatent", "CFGGuider", "KSamplerSelect", "Flux2Scheduler", "RandomNoise",
        "EmptyFlux2LatentImage", "SamplerCustomAdvanced", "VAEDecode", "SaveImage",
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


def environment() -> dict:
    """What doctor reports about this machine: versions, optional extras (found without importing them) and
    the Godot binary `mode8 verify` would use."""
    import importlib.util

    from . import __version__

    def has(mod: str) -> bool:
        try:
            return importlib.util.find_spec(mod) is not None
        except (ImportError, ValueError):
            return False

    godot = os.environ.get("GODOT_BIN") or "godot"
    return {
        "mode8_version": __version__,
        "python": platform.python_version(),
        "python_executable": sys.executable,
        "platform": f"{platform.system()} {platform.machine()}".strip(),
        "extras": {"mcp": has("mcp"), "studio": has("starlette") and has("uvicorn")},
        "godot": shutil.which(godot),
    }


def _art_types_using(preset: str) -> list[str]:
    """The `mode8 gen --art-type` profiles whose default preset is `preset`."""
    from .gen import ART_TYPE_ORDER, ART_TYPES

    return [a for a in ART_TYPE_ORDER if ART_TYPES.get(a, {}).get("preset") == preset]


def _candidate_comfy_dirs() -> list[str]:
    """Standard ComfyUI install directories for the current OS (ComfyUI Desktop + CLI/manual)."""
    home = os.path.expanduser("~")
    cands = [
        os.path.join(home, "Documents", "ComfyUI"),   # ComfyUI Desktop default on Windows & macOS
        os.path.join(home, "ComfyUI"),                # manual clone / comfy-cli default
        os.path.join(home, ".local", "share", "ComfyUI"),
    ]
    if platform.system() == "Windows":
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            cands.append(os.path.join(local_app, "ComfyUI"))
    out: list[str] = []
    seen: set[str] = set()
    for p in cands:
        ap = os.path.abspath(p)
        if ap not in seen:
            seen.add(ap)
            out.append(ap)
    return out


def detect_comfy_dir(comfy_url: str | None = None) -> tuple[str | None, str | None]:
    """Locate a local ComfyUI install directory without asking the user to hunt for it.

    Checks in order:
      1. A running local ComfyUI's ``/internal/folder_paths`` (``source="running"``).
      2. ``MODE8_COMFY_DIR`` or ``COMFY_DIR`` environment variable (``source="env"``).
      3. Standard OS install folders (``~/Documents/ComfyUI`` for ComfyUI Desktop, ``~/ComfyUI``,
         ``~/.local/share/ComfyUI``) that contain ``models/`` or ``main.py`` (``source="detected"``).
    """
    setting = comfy_url_setting(comfy_url or None)
    running = _local_comfy_dir(setting["url"])
    if running:
        return running, "running"
    for var in ("MODE8_COMFY_DIR", "COMFY_DIR"):
        raw = os.environ.get(var, "").strip()
        if raw:
            return os.path.abspath(os.path.expanduser(raw)), "env"
    for cand in _candidate_comfy_dirs():
        if os.path.isdir(os.path.join(cand, "models")) or os.path.isfile(os.path.join(cand, "main.py")):
            return cand, "detected"
    return None, None


def _local_comfy_dir(url: str) -> str | None:
    """The ComfyUI install directory of a ComfyUI running on this machine (from its ``/internal/folder_paths``),
    so a hint can name the exact ``--comfy-dir``; None when unknown or remote."""
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if host not in ("127.0.0.1", "localhost", "::1", "0.0.0.0"):
        return None
    try:
        paths = json.loads(_http("/internal/folder_paths", timeout=5, base_url=url))
    except Exception:  # noqa: BLE001 - older ComfyUI, or not answering: no directory hint
        return None
    for folder in paths.get("checkpoints") or paths.get("vae") or []:
        models = os.path.dirname(str(folder))
        if os.path.basename(models) == "models" and os.path.isdir(models):
            return os.path.dirname(models)
    return None


def _setup_presets(missing: list[dict], not_ready: list[str]) -> list[str]:
    """The fewest presets whose `mode8 setup` downloads cover every missing model file."""
    need = {m["filename"] for m in missing}
    if not need:
        return []
    files_of = {p: {m["filename"] for m in manifest_for(p)} for p in PRESETS}
    covering = [p for p in PRESETS if need <= files_of[p]]
    if covering:  # the smallest preset that covers them 
        return [min(covering, key=lambda p: (p not in not_ready, len(files_of[p]), PRESETS.index(p)))]
    return ["all"]


def _start_command() -> str:
    """How to start ComfyUI: MODE8_COMFY_START, else mode8.toml comfy_start, else the stock command."""
    return (resolve_comfy_start() or getattr(_gen, "COMFY_START_COMMAND", None)
            or "python main.py --listen 127.0.0.1 --port 8188")


def run_doctor(comfy_url: str | None = None, preset: str = "all") -> dict:
    """Check ComfyUI reachability, node classes and model availability per preset.

    ``pass`` is true when ComfyUI is reachable and every checked preset is ready (the CLI exits 1
    otherwise). A failed probe is reported as ``failure: {type, msg}`` (``null`` when none failed).
    ``environment`` describes this machine (versions, extras, Godot); ``setup_commands`` holds the exact
    ``mode8 setup`` command(s) that download the missing models (``--comfy-dir`` is the running ComfyUI's
    own directory when it is local, else a placeholder), and ``hints`` repeats them in words.
    """
    if comfy_url is not None and not isinstance(comfy_url, str):
        raise InputError(f"comfy_url must be a string, got {type(comfy_url).__name__}", param="comfy_url")
    # --comfy-url > COMFY_URL > the nearest mode8.toml comfy_url > default: the one resolver gen, inpaint,
    # cast and Studio use (mode8.project.comfy_url_setting).
    setting = comfy_url_setting(comfy_url or None)
    url = setting["url"]
    presets = _presets_for(preset)
    report: dict[str, Any] = {
        "pass": False,
        "reachable": False,
        "comfy_url": url,
        "comfy_url_source": setting["source"],
        # T1-8: the opt-in command gen runs to (re)start a ComfyUI that died (MODE8_COMFY_START > mode8.toml
        # comfy_start); None = gen never starts a server.
        "comfy_start": resolve_comfy_start(),
        "comfy_start_source": ("env" if os.environ.get("MODE8_COMFY_START", "").strip() else
                               "project" if resolve_comfy_start() else None),
        "presets": {p: False for p in presets},
        "missing_nodes": {},
        "missing_models": [],
        "setup_commands": [],
        "hints": [],
        "failure": None,
        "environment": environment(),
        "preset_art_types": {p: _art_types_using(p) for p in presets},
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
        report["hints"].append(f"Start ComfyUI (e.g. `{_start_command()}`) or point Mode 8 at it with "
                               f"--comfy-url / COMFY_URL / mode8.toml comfy_url (tried {url}, "
                               f"{COMFY_URL_SOURCE_WORDS[setting['source']]}).")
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
                "size_bytes": m.get("size_bytes"),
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
        not_ready = [p for p, ok in report["presets"].items() if not ok]
        comfy_dir = _local_comfy_dir(url) or detect_comfy_dir(url)[0]
        report["comfy_dir"] = comfy_dir
        target = comfy_dir or ("~/Documents/ComfyUI" if platform.system() in ("Windows", "Darwin") else "/path/to/ComfyUI")
        report["setup_commands"] = [f"mode8 setup --comfy-dir {_shell_quote(target)} --preset {p}"
                                    for p in _setup_presets(report["missing_models"], not_ready)]
        total = sum(int(m.get("size_bytes") or 0) for m in report["missing_models"])
        report["hints"].append(
            f"Download the {len(report['missing_models'])} missing model(s)"
            + (f" (about {total / 1e9:.1f} GB)" if total else "") + " with: "
            + " ; ".join(f"`{c}`" for c in report["setup_commands"])
            + ". Or place them under ComfyUI/models/<subfolder>/, or point MODE8_* env vars at files you have."
        )
    report["pass"] = bool(report["reachable"]) and all(bool(v) for v in report["presets"].values())
    if report["pass"]:
        report["hints"].append("All checked presets are ready.")
    return report


def _shell_quote(path: str) -> str:
    """Quote a path for the current OS shell (double quotes on Windows/PowerShell, shlex on POSIX)."""
    if platform.system() == "Windows":
        if not path or any(ch.isspace() or ch in '&|<>^();$"\'' for ch in path):
            return '"' + path.replace('"', '\\"') + '"'
        return path
    import shlex

    return shlex.quote(path)


ProgressFn = Callable[[dict], None]


def _download(url: str, dest: str, timeout: int = 60, on_progress: ProgressFn | None = None,
              expected: int | None = None) -> int:
    """Stream `url` to `dest.part` and atomically move it into place. Returns bytes written.

    An existing ``dest.part`` (an interrupted download) is resumed with an HTTP ``Range`` request; a server
    that ignores the range restarts it from zero. `on_progress` gets ``{"bytes_done", "bytes_total"}`` events.
    The ``.part`` file is kept after a failure, so the next ``mode8 setup`` resumes it.
    """
    headers = {"User-Agent": "mode8-setup"}
    token = os.environ.get("HF_TOKEN")
    if token and url.startswith((HF, (os.environ.get("HF_ENDPOINT") or HF).rstrip("/"))):
        headers["Authorization"] = f"Bearer {token}"
    part = dest + ".part"
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    have = os.path.getsize(part) if os.path.isfile(part) else 0
    if have:
        headers["Range"] = f"bytes={have}-"
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", None) or getattr(resp, "code", None) or 200
            resp_headers = getattr(resp, "headers", None)
            length = resp_headers.get("Content-Length") if resp_headers is not None else None
            resumed = bool(have) and status == 206
            done = have if resumed else 0
            declared = (done + int(length)) if length and str(length).isdigit() else None
            total = declared or expected or 0  # for progress only; completeness is checked against `declared`
            last = 0.0
            with open(part, "ab" if resumed else "wb") as fh:
                while True:
                    chunk = resp.read(1 << 20)
                    if not chunk:
                        break
                    fh.write(chunk)
                    done += len(chunk)
                    now = time.monotonic()
                    if on_progress and now - last >= 0.2:
                        last = now
                        on_progress({"bytes_done": done, "bytes_total": total})
        size = os.path.getsize(part)
        if size == 0:
            raise RuntimeError(f"empty download from {url}")
        if declared and size < declared:  # the server closed the connection early: keep the .part to resume
            raise RuntimeError(f"incomplete download from {url}: {size} of {total} bytes; run setup again to resume")
        if on_progress:
            on_progress({"bytes_done": size, "bytes_total": declared or size})
        os.replace(part, dest)
        return size
    except BaseException as exc:
        if isinstance(exc, urllib.error.HTTPError):
            exc.close()  # the error owns the response body; do not leak it
            if exc.code == 416 and os.path.exists(part):  # the range is past the end: the .part is stale
                os.remove(part)
        if os.path.exists(part) and os.path.getsize(part) == 0:
            os.remove(part)
        raise


def setup_models(comfy_dir: str | None = None, preset: str = "kleinedit", dry_run: bool = False,
                 on_progress: ProgressFn | None = None, comfy_url: str | None = None) -> dict:
    """Download the models a preset needs into `<comfy_dir>/models/<subfolder>/`, skipping existing files.

    When `comfy_dir` is omitted, :func:`detect_comfy_dir` looks for a running local ComfyUI,
    ``MODE8_COMFY_DIR`` / ``COMFY_DIR``, or standard OS ComfyUI Desktop / CLI install directories.
    Each file reports its ``size_bytes`` (the known upstream size; ``bytes`` once downloaded) and the report
    ``total_bytes`` still to download plus the disk space ``free_bytes`` where it goes. An interrupted
    download resumes from its ``.part`` file on the next run. `on_progress(event)` receives
    ``{"event": "download", "filename", "index", "count", "bytes_done", "bytes_total"}`` while a file streams.
    """
    if comfy_dir is None or (isinstance(comfy_dir, str) and not comfy_dir.strip()):
        detected, source = detect_comfy_dir(comfy_url)
        if not detected:
            raise InputError(
                "could not auto-detect a local ComfyUI folder; pass --comfy-dir DIR",
                param="comfy_dir",
                hint="Start ComfyUI Desktop so Mode 8 can detect its folder, set MODE8_COMFY_DIR, or pass "
                     "--comfy-dir <path> (e.g. ~/Documents/ComfyUI on Windows/macOS or ~/ComfyUI on Linux).",
            )
        comfy_dir = detected
        comfy_dir_source = source or "detected"
    else:
        comfy_dir = os.path.expanduser(comfy_dir)
        comfy_dir_source = "flag"
    models_root = os.path.join(os.path.abspath(comfy_dir), "models")
    report: dict[str, Any] = {
        "comfy_dir": os.path.abspath(comfy_dir),
        "comfy_dir_source": comfy_dir_source,
        "preset": preset,
        "dry_run": dry_run,
        "files": [],
        "pass": True,
    }
    seen: set[str] = set()
    todo: list[tuple[dict, dict]] = []
    for m in manifest_for(preset):
        dest = os.path.join(models_root, m["subfolder"], m["filename"])
        if dest in seen:
            continue
        seen.add(dest)
        item = {"filename": m["filename"], "path": dest, "url": model_url(m), "license": m["license"],
                "presets": m["presets"], "size_bytes": m.get("size_bytes")}
        if os.path.isfile(dest) and os.path.getsize(dest) > 0:
            item["status"] = "exists"
            item["bytes"] = os.path.getsize(dest)
        elif m["overridden"]:
            item["status"] = "skipped"
            item["reason"] = f"{m['env_var']} overrides the default filename; no known download URL for it"
        else:
            part = dest + ".part"
            if os.path.isfile(part) and os.path.getsize(part) > 0:
                item["partial_bytes"] = os.path.getsize(part)
            item["status"] = "would_download"
            todo.append((item, m))
        report["files"].append(item)
    report["total_bytes"] = sum(int(i.get("size_bytes") or 0) - int(i.get("partial_bytes") or 0) for i, _ in todo)
    probe = os.path.abspath(comfy_dir)
    while not os.path.isdir(probe) and os.path.dirname(probe) != probe:
        probe = os.path.dirname(probe)
    try:
        report["free_bytes"] = shutil.disk_usage(probe).free
    except OSError:
        report["free_bytes"] = None
    if not dry_run and todo and report["free_bytes"] is not None and report["total_bytes"] > report["free_bytes"]:
        report.setdefault("warnings", []).append(
            f"not enough disk space in {probe}: {report['total_bytes'] / 1e9:.1f} GB needed, "
            f"{report['free_bytes'] / 1e9:.1f} GB free")
    if not dry_run:
        for index, (item, m) in enumerate(todo, 1):
            def progress(ev: dict, _item=item, _index=index) -> None:
                if on_progress:
                    on_progress({"event": "download", "filename": _item["filename"], "index": _index,
                                 "count": len(todo), **ev})

            try:
                item["bytes"] = _download(item["url"], item["path"], on_progress=progress if on_progress else None,
                                          expected=m.get("size_bytes"))
                item["status"] = "downloaded"
                item.pop("partial_bytes", None)
            except Exception as exc:  # noqa: BLE001
                item["status"] = "failed"
                item["failure"] = failure_info(exc)
                part = item["path"] + ".part"
                if os.path.isfile(part):
                    item["partial_bytes"] = os.path.getsize(part)
                report["pass"] = False
    if not os.path.isdir(os.path.abspath(comfy_dir)):
        report.setdefault("warnings", []).append(f"{comfy_dir} does not exist yet; it will be created on download")
    return report
