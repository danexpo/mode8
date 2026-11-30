## Mode 8 - Godot 4 Pixel-Art Overlay Starter
## Demonstrates the Mode 8 integration pattern:
##   - Midnight sky backdrop (#080818) so 1px #000000 outer outlines read crisply
##   - Velocity-gated pixel-locked sprite animation using the canonical `mode8 anim --rig humanoid`
##     frame names: idle, walk_0 .. walk_N (as many as exist: 6 for the built-in rigs), jump, windup,
##     attack, recover, hurt (loaded from <asset_dir>/<hero_prefix>_<frame>.png, e.g.
##     res://assets/hero_walk_0.png; set asset_dir to res://assets/hero when frames were written with
##     `--out-dir assets/hero`). The walk frames are discovered, never hard-coded.
##   - F1 / F2 live toggle between greybox hitboxes and Mode 8 pixel art
##   - HUD locked at z_index = 100 above all world geometry
##   - Tip for headless `mode8 verify` under xvfb-run: set `renderer/rendering_method="gl_compatibility"` in project.godot
##
## Alternative: `mode8 export <frames_dir> --formats godot` writes a drop-in SpriteFrames .tres
## (plus its atlas PNG) with the same frames grouped into idle / walk / jump / attack / hurt
## animations - assign it to an AnimatedSprite2D.sprite_frames instead of loading loose PNGs.
class_name Mode8ArtOverlay
extends Node2D

const MIDNIGHT_SKY := Color8(8, 8, 24)
## Canonical humanoid pose names emitted by `mode8 anim --rig humanoid` (walk frames are found at load).
const HERO_FRAMES: Array[String] = [
	"idle", "jump", "windup", "attack", "recover", "hurt",
]
## Upper bound when looking for walk_0, walk_1, ... frames.
const MAX_WALK_FRAMES := 32

@export var enabled: bool = true
@export var asset_dir: String = "res://assets"
@export var hero_prefix: String = "hero"
@export var hero_node_path: NodePath
@export var hud_node_path: NodePath

var _hero_frames: Dictionary = {}
var _hero_sprite: Sprite2D = null
var _prev_hero_x: float = 0.0
var _has_prev: bool = false
var _walk_phase: float = 0.0
var _frame_tick: int = 0
var _walk_frames: Array[Texture2D] = []


func _ready() -> void:
	texture_filter = CanvasItem.TEXTURE_FILTER_NEAREST
	_load_hero_frames()
	_hero_sprite = Sprite2D.new()
	_hero_sprite.texture_filter = CanvasItem.TEXTURE_FILTER_NEAREST
	_hero_sprite.centered = true
	add_child(_hero_sprite)
	var hud := get_node_or_null(hud_node_path)
	if hud != null and hud is CanvasItem:
		hud.z_index = 100
	_apply_mode()


func _unhandled_input(event: InputEvent) -> void:
	if event is InputEventKey and event.pressed and not event.echo:
		if event.keycode == KEY_F1 or event.keycode == KEY_F2:
			enabled = not enabled
			_apply_mode()


func _apply_mode() -> void:
	visible = enabled
	var hud := get_node_or_null(hud_node_path)
	if hud != null and "art_mode" in hud:
		hud.art_mode = enabled


func _load_tex(name: String) -> Texture2D:
	var path := "%s/%s.png" % [asset_dir, name]
	if not ResourceLoader.exists(path):
		return null
	var res = load(path)
	return res if res is Texture2D else null


func _load_hero_frames() -> void:
	# Missing frames fall back to <prefix>_idle.png, then to the bare master <prefix>.png.
	var base := _load_tex("%s_idle" % hero_prefix)
	if base == null:
		base = _load_tex(hero_prefix)
	for k in HERO_FRAMES:
		var t := _load_tex("%s_%s" % [hero_prefix, k])
		_hero_frames[k] = t if t != null else base
	_walk_frames.clear()
	for i in MAX_WALK_FRAMES:
		var w := _load_tex("%s_walk_%d" % [hero_prefix, i])
		if w == null:
			break
		_walk_frames.append(w)


func sync_step(
	is_on_floor: bool = true,
	attacking: bool = false,
	facing_left: bool = false,
	hurt: bool = false,
	winding_up: bool = false,
) -> void:
	_frame_tick += 1
	var hero := get_node_or_null(hero_node_path) as Node2D
	if hero == null or _hero_sprite == null:
		return

	var pos := hero.global_position
	# No previous sample on the first step: treat it as standing still, not a spawn-distance walk
	var dx := absf(pos.x - _prev_hero_x) if _has_prev else 0.0
	_prev_hero_x = pos.x
	_has_prev = true

	var tex: Texture2D = _hero_frames.get("idle", null)
	if hurt:
		tex = _hero_frames.get("hurt", tex)
	elif winding_up:
		tex = _hero_frames.get("windup", tex)
	elif attacking:
		tex = _hero_frames.get("attack", tex)
	elif not is_on_floor:
		tex = _hero_frames.get("jump", tex)
	elif dx > 0.25 and not _walk_frames.is_empty():
		_walk_phase += 0.22
		tex = _walk_frames[int(floorf(_walk_phase)) % _walk_frames.size()]
	else:
		_walk_phase = 0.0
		tex = _hero_frames.get("idle", tex)

	if tex != null:
		_hero_sprite.texture = tex
	_hero_sprite.flip_h = facing_left
	# Anchor feet to hero bottom; adjust y-offset to match your collision box half-height
	_hero_sprite.global_position = pos.round()


func _draw() -> void:
	if not enabled:
		return
	# Midnight sky backdrop guarantees crisp separation for 1px #000000 outer outlines
	draw_rect(Rect2(-2048, -2048, 4096, 4096), MIDNIGHT_SKY)
