# Mode 8 Post-1.0 Roadmap & Watchlist

Tracked ideas to revisit as upstream open-weight models and tooling mature.

## 1. AI Layer & Character-Rig Decomposition (`Ming-Image-0.2-Design-Layer`)
- **Upstream:** [`inclusionAI/Ming-Image-0.2-Design-Layer`](https://huggingface.co/inclusionAI/Ming-Image-0.2-Design-Layer) (6B DiT, MIT license).
- **Why it matters for Mode 8:** Splits flat illustrations into occlusion-ordered RGBA layers, including semantic **2D character-rigging parts** (head, hair, arms, torso, props) and **bounding-box-guided (`xyxy`) object extraction**. Maps cleanly onto Mode 8's existing `mode8 parts` rig workflow and Studio's multi-layer stack (`mode8 layers` / `.aseprite` export).
- **Current blocker:** Validated on 80 GiB BF16 CUDA via custom `infer.py` / vLLM-Omni (`flash_attention_2`). No consumer 12–16 GB ComfyUI FP8/GGUF workflow yet.
- **Check-in trigger:** Revisit once community FP8/GGUF quantizations and ComfyUI nodes land; add as an optional `mode8 decompose` / Studio "Split to layers / rig parts" pass that snaps each returned RGBA layer back onto the sprite's pixel grid and palette.
- **Near-term UX takeaway (no new model needed):** Add bbox-guided "extract selection to new layer + inpaint behind" in Studio using the existing `mode8 inpaint` pipeline.

## 2. Local Retro Game Music & SFX
- **Idea:** Pair deterministic retro audio synthesis (tracker / SoundFont chiptune & FM synth for NES/SNES/PC-98) with local ComfyUI audio generation (e.g., ACE-Step 1.5) for offline game-ready BGM loops and SFX alongside Mode 8's visual assets.
