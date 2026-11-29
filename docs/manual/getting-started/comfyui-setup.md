---
title: Set Up ComfyUI
summary: Connect Mode 8 to a local ComfyUI, download the open-weight models with mode8 setup, and confirm readiness with mode8 doctor.
order: 30
---

# Set Up ComfyUI

Mode 8's AI generation (`mode8 gen`, `mode8 inpaint`, `mode8 cast` and the Studio's AI pane) runs on **your own** [ComfyUI](https://github.com/comfyanonymous/ComfyUI) server with open-weight, Apache-2.0 models. Mode 8 talks to ComfyUI over its local HTTP API and needs no custom nodes. This page covers the three steps: run ComfyUI, fetch the models with `mode8 setup`, and check everything with `mode8 doctor`.

> [!NOTE]
> You can skip this page entirely and still use most of Mode 8. Drafts, tiles, animation, export, palette swaps, VFX, UI kits, fonts, import, lint, layers and the Studio editor all run on the CPU.

## The three presets

Every generation uses one of three ComfyUI workflow presets. Each needs its own models.

| Preset | Models | Best for |
|---|---|---|
| `kleinedit` (recommended) | FLUX.2 Klein 4B + Qwen3-4B text encoder + FLUX.2 VAE | Draft-guided sprites, masked inpainting, `--ref` style locking. About 8 to 13 GB of VRAM. |
| `zctrl` | Z-Image-Turbo + Fun-ControlNet-Union + pixel-art LoRA | A fast alternative that locks to the draft's edges (Canny) |
| `style` | Z-Image-Turbo + pixel-art LoRA | Text-to-image portraits, isometric assets, scenes, icons and seamless tiles |

You rarely pick a preset by hand: each [art type](../concepts/art-types.md) chooses one for you (`sprite` and `topdown` use `kleinedit`, the rest use `style`).

## 1. Run ComfyUI

Install ComfyUI by following its own instructions, then start it so it listens on the default address Mode 8 expects:

```bash
python main.py --listen 127.0.0.1 --port 8188
```

A recent ComfyUI release is enough. The FLUX.2 Klein and Z-Image nodes Mode 8 uses ship in core ComfyUI.

## 2. Download the models with mode8 setup

`mode8 setup` downloads exactly the files a preset needs from Hugging Face into your ComfyUI's `models/` folders. Do a dry run first to see the plan:

```bash
$ mode8 setup --comfy-dir ./ComfyUI --preset kleinedit --dry-run
{"ok": true, "comfy_dir": ".../ComfyUI", "preset": "kleinedit", "dry_run": true, "files": [
  {"filename": "flux-2-klein-4b-fp8.safetensors", "path": ".../ComfyUI/models/diffusion_models/flux-2-klein-4b-fp8.safetensors", "url": "https://huggingface.co/black-forest-labs/FLUX.2-klein-4b-fp8/resolve/main/flux-2-klein-4b-fp8.safetensors", "license": "Apache-2.0", "presets": ["kleinedit"], "status": "would_download"},
  {"filename": "qwen_3_4b.safetensors", "path": ".../ComfyUI/models/text_encoders/qwen_3_4b.safetensors", ..., "status": "would_download"},
  {"filename": "flux2-vae.safetensors", "path": ".../ComfyUI/models/vae/flux2-vae.safetensors", ..., "status": "would_download"}],
 "pass": true}
```

Drop `--dry-run` to download for real. `--preset` takes `kleinedit` (the default), `zctrl`, `style` or `all`. With `all`, the full set is:

| File | ComfyUI folder | Presets |
|---|---|---|
| `flux-2-klein-4b-fp8.safetensors` | `models/diffusion_models/` | `kleinedit` |
| `qwen_3_4b.safetensors` | `models/text_encoders/` | `kleinedit` (also used by `zctrl` and `style`) |
| `flux2-vae.safetensors` | `models/vae/` | `kleinedit` |
| `z_image_turbo_bf16.safetensors` | `models/diffusion_models/` | `zctrl`, `style` |
| `ae.safetensors` | `models/vae/` | `zctrl`, `style` |
| `Z-Image-Turbo-Fun-Controlnet-Union.safetensors` | `models/model_patches/` | `zctrl` |
| `pixel_art_style_z_image_turbo.safetensors` | `models/loras/` | `zctrl`, `style` |

Each file's `status` tells you what happened: `would_download` (dry run), `downloaded`, `exists` (already there, skipped), `skipped` (you pointed an environment variable at a different file, see below) or `failed` (with a `failure: {type, msg}`). A failed download makes the report's `pass` false and the command exit `1`. Re-running is safe: files that already exist are never downloaded twice.

If a download needs a Hugging Face token, set `HF_TOKEN` in the environment and Mode 8 sends it with requests to huggingface.co.

### Using model files you already have

If your ComfyUI already holds these models under different file names, skip the download and tell Mode 8 the names instead. Set these environment variables before running `mode8` (or starting the Studio):

| Variable | Overrides |
|---|---|
| `MODE8_KLEIN_UNET`, `MODE8_KLEIN_CLIP`, `MODE8_KLEIN_VAE` | The `kleinedit` model, text encoder and VAE |
| `MODE8_ZIMAGE_UNET`, `MODE8_ZIMAGE_CLIP`, `MODE8_ZIMAGE_VAE` | The Z-Image model, text encoder and VAE |
| `MODE8_ZIMAGE_CN`, `MODE8_ZIMAGE_LORA` | The ControlNet patch and the pixel-art LoRA |

## 3. Check readiness with mode8 doctor

`mode8 doctor` asks the running ComfyUI whether every node class and model file each preset needs is available. Here is what it says when ComfyUI is not running:

```bash
$ mode8 doctor
{"ok": true, "pass": false, "reachable": false, "comfy_url": "http://127.0.0.1:8188", "presets": {"kleinedit": false, "zctrl": false, "style": false}, "missing_nodes": {}, "missing_models": [], "hints": ["Start ComfyUI (e.g. `python main.py --listen 127.0.0.1 --port 8188`) or point Mode 8 at it with --comfy-url / COMFY_URL / mode8.toml comfy_url (tried http://127.0.0.1:8188)."], "failure": {"type": "URLError", "msg": "<urlopen error [Errno 111] Connection refused>"}}
```

Notice the two flags. `"ok": true` means the doctor itself ran fine. `"pass": false` means the check failed, so the command exits `1`. A problem found *inside* a successful report is described under `failure`, never under `error` (that key is reserved for the [error envelope](../reference/output-envelope.md)).

When ComfyUI is reachable, the report also carries a `system` block (ComfyUI version and devices), and per preset:

- `presets`: `true` for every preset that is ready to use.
- `missing_nodes`: node classes your ComfyUI lacks, per preset. Fix: update ComfyUI.
- `missing_models`: model files ComfyUI cannot see, each with its `filename`, the `subfolder` it belongs in, its download `url`, and the `env_var` that overrides it. Fix: `mode8 setup`, or move the file into place.
- `hints`: plain-language next steps.

Check a single preset with `--preset kleinedit` (or `zctrl`, `style`; the default is `all`). `"pass": true` and exit `0` mean you are ready to generate.

## Pointing Mode 8 at another ComfyUI

The default address is `http://127.0.0.1:8188`. Every command that talks to ComfyUI (`gen`, `inpaint`, `cast`, `doctor` and `studio`) picks the address the same way, first match wins:

1. The `--comfy-url URL` flag (`comfy_url` on the `mode8_gen` and `mode8_doctor` MCP tools).
2. The `COMFY_URL` environment variable.
3. `comfy_url` in the project's `mode8.toml`: the nearest one at or above the current folder (for the Studio, the project it opened).
4. `http://127.0.0.1:8188`.

So a GPU box on your network is easiest to set once per project, with `mode8 init --comfy-url URL` or by editing `mode8.toml`. Every command you then run inside that project uses it:

```bash
$ mode8 init ./studio-box --comfy-url http://127.0.0.1:9999
{"ok": true, "project_root": ".../studio-box", "created": true, "config": {"name": "studio-box", "version": 1, "default_palette": "nes_crimson_hero", "default_size": [32, 36], "comfy_url": "http://127.0.0.1:9999"}}
$ cd studio-box
$ mode8 doctor
{"ok": true, "pass": false, "reachable": false, "comfy_url": "http://127.0.0.1:9999", ...}
```

The report's `comfy_url` always shows the address that was actually tried.

## What happens when ComfyUI is down

Nothing breaks. Generation commands fail fast with a runtime error and exit `3`:

```bash
$ mode8 gen "blue mana potion in a round flask" --art-type icon --palette vibrant_16 --out potion.png
{"ok": false, "error": {"type": "RuntimeError", "msg": "ComfyUI not reachable at http://127.0.0.1:8188 (<urlopen error [Errno 111] Connection refused>). Start ComfyUI, or point Mode 8 at it with --comfy-url / COMFY_URL / mode8.toml comfy_url."}}
```

The Studio shows an "Offline — Pixel Editor Ready" badge in its AI pane and keeps every other tool working. An agent seeing `mode8 doctor` exit `1` should simply stay on the CPU-only commands.

> [!TIP]
> Bad input is checked *before* ComfyUI is contacted. For example, `--art-type sprite` without `--draft` is refused at once with an `InputError` (exit `2`), even while ComfyUI is offline, so you find mistakes without waiting for a render.

## See also

- [Your first project](first-project.md): use the setup end to end
- [Generating sprites](../guides/generating-sprites.md): `gen`, `inpaint`, `--art-type` and friends
- [Art types](../concepts/art-types.md): which preset each art type picks
- [Troubleshooting](../reference/troubleshooting.md)
