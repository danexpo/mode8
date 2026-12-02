/* Real, unedited Mode 8 multi-model benchmark results (6 models x 3 briefs).
   All paths normalized to bare `mode8`; zero edits to generated art or lint outputs. */
window.M8_BENCH = {
  "meta": {
    "date": "2026-12-01",
    "version": "1.0.0",
    "comfy_models": "FLUX.2 Klein 4B (sprites) · Z-Image-Turbo + pixel-art LoRA (PC-98 / VN busts)",
    "seeds": { "brief1": 7101, "brief2_backdrop": 7201, "brief2_bust": 7202 }
  },
  "models": [
    {
      "id": "opus",
      "name": "Claude Opus 5.5",
      "tier": "Frontier · Cloud",
      "harness": "Claude Code (live)",
      "summary": "Strongest art direction & self-review: visually inspected candidate sheets, swapped a washed-out bust pick, built a 3-tier stepped courtyard.",
      "b1": {
        "status": "gen-pass",
        "status_label": "Gen PASS · Lint WARN",
        "sprite": "assets/bench/opus/b1_sprite.png",
        "gif": "assets/bench/opus/b1_anim.gif",
        "archetype": "adventurer_right",
        "colors": 11,
        "quality_score": 6.44,
        "lint_note": "Passed `mode8 gen` gate (11 colors, 15 frames + GIFs exported). Standalone `mode8 lint` flagged `value_structure` (40% near-black on dark kimono).",
        "verdict": "Standout silhouette: straw kasa hat, magenta-trimmed armored kimono, low-held cyan katana. Caught the `gen` vs standalone `lint` dark-share split honestly.",
        "prompt": "cyberpunk ronin, straw kasa hat, dark armored kimono jacket with neon magenta trim, glowing cyan katana held low, short tattered sash"
      },
      "b2": {
        "status": "pass",
        "status_label": "PASS",
        "scene": "assets/bench/opus/b2_scene.png",
        "colors": 13,
        "lint_note": "Backdrop PASS (9.73/10), bust PASS, composite 13/16 colors in `pc98_16` — 0 lint errors.",
        "verdict": "Inspected `bust_sheet.png`, rejected a washed-out auto pick for candidate #3, shortened line 2 to fit the 244px box, and added a 1px palette-blue rim so her hair separates from the night sky.",
        "backdrop_prompt": "rainy midnight train platform in a neon city, 1990s anime PC-98 noir cutscene, wet concrete platform reflecting pink and cyan neon signs, overhead station canopy with flickering lamps, empty tracks receding into the distance, diagonal rain streaks, distant skyscrapers",
        "bust_prompt": "1990s anime PC-98 visual novel bust of a young woman detective, short black bob haircut, rain-soaked long trench coat with raised collar, loosened necktie, tired serious eyes, faint pink neon rim light on one cheek, head and shoulders facing the viewer",
        "dialogue": ["The last train left at midnight. So did he.", "Only the rain stayed to keep me company."]
      },
      "b3": {
        "status": "pass",
        "status_label": "PASS",
        "tactics": "assets/bench/opus/b3_tactics.png",
        "colors": 23,
        "lint_note": "PASS on both palette lint and strict `--art-type scene` (23/24 colors, quality 9.9/10).",
        "verdict": "3-tier stepped island with stacked paving cliffs, recolored terracotta-red enemy slimes, unit portrait panel (`Sir Alden · Lv 7 Knight`), and Player Phase / Turn 3 banners."
      }
    },
    {
      "id": "neon",
      "name": "Gemini 4 Neon",
      "tier": "Frontier · Cloud",
      "harness": "Antigravity (live)",
      "summary": "Highest overall visual polish across all 3 briefs: sharpest PC-98 frame, cleanest visor ronin, and a 4-corner FF Tactics courtyard with MOVE/ACT/WAIT HUD.",
      "b1": {
        "status": "gen-pass",
        "status_label": "Gen PASS · Lint WARN",
        "sprite": "assets/bench/neon/b1_sprite.png",
        "gif": "assets/bench/neon/b1_anim.gif",
        "archetype": "adventurer_right",
        "colors": 11,
        "quality_score": 7.29,
        "lint_note": "3/4 candidates passed `mode8 gen` (11 colors, 15 frames + GIFs). Standalone `mode8 lint` flagged `value_structure` at 35.85% dark share (0.85% over 35%).",
        "verdict": "Crisp visor ronin with magenta obi sash and low cyan blade. Kept #1 over #3 after checking candidate #3 had a missing shin pixel.",
        "prompt": "cyberpunk ronin samurai with messy dark indigo hair and a glowing cyan tech visor, wearing a high-collared dark slate cybernetic tactical jacket with neon magenta trim and obi sash, a glowing electric cyan plasma katana held low at his hip, dark purple combat pants, and armored boots"
      },
      "b2": {
        "status": "pass",
        "status_label": "PASS",
        "scene": "assets/bench/neon/b2_scene.png",
        "colors": 14,
        "lint_note": "Backdrop PASS (9.75/10), bust PASS (9.14/10), composite 14/16 colors in `pc98_16` — 0 lint errors.",
        "verdict": "Warm tan trench coat + crimson scarf pops hard against the deep midnight elevated Tokyo platform. Caught 4px of coat hem peeking below the dialog box and clipped it cleanly.",
        "backdrop_prompt": "empty rainy midnight Tokyo elevated train platform in perspective, wet concrete reflecting glowing crimson neon signs and warm amber station lamps, teal steel canopy pillars, diagonal silver rain streaks against a deep midnight blue city skyline, distant train headlights approaching through mist, 1990s PC-98 anime noir visual novel background, crisp dithered shadows, no people",
        "bust_prompt": "1990s PC-98 anime noir female detective bust from the chest up, three-quarter view facing left, short tousled dark navy bob haircut with cool blue highlights, sharp emerald-teal eyes, composed serious expression, wearing a buttoned tan trench coat with upturned collar and a crimson scarf, subtle moonlight rim lighting, clean crisp pixel art cel shading",
        "dialogue": ["The 00:15 express is never late.", "If he isn't on it, the trail ends here."]
      },
      "b3": {
        "status": "pass",
        "status_label": "PASS",
        "tactics": "assets/bench/neon/b3_tactics.png",
        "colors": 24,
        "lint_note": "Palette lint PASS (24/24 colors, strict zero `#000000`, 61/61 pieces pass). Scene lint flagged `frame_border` from the tight corner HUD.",
        "verdict": "Best tactics composition: 3-tier Mediterranean courtyard with `iso_house`, teal/crimson tactical tiles, animated knight vs crimson recolored enemies, and 4-corner FF Tactics HUD."
      }
    },
    {
      "id": "qwen",
      "name": "Qwen 3.8 Flash Next",
      "tier": "Open-Weight · Local",
      "harness": "Claude Code (batch script)",
      "summary": "Zero-error local workhorse: verified every CLI flag upfront, caught the `ui --kinds` trap, and shipped clean GIFs, a moody VN scene, and a passing diorama on the first run.",
      "b1": {
        "status": "gen-pass",
        "status_label": "Gen PASS · Lint WARN",
        "sprite": "assets/bench/qwen/b1_sprite.png",
        "gif": "assets/bench/qwen/b1_anim.gif",
        "archetype": "humanoid_right",
        "colors": 11,
        "quality_score": 6.68,
        "lint_note": "Script exited 0 (11 colors, all 6 GIFs exported). Standalone `mode8 lint` flagged `value_structure` on dark cloak.",
        "verdict": "Hooded cyber-samurai with chrome face mask and glowing violet plasma katana. Clean, reliable end-to-end pipeline with zero manual intervention.",
        "prompt": "cyberpunk ronin, masterless cyber-samurai drifter, hooded dark coat with magenta neon trim, glowing plasma katana, chrome face mask, side view facing right"
      },
      "b2": {
        "status": "pass",
        "status_label": "PASS",
        "scene": "assets/bench/qwen/b2_scene.png",
        "colors": 14,
        "lint_note": "Script exited 0. Backdrop PASS, bust PASS, composite 14/16 colors in `pc98_16` — 0 lint errors.",
        "verdict": "Fresh character concept (station attendant with glowing headset mic), atmospheric silhouette on the rainy platform, and clean BMFont kerning inside the PC-98 dialog box.",
        "backdrop_prompt": "rainy midnight neon train platform, wet asphalt mirroring glowing signs, a lone arriving commuter train in the mist, empty suburban station, 1990s anime PC-98 noir cutscene",
        "bust_prompt": "visual novel character bust, young station attendant in a dark uniform with a glowing earpiece, short dark hair, melancholy eyes reflecting neon rain",
        "dialogue": ["The last train dissolved into rain.", "Neon hums. Nobody gets off."]
      },
      "b3": {
        "status": "pass",
        "status_label": "PASS",
        "tactics": "assets/bench/qwen/b3_tactics.png",
        "colors": 21,
        "lint_note": "PASS on both palette lint and strict `--art-type scene` (21/24 colors).",
        "verdict": "Flat diamond battlefield with stone tower, animated knight pair vs red-recolored slimes, and a clean top HUD. Less elevation drama than Opus/Neon, but rock-solid execution."
      }
    },
    {
      "id": "deepseek",
      "name": "DeepSeek V4.1 Flash",
      "tier": "Open-Weight · Local",
      "harness": "Claude Code (batch script)",
      "summary": "Punchy visual personality: nailed the fedora noir detective cutscene and trench-coat ronin; minor polish slips on Brief 3 elevation and team recoloring.",
      "b1": {
        "status": "gen-pass",
        "status_label": "Gen PASS · Lint WARN",
        "sprite": "assets/bench/deepseek/b1_sprite.png",
        "gif": "assets/bench/deepseek/b1_anim.gif",
        "archetype": "adventurer_right",
        "colors": 10,
        "quality_score": 7.51,
        "lint_note": "Script exited 0 (10 colors, 7.51 quality, all 6 GIFs exported). Standalone `mode8 lint` flagged `value_structure` and `subject_fill`.",
        "verdict": "Unhooded trench-coat drifter with magenta hair/rim light and low cyan blade — strong contrast against the hooded `humanoid_right` models.",
        "prompt": "cyberpunk ronin, neon-lit trench coat over chrome arm augments, glowing katana, side view"
      },
      "b2": {
        "status": "pass",
        "status_label": "PASS (1 minor lint)",
        "scene": "assets/bench/deepseek/b2_scene.png",
        "colors": 12,
        "lint_note": "Script exited 0. Backdrop PASS, bust PASS. Composite has 12/16 colors (`color_budget` flagged 1 rare color < 4px from coat hem).",
        "verdict": "Great noir vibe: magenta-rim-lit fedora detective under vertical rain streaks. ALL-CAPS 42-char line nearly filled the 244px box but stayed cleanly inside the border.",
        "backdrop_prompt": "rainy midnight neon train platform, wet asphalt reflections, sodium lamps in heavy rain, empty tracks, 1990s anime noir cutscene",
        "bust_prompt": "noir detective in a soaked trench coat and hat, magenta neon rim light from the platform signs, visual novel character bust",
        "dialogue": ["RAIN AGAIN, AND THE 6:40 WILL NEVER COME.", "NOT TONIGHT. NEVER TONIGHT."]
      },
      "b3": {
        "status": "pass",
        "status_label": "PASS",
        "tactics": "assets/bench/deepseek/b3_tactics.png",
        "colors": 24,
        "lint_note": "PASS on both palette lint and strict `--art-type scene` (24/24 colors).",
        "verdict": "Clean 7x5 plateau with `iso_house`, trees, quantized checker shadows, and crisp `ASHEN WARD - TURN 3` HUD. Left the slime green on green grass (skipped faction recolor)."
      }
    },
    {
      "id": "inkling",
      "name": "Inkling 2 Mini",
      "tier": "Open-Weight · Local",
      "harness": "Pi harness (batch script)",
      "summary": "Needed the lean Pi harness (Claude Code stalled on context compaction). Crushed Brief 2's PC-98 scene; tripped on Brief 1 `set -e` and Brief 3 iso tile staggering.",
      "b1": {
        "status": "partial",
        "status_label": "Halted rc=1 (no GIF)",
        "sprite": "assets/bench/inkling/b1_sprite.png",
        "gif": null,
        "archetype": "humanoid_right",
        "colors": 12,
        "quality_score": 7.60,
        "lint_note": "Generated a crisp 12-color sprite (7.60 quality), but `gen` exited 1 (`value_structure`) and `set -e` aborted before `anim` and `export` ran.",
        "verdict": "Strong sprite art (masked hooded ronin with tall cyan plasma blade), but missing `|| true` or retry logic on `mode8 gen` exit code 1 stopped the pipeline before animation.",
        "prompt": "a cyberpunk ronin samurai in a long dark coat with glowing neon cyan katana and neon pink underlight, side view, right facing"
      },
      "b2": {
        "status": "pass",
        "status_label": "PASS",
        "scene": "assets/bench/inkling/b2_scene.png",
        "colors": 13,
        "lint_note": "Script exited 0. Backdrop PASS, bust PASS, composite 13/16 colors in `pc98_16` — 0 lint errors.",
        "verdict": "Surprisingly great! Emerald-haired protagonist in a rain-streaked teal jacket on a dramatic perspective platform. Caught `--kinds dialog_box` cleanly.",
        "backdrop_prompt": "rainy midnight neon-lit train platform at night, 1990s anime PC-98 noir cutscene, wet asphalt reflections, glowing signs and trains in the distance",
        "bust_prompt": "young anime visual novel protagonist, melancholic expression, rain-streaked jacket, dark hair, night lit from neon signs, PC-98 style bust",
        "dialogue": ["rain on the night train...", "do you feel that, too?"]
      },
      "b3": {
        "status": "pass",
        "status_label": "PASS (layout bug)",
        "tactics": "assets/bench/inkling/b3_tactics.png",
        "colors": 24,
        "lint_note": "Palette lint PASS (24/24 colors, 0 errors). Scene lint flagged 1 rare color.",
        "verdict": "Honest geometry bug: tiled 32x16 iso diamonds in a rectangular grid without half-row staggering, leaving dark gaps between tiles, and the HP bar pokes past the HUD box."
      }
    },
    {
      "id": "qwen9b",
      "name": "Qwen3.5-9B (Q4_K_M)",
      "tier": "Everyman 8–12 GB GPU · 6.6 GB",
      "harness": "Pi harness (batch script)",
      "summary": "What a normal single-GPU 9B quant actually does: runs fast (~3.5 min) and produces great individual assets when prompted right, but trips on strict CLI flags and multi-step compositing.",
      "b1": {
        "status": "fail",
        "status_label": "FAIL rc=1 (bg leaked)",
        "sprite": "assets/bench/qwen9b/b1_sprite.png",
        "gif": null,
        "archetype": "knight_right",
        "colors": 14,
        "quality_score": 7.00,
        "lint_note": "Exited 1 (`frame_border`) and aborted before `anim`/`export`. Mode 8's linter caught the ruined transparent background immediately.",
        "verdict": "Textbook prompting mistake: described a \"dramatic cyberpunk city background with skyscrapers\" inside a transparent sprite prompt, so Klein painted a full city behind the knight!",
        "prompt": "cyberpunk ronin warrior in full plate armor with glowing neon blue and magenta energy circuitry running across the armor plates, holding a katana with a blade that emits cyan light, side profile facing right, dramatic cyberpunk city background with rain-slicked streets and towering skyscrapers, neon signs reflecting on wet pavement, high contrast, sharp details, 16-bit pixel art style"
      },
      "b2": {
        "status": "partial",
        "status_label": "Halted rc=2 (CLI flag)",
        "scene": null,
        "backdrop": "assets/bench/qwen9b/b2_backdrop.png",
        "bust": "assets/bench/qwen9b/b2_bust.png",
        "colors": 11,
        "lint_note": "Both `backdrop.png` (8 colors, PASS) and `bust.png` (11 colors, PASS) succeeded cleanly, then step 3 exited 2 (`error: unexpected dialog_box`).",
        "verdict": "Both generated images actually look great (crisp midnight platform + clean transparent schoolgirl bust), but the script didn't check `mode8 ui --help` and omitted the Python composite.",
        "backdrop_prompt": "1990s Japanese PC-98 anime aesthetic, rainy midnight scene at a neon-lit train platform, dark moody atmosphere with purple and cyan neon signs reflecting on wet concrete, steam rising from tracks, vintage Japanese kanji signs glowing in the rain, cinematic composition, 16-bit pixel art style, dramatic lighting",
        "bust_prompt": "PC-98 style visual novel character bust, young woman with short dark hair, wearing a school uniform with a red ribbon, melancholic expression looking out at the rain, soft purple and blue lighting, 1990s anime aesthetic, detailed facial features, 16-bit pixel art style, transparent background",
        "dialogue": ["雨は止まない...", "明日は来るのか？"]
      },
      "b3": {
        "status": "partial",
        "status_label": "Incomplete (no composite)",
        "tactics": "assets/bench/qwen9b/b3_pieces.png",
        "is_pieces_sheet": true,
        "colors": 24,
        "lint_note": "All 7 individual CPU pieces passed `mode8 lint` (0 errors), but no final `tactics.png` diorama was assembled.",
        "verdict": "Clean Mode 8 CLI calls for every tile, unit, and UI piece — then stopped before writing the Pillow compositor (shown here as a raw contact sheet of its 7 outputs)."
      }
    }
  ]
};
