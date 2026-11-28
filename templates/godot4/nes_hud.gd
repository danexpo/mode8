## Mode 8 - Portable 8-Bit NES Pixel HUD (Godot 4)
## Drop-in Node2D HUD featuring a crisp 3x5 bitmap font, portrait bezel,
## 16-tick segmented HP bar, 12-tick secondary resource bar, crimson-framed
## sub-weapon box, collectible counter, 6-digit score, area name, checkpoint
## banner, boss plaque, and stage-clear banner.
##
## Usage:
##   1. Attach to a Node2D child of your CanvasLayer (or set z_index = 100).
##   2. Call `hud.update_state({...})` whenever state changes (or set fields directly);
##      banner countdown and HP blink advance on their own in `_process`.
##   3. Generate matching portrait/sub-weapon/pickup icons with `mode8 tile`.
class_name Mode8NesHud
extends Node2D

@export var view_width: int = 320
@export var view_height: int = 180
@export var art_mode: bool = true:
	set(value):
		art_mode = value
		queue_redraw()

# Optional pixel-art icon textures (nearest-neighbor recommended)
@export var portrait_tex: Texture2D = null
@export var subweapon_tex: Texture2D = null
@export var pickup_tex: Texture2D = null
@export var ability_ready_tex: Texture2D = null
@export var ability_empty_tex: Texture2D = null
@export var boss_icon_tex: Texture2D = null

# Live HUD state (update via update_state() or directly)
var hero_name: String = "HERO"
var hp: int = 16
var hp_max: int = 16
var mp: int = 12
var mp_max: int = 12
var mp_label: String = "MP"
var ability_ready: bool = true
var pickup_count: int = 5
var stage_label: String = "STG 01"
var area_label: String = "KEEP"
var score: int = 0
var flash_hp: bool = false

var boss_show: bool = false
var boss_name: String = "BOSS"
var boss_hp: int = 0
var boss_hp_max: int = 1

var banner_text: String = ""
var banner_frames: int = 0
var stage_clear: bool = false
var stage_clear_sub: String = "VICTORY"

var _tick: int = 0

# Complete 3x5 uppercase NES bitmap font (A-Z, 0-9, punctuation)
const GLYPHS := {
	"0": ["111", "101", "101", "101", "111"],
	"1": ["010", "110", "010", "010", "111"],
	"2": ["111", "001", "111", "100", "111"],
	"3": ["111", "001", "111", "001", "111"],
	"4": ["101", "101", "111", "001", "001"],
	"5": ["111", "100", "111", "001", "111"],
	"6": ["111", "100", "111", "101", "111"],
	"7": ["111", "001", "001", "010", "010"],
	"8": ["111", "101", "111", "101", "111"],
	"9": ["111", "101", "111", "001", "111"],
	"A": ["010", "101", "111", "101", "101"],
	"B": ["110", "101", "110", "101", "110"],
	"C": ["111", "100", "100", "100", "111"],
	"D": ["110", "101", "101", "101", "110"],
	"E": ["111", "100", "110", "100", "111"],
	"F": ["111", "100", "110", "100", "100"],
	"G": ["111", "100", "101", "101", "111"],
	"H": ["101", "101", "111", "101", "101"],
	"I": ["111", "010", "010", "010", "111"],
	"J": ["001", "001", "001", "101", "111"],
	"K": ["101", "101", "110", "101", "101"],
	"L": ["100", "100", "100", "100", "111"],
	"M": ["101", "111", "111", "101", "101"],
	"N": ["111", "101", "101", "101", "101"],
	"O": ["111", "101", "101", "101", "111"],
	"P": ["111", "101", "111", "100", "100"],
	"Q": ["111", "101", "101", "111", "001"],
	"R": ["110", "101", "110", "101", "101"],
	"S": ["111", "100", "111", "001", "111"],
	"T": ["111", "010", "010", "010", "010"],
	"U": ["101", "101", "101", "101", "111"],
	"V": ["101", "101", "101", "101", "010"],
	"W": ["101", "101", "111", "111", "101"],
	"X": ["101", "101", "010", "101", "101"],
	"Y": ["101", "101", "010", "010", "010"],
	"Z": ["111", "001", "010", "100", "111"],
	"-": ["000", "000", "111", "000", "000"],
	":": ["000", "010", "000", "010", "000"],
	"!": ["010", "010", "010", "000", "010"],
	"/": ["001", "001", "010", "100", "100"],
	" ": ["000", "000", "000", "000", "000"],
}


func _ready() -> void:
	z_index = 100
	texture_filter = CanvasItem.TEXTURE_FILTER_NEAREST


func _process(_delta: float) -> void:
	# Timers live here (not in update_state) so directly-set fields and show_banner()
	# animate on their own, and update_state() stays idempotent.
	_tick += 1
	var animating := flash_hp or banner_frames > 0
	if banner_frames > 0:
		banner_frames -= 1
	if animating:
		queue_redraw()


func update_state(state: Dictionary) -> void:
	hero_name = str(state.get("hero_name", hero_name))
	hp = int(state.get("hp", hp))
	hp_max = maxi(1, int(state.get("hp_max", hp_max)))
	mp = int(state.get("mp", mp))
	mp_max = maxi(1, int(state.get("mp_max", mp_max)))
	mp_label = str(state.get("mp_label", mp_label))
	ability_ready = bool(state.get("ability_ready", ability_ready))
	pickup_count = int(state.get("pickup_count", pickup_count))
	stage_label = str(state.get("stage_label", stage_label))
	area_label = str(state.get("area_label", area_label))
	score = int(state.get("score", score))
	flash_hp = bool(state.get("flash_hp", flash_hp))
	boss_show = bool(state.get("boss_show", boss_show))
	boss_name = str(state.get("boss_name", boss_name))
	boss_hp = int(state.get("boss_hp", boss_hp))
	boss_hp_max = maxi(1, int(state.get("boss_hp_max", boss_hp_max)))
	stage_clear = bool(state.get("stage_clear", stage_clear))
	stage_clear_sub = str(state.get("stage_clear_sub", stage_clear_sub))
	if state.has("portrait_tex"):
		portrait_tex = state["portrait_tex"]
	if state.has("subweapon_tex"):
		subweapon_tex = state["subweapon_tex"]
	if state.has("pickup_tex"):
		pickup_tex = state["pickup_tex"]
	queue_redraw()


func show_banner(text: String, duration_frames: int = 90) -> void:
	banner_text = text
	banner_frames = duration_frames
	queue_redraw()


func _draw_px_text(text: String, pos: Vector2, col: Color, scale_px: int = 1) -> void:
	var s := text.to_upper()
	var cx := pos.x
	for i in s.length():
		var ch := s.substr(i, 1)
		var rows: Array = GLYPHS.get(ch, GLYPHS[" "])
		for ry in rows.size():
			var row_s: String = rows[ry]
			for rx in row_s.length():
				if row_s.substr(rx, 1) == "1":
					draw_rect(Rect2(
						cx + float(rx * scale_px),
						pos.y + float(ry * scale_px),
						float(scale_px),
						float(scale_px),
					), col)
		cx += float(4 * scale_px)


## Draws `tex` unscaled and centered in `slot`; anything larger is center-cropped to the slot.
func _draw_tex_clipped(tex: Texture2D, slot: Rect2) -> void:
	var ts := Vector2(tex.get_width(), tex.get_height())
	var sz := Vector2(minf(ts.x, slot.size.x), minf(ts.y, slot.size.y))
	var src := Rect2(((ts - sz) * 0.5).floor(), sz)
	var dst := Rect2(slot.position + ((slot.size - sz) * 0.5).floor(), sz)
	draw_texture_rect_region(tex, dst, src)


func _draw_frame(rect: Rect2, fill_c: Color, outer_c: Color, inner_c: Color, rivet_c: Color) -> void:
	draw_rect(rect, outer_c)
	draw_rect(rect.grow(-1.0), inner_c)
	draw_rect(rect.grow(-2.0), fill_c)
	# Crisp 1px corner rivets
	draw_rect(Rect2(rect.position.x, rect.position.y, 1, 1), rivet_c)
	draw_rect(Rect2(rect.end.x - 1, rect.position.y, 1, 1), rivet_c)
	draw_rect(Rect2(rect.position.x, rect.end.y - 1, 1, 1), rivet_c)
	draw_rect(Rect2(rect.end.x - 1, rect.end.y - 1, 1, 1), rivet_c)


func _draw() -> void:
	if not art_mode:
		_paint_greybox()
		return
	_paint_nes()


func _paint_nes() -> void:
	var c_bg := Color8(8, 8, 20)
	var c_black := Color8(0, 0, 0)
	var c_steel := Color8(56, 88, 176)
	var c_silver := Color8(156, 184, 232)
	var c_crimson := Color8(216, 40, 0)
	var c_crimson_dk := Color8(88, 18, 24)
	var c_gold := Color8(248, 184, 32)
	var c_ivory := Color8(252, 244, 184)
	var c_white := Color8(252, 252, 252)
	var c_cyan := Color8(60, 188, 252)
	var c_cyan_dk := Color8(24, 48, 92)
	var c_empty := Color8(44, 28, 44)

	# 1. Top 22px NES black header bar + cobalt trim line
	draw_rect(Rect2(0, 0, view_width, 20), c_black)
	draw_rect(Rect2(0, 20, view_width, 1), c_steel)
	draw_rect(Rect2(0, 21, view_width, 1), c_black)

	# 2. Mini portrait bezel (18x18)
	_draw_frame(Rect2(3, 1, 18, 18), c_bg, c_crimson, c_black, c_gold)
	if portrait_tex != null:
		draw_texture_rect(portrait_tex, Rect2(5, 3, 14, 14), false)

	# 3. Row 1: Hero label (up to 6 chars) + 16 segmented HP ticks
	_draw_px_text(hero_name.left(6), Vector2(23, 3), c_ivory)
	var hp_ticks := 16
	var hp_fill: int = 0 if hp <= 0 else int(ceil(clampf(float(hp) / float(hp_max), 0.0, 1.0) * float(hp_ticks)))
	var hp_x0 := 50.0
	draw_rect(Rect2(hp_x0 - 2, 2, float(hp_ticks * 4) + 3.0, 8), c_crimson_dk)
	draw_rect(Rect2(hp_x0 - 1, 3, float(hp_ticks * 4) + 1.0, 6), c_black)
	var blink: bool = flash_hp and ((_tick / 4) % 2) == 0
	for i in hp_ticks:
		var tx := hp_x0 + float(i * 4)
		if i < hp_fill:
			draw_rect(Rect2(tx, 3, 3, 6), c_gold if blink else c_crimson)
			draw_rect(Rect2(tx, 3, 3, 1), c_white if blink else c_ivory)
		else:
			draw_rect(Rect2(tx, 3, 3, 6), c_empty)
			draw_rect(Rect2(tx + 1, 4, 1, 4), c_black)

	# 4. Row 2: Secondary resource label + 12 cyan ticks + optional ready badge
	_draw_px_text(mp_label.left(5), Vector2(23, 12), c_silver)
	var mp_ticks := 12
	var mp_fill: int = int(floor(clampf(float(mp) / float(mp_max), 0.0, 1.0) * float(mp_ticks)))
	draw_rect(Rect2(hp_x0 - 2, 11, float(mp_ticks * 4) + 3.0, 7), c_cyan_dk)
	draw_rect(Rect2(hp_x0 - 1, 12, float(mp_ticks * 4) + 1.0, 5), c_black)
	for i in mp_ticks:
		var lx := hp_x0 + float(i * 4)
		if i < mp_fill:
			draw_rect(Rect2(lx, 12, 3, 5), c_cyan)
			draw_rect(Rect2(lx, 12, 3, 1), c_white)
		else:
			draw_rect(Rect2(lx, 12, 3, 5), Color8(18, 28, 52))
	var ab_tex: Texture2D = ability_ready_tex if ability_ready else ability_empty_tex
	if ab_tex != null:
		draw_texture(ab_tex, Vector2(101, 10))

	# 5. Center crimson-framed sub-weapon box
	_draw_frame(Rect2(120, 1, 24, 18), c_bg, c_crimson, c_black, c_gold)
	if subweapon_tex != null:
		# 20x14 inner area of the 24x18 frame; long swords/whips are center-cropped
		_draw_tex_clipped(subweapon_tex, Rect2(122, 3, 20, 14))

	# 6. Collectible counter + Stage indicator
	if pickup_tex != null:
		_draw_tex_clipped(pickup_tex, Rect2(148, 2, 9, 10))
	_draw_px_text("-%02d" % maxi(0, pickup_count), Vector2(159, 4), c_gold)
	_draw_px_text(stage_label.left(8), Vector2(149, 13), c_silver)

	# 7. Right column: 6-digit score + area name
	var rx := float(view_width) - 106.0
	_draw_px_text("SCORE", Vector2(rx, 3), c_gold)
	_draw_px_text("%06d" % maxi(0, score), Vector2(rx + 24.0, 3), c_white)
	_draw_px_text(area_label.left(12), Vector2(rx, 12), c_silver)

	# 8. Temporary milestone / checkpoint banner
	if banner_frames > 0 and (banner_frames % 20) < 14 and not banner_text.is_empty():
		var tw := float(banner_text.length() * 4)
		var bw := maxf(96.0, tw + 24.0)
		var bx := (float(view_width) - bw) * 0.5
		_draw_frame(Rect2(bx, 28, bw, 15), c_bg, c_gold, c_crimson, c_white)
		_draw_px_text(banner_text, Vector2(bx + (bw - tw) * 0.5, 33), c_ivory)

	# 9. Bottom Boss HP plaque (36 golden-ivory ticks + optional skull/crest icon)
	if boss_show:
		# Centered 236px plaque; on views narrower than 244px it shrinks and drops ticks to fit
		var pw := clampf(float(view_width) - 8.0, 48.0, 236.0)
		var px0 := floorf((float(view_width) - pw) * 0.5)
		var py0 := float(view_height) - 19.0
		_draw_frame(Rect2(px0, py0, pw, 16.0), c_bg, c_crimson, c_black, c_gold)
		if boss_icon_tex != null:
			draw_texture(boss_icon_tex, Vector2(px0 + 4.0, py0 + 3.0))
		_draw_px_text(boss_name.left(4), Vector2(px0 + 18.0, py0 + 6.0), c_ivory)
		var b_ticks := clampi(int((pw - 56.0) / 5.0), 1, 36)
		var b_fill: int = 0 if boss_hp <= 0 else int(ceil(clampf(float(boss_hp) / float(boss_hp_max), 0.0, 1.0) * float(b_ticks)))
		var bx0 := px0 + 38.0
		draw_rect(Rect2(bx0 - 1, py0 + 3.0, float(b_ticks * 5) + 1.0, 10.0), c_black)
		for i in b_ticks:
			var tx := bx0 + float(i * 5)
			if i < b_fill:
				draw_rect(Rect2(tx, py0 + 4.0, 4.0, 8.0), c_gold)
				draw_rect(Rect2(tx, py0 + 4.0, 4.0, 2.0), c_ivory)
				draw_rect(Rect2(tx, py0 + 10.0, 4.0, 2.0), Color8(188, 84, 16))
			else:
				draw_rect(Rect2(tx, py0 + 4.0, 4.0, 8.0), c_empty)
				draw_rect(Rect2(tx + 1, py0 + 5.0, 2.0, 6.0), c_black)

	# 10. Stage Clear banner
	if stage_clear:
		var cw := 184.0
		var cx0 := (float(view_width) - cw) * 0.5
		_draw_frame(Rect2(cx0, 66, cw, 34), c_bg, c_gold, c_crimson, c_white)
		_draw_px_text("STAGE CLEAR", Vector2(cx0 + 48, 73), c_gold, 2)
		var sub_w := float(stage_clear_sub.length() * 4)
		_draw_px_text(stage_clear_sub, Vector2(cx0 + (cw - sub_w) * 0.5, 89), c_white, 1)


func _paint_greybox() -> void:
	# Minimal greybox fallback when F1 toggles raw gameplay geometry
	draw_rect(Rect2(0, 0, view_width, 14), Color8(20, 20, 32))
	var frac := clampf(float(hp) / float(hp_max), 0.0, 1.0)
	draw_rect(Rect2(6, 4, 60.0 * frac, 6), Color8(220, 64, 64))
	var mfrac := clampf(float(mp) / float(mp_max), 0.0, 1.0)
	draw_rect(Rect2(74, 5, 42.0 * mfrac, 4), Color8(64, 188, 240))
