"""mode8.godot_project: a pixel-correct Godot 4 project for Mode 8 exports, and a headless capture harness.

* :func:`write_project` writes ``project.godot`` set up the way pixel art needs it (nearest texture
  filter, a 320x180 viewport shown at an integer scale, 2D transform and vertex snapping, the
  Compatibility renderer).
* :func:`load_check` imports a project and loads every resource in it (zero ``ERROR`` lines expected).
* :func:`import_project` runs ``godot --headless --import`` and returns every ``ERROR`` line.
* :func:`capture` renders a scene of any project for real and saves frames as PNG (a temporary
  ``mode8_capture_runner.gd`` main-loop script does it; the project is not otherwise changed). ``godot --headless`` cannot draw
  (it uses a dummy renderer), so the capture runs the OpenGL 3 renderer under ``xvfb-run`` with Mesa's
  software rasterizer (``LIBGL_ALWAYS_SOFTWARE=1``): no GPU, no display, byte-identical frames across
  runs. With ``--fixed-fps 60`` frame N is always t = N/60 s.

Every run uses a private, throwaway ``HOME`` / XDG folder unless ``home`` is given, so nothing is
written to the user's Godot settings.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import struct
import subprocess
import tempfile

from .errors import InputError
from . import _fsio

__all__ = [
    "CAPTURE_RUNNER",
    "PROJECT_DEFAULTS",
    "build_project_godot",
    "build_tileset",
    "capture",
    "find_godot",
    "import_project",
    "load_check",
    "LOAD_CHECK_SCRIPT",
    "render_support",
    "run_script",
    "tile_map_data",
    "write_project",
]

PROJECT_DEFAULTS = {
    "viewport": (320, 180),
    "window_scale": 4,
    "clear_color": (0.07, 0.07, 0.11),
    "min_version": "4.3",
}

#: SceneTree main-loop script that :func:`capture` copies into the project for one run (so the
#: project needs no changes): it instances ``--mode8-scene`` under the root, saves the root viewport
#: at the process frames of ``--mode8-shots=<name>:<frame>[,...]`` into ``--mode8-out`` (an absolute
#: folder) scaled by ``--mode8-scale``, prints one ``MODE8_CAPTURED`` line per file, then
#: ``MODE8_REPORT <json>`` when the scene defines ``mode8_report()``, and quits.
CAPTURE_RUNNER = """extends SceneTree
## Mode 8 capture runner (written by mode8.godot_project.capture for one run, then removed).
var shots := {}
var last := 0
var frame := 0
var out_dir := ""
var scale := 1

func _initialize() -> void:
	var scene_path := ""
	for a in OS.get_cmdline_user_args():
		if a.begins_with("--mode8-scene="):
			scene_path = a.substr(14)
		elif a.begins_with("--mode8-out="):
			out_dir = a.substr(12)
		elif a.begins_with("--mode8-scale="):
			scale = max(1, int(a.substr(14)))
		elif a.begins_with("--mode8-shots="):
			for s in a.substr(14).split(","):
				var kv := s.split(":")
				if kv.size() == 2:
					shots[int(kv[1])] = kv[0]
					last = max(last, int(kv[1]))
	DirAccess.make_dir_recursive_absolute(out_dir)
	print("MODE8_CAPTURE driver=%s method=%s adapter=%s" % [RenderingServer.get_current_rendering_driver_name(),
		RenderingServer.get_current_rendering_method(), RenderingServer.get_video_adapter_name()])
	var packed = load(scene_path)
	if not (packed is PackedScene):
		printerr("ERROR: mode8 capture cannot load scene %s" % scene_path)
		quit(1)
		return
	var inst: Node = packed.instantiate()
	root.add_child(inst)
	current_scene = inst
	RenderingServer.frame_post_draw.connect(_post_draw)

func _process(_delta: float) -> bool:
	frame += 1
	return false

func _post_draw() -> void:
	if not shots.has(frame):
		return
	var f := frame
	var img := root.get_texture().get_image()
	if scale > 1:
		img.resize(img.get_width() * scale, img.get_height() * scale, Image.INTERPOLATE_NEAREST)
	var path := out_dir.path_join(String(shots[f]) + ".png")
	var err := img.save_png(path)
	print("MODE8_CAPTURED %s frame=%d size=%dx%d err=%d" % [path, f, img.get_width(), img.get_height(), err])
	if f >= last:
		if current_scene != null and current_scene.has_method("mode8_report"):
			print("MODE8_REPORT " + JSON.stringify(current_scene.call("mode8_report")))
		quit()
"""

#: SceneTree script run by :func:`load_check`: loads every Godot resource under the given folders
#: (user args, default ``res://``), instantiates every scene, prints ``MODE8_LOAD ok|fail <path> <class>``
#: per file and ``MODE8_LOAD_DONE <ok> <fail>``, and exits 1 when anything failed.
LOAD_CHECK_SCRIPT = """extends SceneTree
const EXTS := ["tres", "tscn", "res", "fnt", "gdshader", "png", "gd"]
var ok := 0
var fail := 0

func _walk(dir: String) -> void:
	var d := DirAccess.open(dir)
	if d == null:
		print("MODE8_LOAD fail %s no_such_folder" % dir)
		fail += 1
		return
	for sub in d.get_directories():
		if sub.begins_with("."):
			continue
		_walk(dir.path_join(sub))
	for f in d.get_files():
		if f.get_extension() in EXTS and f != "mode8_load_check.gd":
			_check(dir.path_join(f))

func _check(path: String) -> void:
	var r = load(path)
	var good: bool = r != null
	if good and r is PackedScene:
		var inst = r.instantiate()
		good = inst != null
		if inst:
			inst.free()
	if good and r is SpriteFrames:
		for a in r.get_animation_names():
			for i in r.get_frame_count(a):
				if r.get_frame_texture(a, i) == null:
					good = false
	if good:
		ok += 1
	else:
		fail += 1
	print("MODE8_LOAD %s %s %s" % ["ok" if good else "fail", path, r.get_class() if r != null else "null"])

func _init() -> void:
	var roots := OS.get_cmdline_user_args()
	if roots.is_empty():
		roots = PackedStringArray(["res://"])
	for root in roots:
		_walk(root)
	print("MODE8_LOAD_DONE %d %d" % [ok, fail])
	quit(0 if fail == 0 else 1)
"""

# Lines Xvfb / the X11 display server print on every run that are not problems.
_NOISE = re.compile(r"wd\.xic|_create_xic|V-Sync|set_use_vsync|XInput|xkbcomp|Could not resolve keysym")
_ERROR_RE = re.compile(r"^\s*(ERROR|SCRIPT ERROR|USER ERROR|Parse Error|Failed loading resource)\b")
_CAPTURED_RE = re.compile(r"MODE8_CAPTURED (\S+) frame=(\d+) size=(\d+)x(\d+) err=(-?\d+)")
_REPORT_RE = re.compile(r"MODE8_REPORT (.*)$", re.M)


def _gd_str(text: str) -> str:
    return str(text).replace("\\", "\\\\").replace('"', '\\"')


def _color(rgb) -> str:
    r, g, b = (round(float(v), 4) for v in rgb)
    return f"Color({r}, {g}, {b}, 1)"


def build_project_godot(
    name: str = "mode8_game",
    *,
    main_scene: str | None = None,
    viewport: tuple[int, int] = PROJECT_DEFAULTS["viewport"],
    window_scale: int = PROJECT_DEFAULTS["window_scale"],
    clear_color=PROJECT_DEFAULTS["clear_color"],
    autoloads: dict[str, str] | None = None,
    extra: dict[str, dict[str, str]] | None = None,
) -> str:
    """Text of a pixel-correct Godot 4 ``project.godot`` (see the module docstring).

    `main_scene` is a ``res://`` path; `autoloads` maps singleton names to ``res://`` script or scene
    paths; `extra` adds raw ``{section: {key: godot_value_text}}`` settings (values are written as given).
    """
    if not isinstance(name, str) or not name.strip() or any(ord(c) < 32 for c in name):
        raise InputError(f"project name must be a non-empty single-line string, got {name!r}", param="name")
    try:
        vw, vh = (int(v) for v in viewport)
    except (TypeError, ValueError) as exc:
        raise InputError(f"viewport must be (width, height), got {viewport!r}", param="viewport") from exc
    if not (16 <= vw <= 3840 and 16 <= vh <= 2160):
        raise InputError(f"viewport {vw}x{vh} is outside 16x16..3840x2160", param="viewport")
    scale = int(window_scale)
    if not 1 <= scale <= 16:
        raise InputError(f"window_scale must be 1..16, got {window_scale!r}", param="window_scale")
    if main_scene is not None and not str(main_scene).startswith("res://"):
        raise InputError(f"main_scene must be a res:// path, got {main_scene!r}", param="main_scene")
    sections: dict[str, dict[str, str]] = {
        "application": {"config/name": f'"{_gd_str(name)}"'},
        "autoload": {},
        "display": {
            "window/size/viewport_width": str(vw),
            "window/size/viewport_height": str(vh),
            "window/size/window_width_override": str(vw * scale),
            "window/size/window_height_override": str(vh * scale),
            "window/stretch/mode": '"viewport"',
            "window/stretch/scale_mode": '"integer"',
        },
        "rendering": {
            "textures/canvas_textures/default_texture_filter": "0",
            "2d/snap/snap_2d_transforms_to_pixel": "true",
            "2d/snap/snap_2d_vertices_to_pixel": "true",
            "renderer/rendering_method": '"gl_compatibility"',
            "renderer/rendering_method.mobile": '"gl_compatibility"',
            "environment/defaults/default_clear_color": _color(clear_color),
        },
    }
    if main_scene is not None:
        sections["application"]["run/main_scene"] = f'"{_gd_str(main_scene)}"'
    sections["application"]["config/features"] = (
        f'PackedStringArray("{PROJECT_DEFAULTS["min_version"]}", "GL Compatibility")')
    for key, path in (autoloads or {}).items():
        sections["autoload"][str(key)] = f'"*{_gd_str(path)}"'
    for sec, kv in (extra or {}).items():
        sections.setdefault(sec, {}).update({str(k): str(v) for k, v in kv.items()})
    lines = [
        "; Godot 4 project written by Mode 8 (mode8.godot_project): nearest filtering, a "
        f"{vw}x{vh} viewport at an integer scale, pixel snapping.",
        "config_version=5",
        "",
    ]
    for sec, kv in sections.items():
        if not kv:
            continue
        lines.append(f"[{sec}]")
        lines.append("")
        lines += [f"{k}={v}" for k, v in kv.items()]
        lines.append("")
    return "\n".join(lines)


def write_project(
    project_dir: str | os.PathLike,
    name: str = "mode8_game",
    *,
    main_scene: str | None = None,
    viewport: tuple[int, int] = PROJECT_DEFAULTS["viewport"],
    window_scale: int = PROJECT_DEFAULTS["window_scale"],
    clear_color=PROJECT_DEFAULTS["clear_color"],
    autoloads: dict[str, str] | None = None,
    extra: dict[str, dict[str, str]] | None = None,
    overwrite: bool = False,
) -> dict:
    """Write a pixel-correct ``project.godot`` (:func:`build_project_godot`) into `project_dir`.

    An existing ``project.godot`` is kept unless `overwrite` (listed under ``"kept"``). Returns
    ``{"project_dir", "project_godot", "files", "kept"}``.
    """
    project_dir = os.fspath(project_dir)
    text = build_project_godot(name, main_scene=main_scene, viewport=viewport, window_scale=window_scale,
                               clear_color=clear_color, autoloads=autoloads, extra=extra)
    os.makedirs(project_dir, exist_ok=True)
    path = os.path.join(project_dir, "project.godot")
    files, kept = [], []
    if os.path.exists(path) and not overwrite:
        kept.append(path)
    else:
        _fsio.write_text(path, text)
        files.append(path)
    return {"project_dir": project_dir, "project_godot": path, "files": files, "kept": kept}


# ---------------------------------------------------------------------------
# Scene text helpers (TileMapLayer data, multi-source TileSet)
# ---------------------------------------------------------------------------

def tile_map_data(cells) -> str:
    """``PackedByteArray(...)`` text for a ``TileMapLayer.tile_map_data`` property (Godot 4.3+).

    `cells` maps ``(x, y)`` to ``(source_id, (atlas_x, atlas_y), alternative)`` (or an iterable of
    ``((x, y), (source_id, (ax, ay), alt))`` pairs). The format is the one Godot itself saves: a
    uint16 format version (0), then 12 bytes per cell: int16 x, int16 y, uint16 source, uint16 atlas
    x, uint16 atlas y, uint16 alternative, little endian. Cells are written in (y, x) order so the
    text is stable.
    """
    items = sorted((cells.items() if isinstance(cells, dict) else cells), key=lambda kv: (kv[0][1], kv[0][0]))
    data = bytearray(struct.pack("<H", 0))
    for (x, y), (src, (ax, ay), alt) in items:
        if not (-32768 <= int(x) <= 32767 and -32768 <= int(y) <= 32767):
            raise InputError(f"tile cell {(x, y)} is outside the int16 range", param="cells")
        data += struct.pack("<hhHHHH", int(x), int(y), int(src), int(ax), int(ay), int(alt))
    return "PackedByteArray(" + ", ".join(str(b) for b in data) + ")"


def _pts(points, origin) -> str:
    ox, oy = origin
    return ", ".join(f"{_n(x - ox)}, {_n(y - oy)}" for x, y in points)


def _n(v) -> str:
    v = round(float(v), 4)
    return str(int(v)) if v == int(v) else repr(v)


def build_tileset(
    tile_size: tuple[int, int],
    sources: list[dict],
    *,
    physics: bool = True,
    terrains: list[str] | None = None,
    terrain_mode: int = 0,
    crisp: bool = True,
) -> str:
    """Text of a Godot 4 ``TileSet`` ``.tres`` with several atlas sources.

    Each source is ``{"id": int, "path": "<texture path as written>", "tiles": [tile, ...]}`` and each
    tile ``{"atlas": (col, row), "collision": [[x, y], ...] | None, "one_way": bool,
    "terrain": int | None, "peering": [bit names], "probability": float, "alternatives": [{"id": 1,
    "flip_h": bool, "flip_v": bool, "collision": ...}]}``. Collision points are in tile pixels
    (0,0 = the tile's top-left corner); they are written centred as Godot expects. `terrains` names
    the terrains of terrain set 0 (mode `terrain_mode`: 0 corners and sides, 1 corners, 2 sides).
    `crisp` wraps every texture in a nearest-filtered ``CanvasTexture`` (sharp in any project).
    """
    tw, th = (int(v) for v in tile_size)
    origin = (tw / 2.0, th / 2.0)
    ext, subs, body = [], [], []
    for i, src in enumerate(sources):
        rid = f"{i + 1}_tex"
        ext.append(f'[ext_resource type="Texture2D" path="{_gd_str(src["path"])}" id="{rid}"]')
        tex = f'ExtResource("{rid}")'
        if crisp:
            subs += [f'[sub_resource type="CanvasTexture" id="CanvasTexture_{i}"]',
                     f"diffuse_texture = {tex}", "texture_filter = 1", ""]
            tex = f'SubResource("CanvasTexture_{i}")'
        lines = [f'[sub_resource type="TileSetAtlasSource" id="TileSetAtlasSource_{i}"]', f"texture = {tex}",
                 f"texture_region_size = Vector2i({tw}, {th})"]
        for t in src["tiles"]:
            c, r = (int(v) for v in t["atlas"])
            variants = [dict(t, id=0)] + [dict(alt, terrain=t.get("terrain"), peering=t.get("peering", ()))
                                          for alt in t.get("alternatives", ())]
            for v in variants:
                key = f"{c}:{r}/{int(v['id'])}"
                lines.append(f"{key} = {int(v['id'])}")
                if v.get("flip_h"):
                    lines.append(f"{key}/flip_h = true")
                if v.get("flip_v"):
                    lines.append(f"{key}/flip_v = true")
                if "probability" in v:
                    lines.append(f"{key}/probability = {_n(v['probability'])}")
                if terrains and v.get("terrain") is not None:
                    lines.append(f"{key}/terrain_set = 0")
                    lines.append(f"{key}/terrain = {int(v['terrain'])}")
                    for bit in v.get("peering", ()):
                        lines.append(f"{key}/terrains_peering_bit/{bit} = {int(v['terrain'])}")
                if physics and v.get("collision"):
                    lines.append(f"{key}/physics_layer_0/polygon_0/points = PackedVector2Array("
                                 f"{_pts(v['collision'], origin)})")
                    if v.get("one_way"):
                        lines.append(f"{key}/physics_layer_0/polygon_0/one_way = true")
        body += lines + [""]
    head = [f'[gd_resource type="TileSet" load_steps={1 + len(ext) + len(subs) // 4 + len(sources)} format=3]', ""]
    res = ["[resource]", f"tile_size = Vector2i({tw}, {th})"]
    if physics:
        res.append("physics_layer_0/collision_layer = 1")
    if terrains:
        res.append(f"terrain_set_0/mode = {int(terrain_mode)}")
        for i, name in enumerate(terrains):
            res.append(f'terrain_set_0/terrain_{i}/name = "{_gd_str(name)}"')
            hue = (0.25 + 0.3 * i) % 1.0
            res.append(f"terrain_set_0/terrain_{i}/color = Color({_n(hue)}, 0.5, 0.8, 1)")
    res += [f'sources/{int(src["id"])} = SubResource("TileSetAtlasSource_{i}")' for i, src in enumerate(sources)]
    return "\n".join(head + ext + [""] + subs + body + res + [""])


# ---------------------------------------------------------------------------
# Running Godot
# ---------------------------------------------------------------------------

def find_godot(godot_bin: str | None = None) -> str | None:
    """Path of the Godot 4 binary: `godot_bin`, ``$GODOT_BIN``, then ``godot`` / ``godot4`` on PATH."""
    for cand in (godot_bin, os.environ.get("GODOT_BIN"), "godot", "godot4"):
        if cand:
            found = shutil.which(cand)
            if found:
                return found
    return None


def render_support(godot_bin: str | None = None) -> tuple[bool, str]:
    """``(True, "")`` when :func:`capture` can run here, else ``(False, reason)``."""
    if find_godot(godot_bin) is None:
        return False, "Godot 4 is not installed (put `godot` on PATH or set GODOT_BIN)"
    if shutil.which("xvfb-run") is None and not os.environ.get("DISPLAY"):
        return False, "rendering needs xvfb-run (package xorg-server-xvfb / xvfb) or a display"
    return True, ""


def _env(home: str) -> dict:
    env = dict(os.environ)
    env.update({
        "HOME": home,
        "XDG_DATA_HOME": os.path.join(home, "data"),
        "XDG_CONFIG_HOME": os.path.join(home, "config"),
        "XDG_CACHE_HOME": os.path.join(home, "cache"),
        "LIBGL_ALWAYS_SOFTWARE": "1",
    })
    return env


def _run(cmd: list[str], home: str | None, timeout: float) -> tuple[int | None, str]:
    tmp = None
    if home is None:
        tmp = tempfile.mkdtemp(prefix="mode8_godot_home_")
        home = tmp
    os.makedirs(home, exist_ok=True)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=_env(home))
        return proc.returncode, (proc.stdout or "") + "\n" + (proc.stderr or "")
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout.decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        return None, out + f"\nMODE8_TIMEOUT after {timeout}s"
    finally:
        if tmp is not None:
            shutil.rmtree(tmp, ignore_errors=True)


def _clean(log: str) -> list[str]:
    return [ln for ln in log.splitlines() if ln.strip() and not _NOISE.search(ln)]


def _errors(lines: list[str]) -> list[str]:
    out = []
    for i, ln in enumerate(lines):
        if _ERROR_RE.match(ln):
            nxt = lines[i + 1].strip() if i + 1 < len(lines) and lines[i + 1].startswith(" ") else ""
            out.append(ln.strip() + (f" | {nxt}" if nxt else ""))
    return out


def import_project(project_dir: str | os.PathLike, *, godot_bin: str | None = None, home: str | None = None,
                   timeout: float = 180) -> dict:
    """Run ``godot --headless --path <dir> --import``; returns ``{"ok", "returncode", "errors", "log"}``.

    ``ok`` is True when Godot exited 0 and printed no ``ERROR`` line.
    """
    godot = find_godot(godot_bin)
    if godot is None:
        return {"ok": False, "returncode": None, "errors": ["Godot 4 is not installed"], "log": []}
    code, log = _run([godot, "--headless", "--audio-driver", "Dummy", "--path", os.fspath(project_dir), "--import"],
                     home, timeout)
    lines = _clean(log)
    errors = _errors(lines)
    return {"ok": code == 0 and not errors, "returncode": code, "errors": errors, "log": lines[-60:]}


def load_check(project_dir: str | os.PathLike, folders: list[str] | tuple[str, ...] = ("res://",), *,
               godot_bin: str | None = None, home: str | None = None, timeout: float = 180,
               do_import: bool = True) -> dict:
    """Import the project, then load every resource under `folders` (``res://`` paths) and instantiate
    every scene, headlessly. Returns ``{"ok", "loaded", "failed", "errors", "log"}``; ``ok`` needs no
    failed file and no ``ERROR`` line (import included)."""
    godot = find_godot(godot_bin)
    if godot is None:
        return {"ok": False, "loaded": [], "failed": [], "errors": ["Godot 4 is not installed"], "log": []}
    project_dir = os.fspath(project_dir)
    for f in folders:
        if not str(f).startswith("res://"):
            raise InputError(f"folders must be res:// paths, got {f!r}", param="folders")
    script = os.path.join(project_dir, "mode8_load_check.gd")
    tmp_home = None
    if home is None:
        tmp_home = tempfile.mkdtemp(prefix="mode8_godot_home_")
        home = tmp_home
    try:
        _fsio.write_text(script, LOAD_CHECK_SCRIPT)
        pre: list[str] = []
        if do_import:
            pre = import_project(project_dir, godot_bin=godot, home=home, timeout=timeout)["errors"]
        code, log = _run([godot, "--headless", "--audio-driver", "Dummy", "--path", project_dir, "-s",
                          "res://mode8_load_check.gd", "--",
                          *folders], home, timeout)
    finally:
        for leftover in (script, script + ".uid"):
            if os.path.exists(leftover):
                os.remove(leftover)
        if tmp_home is not None:
            shutil.rmtree(tmp_home, ignore_errors=True)
    lines = _clean(log)
    loaded, failed = [], []
    for ln in lines:
        m = re.match(r"MODE8_LOAD (ok|fail) (\S+) (\S+)", ln)
        if m:
            (loaded if m.group(1) == "ok" else failed).append(m.group(2))
    errors = pre + _errors(lines)
    return {"ok": code == 0 and not failed and not errors and bool(loaded), "loaded": loaded, "failed": failed,
            "errors": errors, "log": lines[-60:]}


def run_script(
    project_dir: str | os.PathLike,
    script_text: str,
    user_args: list[str] | tuple[str, ...] = (),
    *,
    name: str = "mode8_script.gd",
    godot_bin: str | None = None,
    home: str | None = None,
    timeout: float = 180,
    do_import: bool = True,
) -> dict:
    """Run a ``SceneTree`` script headlessly in a project (physics and scripts run; nothing is drawn).

    The script is copied into the project as `name` for this run only. It may print
    ``MODE8_REPORT <json>``; the last such line is parsed into ``report``. Returns ``{"ok",
    "returncode", "report", "errors", "log"}``; ``ok`` needs exit code 0 and no ``ERROR`` line.
    """
    godot = find_godot(godot_bin)
    if godot is None:
        return {"ok": False, "returncode": None, "report": None, "errors": ["Godot 4 is not installed"], "log": []}
    if not re.fullmatch(r"[A-Za-z0-9_]+\.gd", name):
        raise InputError(f"script name must look like name.gd, got {name!r}", param="name")
    project_dir = os.fspath(project_dir)
    script = os.path.join(project_dir, name)
    tmp_home = None
    if home is None:
        tmp_home = tempfile.mkdtemp(prefix="mode8_godot_home_")
        home = tmp_home
    try:
        _fsio.write_text(script, script_text)
        pre: list[str] = []
        if do_import:
            pre = import_project(project_dir, godot_bin=godot, home=home, timeout=timeout)["errors"]
        code, log = _run([godot, "--headless", "--audio-driver", "Dummy", "--path", project_dir, "-s",
                          f"res://{name}", "--",
                          *[str(a) for a in user_args]], home, timeout)
    finally:
        for leftover in (script, script + ".uid"):
            if os.path.exists(leftover):
                os.remove(leftover)
        if tmp_home is not None:
            shutil.rmtree(tmp_home, ignore_errors=True)
    lines = _clean(log)
    report = None
    for m in _REPORT_RE.finditer(log):
        try:
            report = json.loads(m.group(1))
        except ValueError:
            report = {"raw": m.group(1)}
    errors = pre + _errors(lines)
    return {"ok": code == 0 and not errors, "returncode": code, "report": report, "errors": errors,
            "log": lines[-60:]}


def capture(
    project_dir: str | os.PathLike,
    scene: str,
    shots: dict[str, int] | list[tuple[str, int]] | int,
    out_dir: str | os.PathLike,
    *,
    scale: int = 1,
    fixed_fps: int = 60,
    godot_bin: str | None = None,
    home: str | None = None,
    timeout: float = 180,
    do_import: bool = True,
    screen: str = "1920x1080x24",
    extra_args: list[str] | tuple[str, ...] = (),
) -> dict:
    """Render `scene` (a ``res://`` path) for real and save the root viewport at the given frames.

    `shots` is ``{name: frame}``, a list of ``(name, frame)`` or a single frame number (saved as
    ``frame_<n>.png``); frame N is t = N / `fixed_fps` s. `extra_args` are passed to the scene as user
    args (``OS.get_cmdline_user_args()``). Works on any Godot 4 project: a temporary main-loop script
    (:data:`CAPTURE_RUNNER`) instances the scene and is removed afterwards. Returns ``{"ok", "files":
    {name: png}, "errors", "report", "returncode", "log"}``; ``report`` is the scene's
    ``mode8_report()`` result when it defines one. ``ok`` needs every shot saved and no ``ERROR`` line.
    """
    supported, reason = render_support(godot_bin)
    if not supported:
        return {"ok": False, "files": {}, "errors": [reason], "report": None, "returncode": None, "log": []}
    if isinstance(shots, int):
        shots = {f"frame_{shots}": shots}
    items = list(shots.items()) if isinstance(shots, dict) else [tuple(s) for s in shots]
    if not items:
        raise InputError("capture needs at least one shot", param="shots")
    for nm, fr in items:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", str(nm)) or int(fr) < 1:
            raise InputError(f"bad shot {nm!r}:{fr!r} (name [A-Za-z0-9_.-], frame >= 1)", param="shots")
    if not str(scene).startswith("res://"):
        raise InputError(f"scene must be a res:// path, got {scene!r}", param="scene")
    godot = find_godot(godot_bin)
    project_dir = os.fspath(project_dir)
    out_abs = os.path.abspath(os.fspath(out_dir))
    os.makedirs(out_abs, exist_ok=True)
    runner = os.path.join(project_dir, "mode8_capture_runner.gd")
    tmp_home = None
    if home is None:
        tmp_home = tempfile.mkdtemp(prefix="mode8_godot_home_")
        home = tmp_home
    try:
        _fsio.write_text(runner, CAPTURE_RUNNER)
        pre_errors: list[str] = []
        if do_import:
            pre_errors = import_project(project_dir, godot_bin=godot, home=home, timeout=timeout)["errors"]
        cmd = [godot, "--path", project_dir, "--rendering-driver", "opengl3", "--audio-driver", "Dummy",
               "--fixed-fps", str(int(fixed_fps)),
               "-s", "res://mode8_capture_runner.gd", "--", f"--mode8-scene={scene}",
               "--mode8-shots=" + ",".join(f"{n}:{int(f)}" for n, f in items),
               f"--mode8-scale={int(scale)}", f"--mode8-out={out_abs}", *[str(a) for a in extra_args]]
        if shutil.which("xvfb-run"):
            cmd = ["xvfb-run", "-a", "-s", f"-screen 0 {screen}"] + cmd
        code, log = _run(cmd, home, timeout)
    finally:
        for leftover in (runner, runner + ".uid"):
            if os.path.exists(leftover):
                os.remove(leftover)
        if tmp_home is not None:
            shutil.rmtree(tmp_home, ignore_errors=True)
    lines = _clean(log)
    files: dict[str, str] = {}
    for m in _CAPTURED_RE.finditer(log):
        if int(m.group(5)) == 0:
            path = m.group(1)
            files[os.path.splitext(os.path.basename(path))[0]] = path
    report = None
    for m in _REPORT_RE.finditer(log):
        try:
            report = json.loads(m.group(1))
        except ValueError:
            report = {"raw": m.group(1)}
    errors = pre_errors + _errors(lines)
    ok = code == 0 and len(files) == len(items) and not errors
    return {"ok": ok, "files": files, "errors": errors, "report": report, "returncode": code, "log": lines[-60:]}
