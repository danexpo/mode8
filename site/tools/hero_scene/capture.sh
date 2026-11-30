#!/bin/bash
# Re-render the Mode 8 website hero: check the scene, then capture the still and the 4 s loop.
#
#   ./capture.sh          check, then captures/hero.png (320x180), captures/hero_x6.png (1920x1080)
#                         and captures/movie/f########.png (120 frames at 30 fps)
#   ./capture.sh check    only the coherence check
#   STRICT=1 ./capture.sh the check also fails while any asset is a placeholder or scene.json lists a
#                         failure as `known` (the release setting)
#
# Needs Godot 4.3 or newer, xvfb-run and Mesa's software GL. No GPU and no display are used:
# `godot --headless` has no renderer, so the capture runs the OpenGL compatibility renderer on the
# CPU inside a virtual X server. Same input, same bytes.
# The files under assets/ come from `python site/tools/make_showcase.py --hero`.
set -uo pipefail
PROJ=$(dirname "$(readlink -f "$0")")
GODOT=${GODOT:-godot}
export HOME="$PROJ/.home" XDG_DATA_HOME="$PROJ/.home/data" XDG_CONFIG_HOME="$PROJ/.home/config" \
       XDG_CACHE_HOME="$PROJ/.home/cache" LIBGL_ALWAYS_SOFTWARE=1
mkdir -p "$HOME" "$PROJ/captures"

"$GODOT" --headless --path "$PROJ" --import >/dev/null 2>&1      # (re)build .godot/imported

check() {   # prints the CHECK lines, returns Godot's exit code
  "$GODOT" --headless --path "$PROJ" res://scenes/hero.tscn -- --check "$@" 2>&1 | grep '^CHECK'
  return "${PIPESTATUS[0]}"
}

echo "== scene.json"
check ${STRICT:+--strict} | grep -v '^CHECK_JSON' || true
check ${STRICT:+--strict} >/dev/null || { echo "the hero scene is not coherent: fix scene.json or the assets"; exit 1; }

# The check has to be able to fail. scene_broken.json repeats the mistakes of the old hero image
# (a torch in the open on a bracket bolted to nothing, a hovering slime, stairs to nowhere, a wolf
# inside the wall, sliding feet).
echo "== scene_broken.json (must fail)"
broken=$(check --layout=res://scene_broken.json)
for rule in "S1 support" "S1 fixtures" "S1 brackets" "S2 overlap" "S2 stairs" "A2 stride"; do
  if ! grep -q "^CHECK $rule *FAIL" <<<"$broken"; then
    echo "check.gd did not catch a broken '$rule' in scene_broken.json"; exit 1
  fi
done
echo "caught: S1 support, S1 fixtures, S1 brackets, S2 overlap, S2 stairs, A2 stride"
[ "${1:-}" = check ] && exit 0

run() { xvfb-run -a -s "-screen 0 1280x720x24" "$GODOT" --path "$PROJ" --rendering-driver opengl3 "$@" 2>&1; }
echo "== captures"
run --fixed-fps 60 res://scenes/hero.tscn -- --shots=hero:90 --out=res://captures | grep '^CAPTURED' || { echo "still capture failed"; exit 1; }
run --fixed-fps 60 res://scenes/hero.tscn -- --shots=hero_x6:90 --scale=6 --out=res://captures | grep '^CAPTURED' || { echo "x6 capture failed"; exit 1; }
rm -rf "$PROJ/captures/movie" && mkdir -p "$PROJ/captures/movie"
run --fixed-fps 30 --write-movie "$PROJ/captures/movie/f.png" --quit-after 120 res://scenes/hero.tscn >/dev/null
frames=$(find "$PROJ/captures/movie" -name 'f*.png' | wc -l)
echo "MOVIE captures/movie frames=$frames"
[ "$frames" -ge 120 ] || { echo "movie capture failed"; exit 1; }
