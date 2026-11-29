extends Node2D
## The Mode 8 website hero: a castle interior at dusk, assembled at load time.
##
## Nothing on screen is drawn here. Every texture is a Mode 8 export under res://assets:
##   assets/tiles/<kind>.png            `mode8 tile <kind> --size 32x32`
##   assets/props/<name>.png            `mode8 tile <prop>` (an animated prop: <name>.png, <name>_2.png ...)
##   assets/<actor>/<actor>.tres        `mode8 export --formats atlas,godot` (SpriteFrames)
##   assets/<actor>/<actor>_atlas.json  the same export; `boxes.pivot` is the feet point
##   assets/ui/ui_theme.tres            `mode8 ui --kinds health_bar,slot_frame --font none`
##   assets/icons/<name>.png            `mode8 gen --art-type icon`
## The layout (which tile goes where, where each actor's feet are) is res://scene.json. Pass
## `-- --layout=res://other.json` to load a different one. check.gd reads the groups and metadata
## this script sets ("actor", "prop", "fixture") and proves the result is physically coherent.
##
## The scene is a pure function of time: apply(t) poses everything for second t of a loop, so a
## capture at a fixed frame is reproducible and the 4 s movie loops without a seam.

var spec: Dictionary
var tile := 32
var origin := Vector2.ZERO
var loop_seconds := 4.0
var solid: TileMapLayer
var back: TileMapLayer
var solid_ids := {}      # legend char -> TileSet source id, for the solid layer
var back_ids := {}
var time := 0.0
var _lights: Array[Dictionary] = []
var _flames: Array[Dictionary] = []      # animated fixtures: {"node", "frames": [Texture2D], "fps"}


func _ready() -> void:
	var layout := "res://scene.json"
	for arg in OS.get_cmdline_user_args():
		if arg.begins_with("--layout="):
			layout = arg.substr(9)
	spec = JSON.parse_string(FileAccess.get_file_as_string(layout))
	tile = int(spec.tile)
	origin = Vector2(spec.origin[0], spec.origin[1])
	loop_seconds = float(spec.get("loop_seconds", 4.0))
	_build_sky()
	_build_terrain()
	for d in spec.get("fixtures", []):
		_add_fixture(d)
	for d in spec.get("props", []):
		_add_prop(d)
	for d in spec.get("actors", []):
		_add_actor(d)
	var dusk := CanvasModulate.new()
	dusk.color = Color(spec.get("dusk", "#ffffff"))
	add_child(dusk)
	_build_hud(spec.get("hud", {}))
	apply(0.0)


func _process(delta: float) -> void:
	time = fmod(time + delta, loop_seconds)
	apply(time)


# ----------------------------------------------------------------------------- terrain

func _unshaded() -> CanvasItemMaterial:
	var m := CanvasItemMaterial.new()
	m.light_mode = CanvasItemMaterial.LIGHT_MODE_UNSHADED
	return m


func _build_sky() -> void:
	# What the window arches show. Unshaded, so the dusk tint and the torches leave it alone.
	var sky := ColorRect.new()
	sky.name = "Sky"
	sky.color = Color(spec.get("sky", "#000000"))
	sky.size = Vector2(get_viewport_rect().size)
	sky.z_index = -20
	sky.material = _unshaded()
	add_child(sky)


func _tileset(layer: String, physics: bool) -> Dictionary:
	var ts := TileSet.new()
	ts.tile_size = Vector2i(tile, tile)
	if physics:
		ts.add_physics_layer()
	var ids := {}
	var half := tile / 2.0
	for ch in spec.legend:
		var entry: Dictionary = spec.legend[ch]
		if entry.layer != layer:
			continue
		var src := TileSetAtlasSource.new()
		src.texture = load("res://assets/tiles/%s.png" % entry.kind)
		src.texture_region_size = Vector2i(tile, tile)
		src.create_tile(Vector2i.ZERO)
		ids[ch] = ts.add_source(src)
		if physics:
			var data := src.get_tile_data(Vector2i.ZERO, 0)
			data.add_collision_polygon(0)
			var top := -half + float(entry.get("top", 0))      # a grass lip: the blades stand above the surface
			data.set_collision_polygon_points(0, 0, PackedVector2Array([
				Vector2(-half, top), Vector2(half, top), Vector2(half, half), Vector2(-half, half)]))
	return {"tileset": ts, "ids": ids}


func _paint(layer: TileMapLayer, rows: Array, ids: Dictionary) -> void:
	for y in rows.size():
		var row: String = rows[y]
		for x in row.length():
			var ch := row[x]
			if ids.has(ch):
				layer.set_cell(Vector2i(x, y), ids[ch], Vector2i.ZERO)


func _build_terrain() -> void:
	var b := _tileset("back", false)
	back = TileMapLayer.new()
	back.name = "Back"
	back.tile_set = b.tileset
	back.position = origin
	back.z_index = -10
	back.modulate = Color(spec.get("back_tint", "#ffffff"))   # S3: the back wall sits behind the play layer
	add_child(back)
	back_ids = b.ids
	_paint(back, spec.back, back_ids)

	var s := _tileset("solid", true)
	solid = TileMapLayer.new()
	solid.name = "Solid"
	solid.tile_set = s.tileset
	solid.position = origin
	add_child(solid)
	solid_ids = s.ids
	_paint(solid, spec.solid, solid_ids)


## The legend entry of the cell at grid position `cell` in one of the two grids, or {} if empty.
func cell_entry(grid: String, cell: Vector2i) -> Dictionary:
	var rows: Array = spec[grid]
	if cell.y < 0 or cell.y >= rows.size():
		return {}
	var row: String = rows[cell.y]
	if cell.x < 0 or cell.x >= row.length():
		return {}
	var entry: Dictionary = spec.legend.get(row[cell.x], {})
	return entry if entry.get("layer", "") == grid else {}


func cell_rect(cell: Vector2i) -> Rect2:
	return Rect2(origin + Vector2(cell) * tile, Vector2(tile, tile))


## The part of a solid cell that is really solid: the cell minus the blades of a grass lip.
func solid_rect(cell: Vector2i) -> Rect2:
	var top := float(cell_entry("solid", cell).get("top", 0))
	var r := cell_rect(cell)
	return Rect2(r.position + Vector2(0, top), r.size - Vector2(0, top))


# ----------------------------------------------------------------------------- things

func _add_actor(d: Dictionary) -> void:
	var id: String = d.asset
	var meta: Dictionary = JSON.parse_string(
		FileAccess.get_file_as_string("res://assets/%s/%s_atlas.json" % [id, id]))
	var spr := AnimatedSprite2D.new()
	spr.name = d.id
	spr.sprite_frames = load("res://assets/%s/%s.tres" % [id, id])
	spr.centered = false
	spr.animation = d.get("anim", "idle")
	spr.set_meta("spec", d)
	spr.set_meta("pivot", Vector2(meta.boxes.pivot[0], meta.boxes.pivot[1]))
	spr.set_meta("frame_size", Vector2(meta.boxes.frame_size[0], meta.boxes.frame_size[1]))
	spr.add_to_group("actor")
	add_child(spr)


func _add_prop(d: Dictionary) -> void:
	var spr := Sprite2D.new()
	spr.name = d.id
	spr.texture = load("res://assets/" + d.image)
	spr.centered = false
	var size := spr.texture.get_size()
	spr.position = Vector2(d.feet[0], d.feet[1]) - Vector2(floor(size.x / 2.0), size.y)
	spr.set_meta("spec", d)
	spr.add_to_group("prop")
	add_child(spr)


func _radial(size: int) -> GradientTexture2D:
	var g := Gradient.new()
	g.set_color(0, Color(1, 1, 1, 1))
	g.set_color(1, Color(0, 0, 0, 0))
	var tex := GradientTexture2D.new()
	tex.gradient = g
	tex.fill = GradientTexture2D.FILL_RADIAL
	tex.fill_from = Vector2(0.5, 0.5)
	tex.fill_to = Vector2(1.0, 0.5)
	tex.width = size
	tex.height = size
	return tex


func _add_fixture(d: Dictionary) -> void:
	# A wall torch: the sprite hangs on the back wall (its bracket's bottom-centre is `base`),
	# stays full bright, and carries a PointLight2D.
	var spr := Sprite2D.new()
	spr.name = d.id
	spr.texture = load("res://assets/" + d.image)
	spr.centered = false
	var size := spr.texture.get_size()
	spr.position = Vector2(d.base[0], d.base[1]) - Vector2(floor(size.x / 2.0), size.y)
	spr.z_index = -5
	spr.material = _unshaded()
	spr.set_meta("spec", d)
	spr.add_to_group("fixture")
	add_child(spr)
	var count := int(d.get("frames", 1))
	if count > 1:      # `mode8 tile torch` writes torch.png, torch_2.png ...
		var frames: Array[Texture2D] = [spr.texture]
		for i in range(2, count + 1):
			frames.append(load("res://assets/" + str(d.image).replace(".png", "_%d.png" % i)))
		_flames.append({"node": spr, "frames": frames, "fps": float(d.get("fps", 6)), "phase": _flames.size()})
	if d.has("light"):
		var l: Dictionary = d.light
		var light := PointLight2D.new()
		light.name = d.id + "_light"
		light.texture = _radial(int(l.get("size", 160)))
		light.position = Vector2(d.base[0], d.base[1]) + Vector2(l.offset[0], l.offset[1])
		light.color = Color(l.get("color", "#ffffff"))
		light.energy = float(l.get("energy", 1.0))
		add_child(light)
		_lights.append({"node": light, "energy": light.energy, "phase": _lights.size() * 1.7})


# ----------------------------------------------------------------------------- HUD

func _build_hud(h: Dictionary) -> void:
	if h.is_empty():
		return
	var layer := CanvasLayer.new()
	layer.name = "HUD"
	add_child(layer)
	var root := Control.new()
	root.name = "Root"
	root.set_anchors_preset(Control.PRESET_FULL_RECT)
	root.theme = load("res://assets/ui/ui_theme.tres")
	root.mouse_filter = Control.MOUSE_FILTER_IGNORE
	layer.add_child(root)
	if h.has("health"):
		var bar := ProgressBar.new()
		bar.name = "Health"
		bar.show_percentage = false
		bar.value = float(h.health.value)
		root.add_child(bar)
		bar.position = Vector2(h.health.pos[0], h.health.pos[1])
		bar.size = Vector2(h.health.size[0], h.health.size[1])
	for i in h.get("slots", []).size():
		var s: Dictionary = h.slots[i]
		var slot := PanelContainer.new()
		slot.name = "Slot%d" % i
		slot.theme_type_variation = &"SlotFrame"
		root.add_child(slot)
		slot.position = Vector2(s.pos[0], s.pos[1])
		slot.custom_minimum_size = Vector2(s.size[0], s.size[1])
		slot.size = slot.custom_minimum_size
		if s.get("icon") != null:
			var icon := TextureRect.new()
			icon.texture = load("res://assets/" + s.icon)
			icon.stretch_mode = TextureRect.STRETCH_KEEP_CENTERED
			slot.add_child(icon)


# ----------------------------------------------------------------------------- time

## Where a patrolling actor is at second `t`: {"along": px from its start, "back": on the way back,
## "walking": bool, "clock": seconds into the current leg}. One lap is out, pause, back, pause.
func patrol_at(p: Dictionary, t: float) -> Dictionary:
	var out_time: float = float(p.distance) / float(p.speed)
	var pause := float(p.get("pause", 0.0))
	var phase := fposmod(t, lap_seconds(p))
	if phase < out_time:
		return {"along": phase * float(p.speed), "back": false, "walking": true, "clock": phase}
	if phase < out_time + pause:
		return {"along": float(p.distance), "back": false, "walking": false, "clock": phase - out_time}
	if phase < out_time * 2.0 + pause:
		var gone := phase - out_time - pause
		return {"along": float(p.distance) - gone * float(p.speed), "back": true, "walking": true, "clock": gone}
	return {"along": 0.0, "back": true, "walking": false, "clock": phase - out_time * 2.0 - pause}


func lap_seconds(p: Dictionary) -> float:
	return 2.0 * (float(p.distance) / float(p.speed) + float(p.get("pause", 0.0)))


## Frames per second an actor's animation plays at: the patrol's own rate when it walks (so the
## stride matches the ground it covers), otherwise the rate the export wrote into the SpriteFrames.
func anim_fps(spr: AnimatedSprite2D) -> float:
	var d: Dictionary = spr.get_meta("spec")
	if d.has("patrol") and d.patrol.has("fps") and spr.animation != &"idle":
		return float(d.patrol.fps)
	return spr.sprite_frames.get_animation_speed(spr.animation)


## Pose the whole scene for second `t` of the loop.
func apply(t: float) -> void:
	t = fposmod(t, loop_seconds)
	for node in get_tree().get_nodes_in_group("actor"):
		var spr: AnimatedSprite2D = node
		var d: Dictionary = spr.get_meta("spec")
		var pivot: Vector2 = spr.get_meta("pivot")
		var frame_w: float = spr.get_meta("frame_size").x
		var feet := Vector2(d.feet[0], d.feet[1])
		var left := str(d.get("facing", "right")) == "left"     # the exports face right
		var anim: StringName = d.get("anim", "idle")
		var clock := t
		if d.has("patrol"):
			# walk out, stand, walk back, stand: each leg starts on the first frame of the walk
			var p := patrol_at(d.patrol, t)
			feet.x += round(p.along) * (-1.0 if left else 1.0)
			if p.back:
				left = not left
			clock = p.clock
			if not p.walking:
				anim = &"idle"
		spr.flip_h = left
		spr.offset = Vector2(-(frame_w - pivot.x) if left else -pivot.x, -pivot.y)
		spr.position = feet
		if spr.animation != anim:
			spr.animation = anim
		var count := spr.sprite_frames.get_frame_count(anim)
		spr.frame = int(floor(clock * anim_fps(spr) + 0.0001)) % max(1, count)
	for f in _flames:
		var frames: Array = f.frames
		(f.node as Sprite2D).texture = frames[(int(floor(t * f.fps)) + f.phase) % frames.size()]
	for l in _lights:
		# two sines whose periods divide the loop, stepped so the flicker stays crisp
		var k := 1.0 + 0.10 * sin(TAU * 2.0 * t / loop_seconds * 2.0 + l.phase) \
			+ 0.06 * sin(TAU * 5.0 * t / loop_seconds * 2.0 + l.phase * 2.0)
		(l.node as PointLight2D).energy = l.energy * round(k * 16.0) / 16.0
