extends Node
## Coherence check for the hero scene (autoload; does nothing unless `-- --check` is passed).
##
##   godot --headless --path site/tools/hero_scene res://scenes/hero.tscn -- --check [--strict]
##
## Proves the composed-scene rules of the Mode 8 quality bar on the live scene tree, at several
## moments of the loop, instead of trusting anyone's eye:
##
##   S1 support    every actor and prop stands on terrain: under each opaque pixel of its feet row a
##                 physics ray finds solid ground exactly at the feet line (not above it, not below).
##                 A frame of an animation the layout lists as `airborne` (a hop) may leave the
##                 ground by up to `max_air` px, straight above solid ground, and the actor has to
##                 land again within the loop
##   S1 fixtures   every wall fixture lies entirely on back-wall cells (never on a window, never in the open)
##   S1 brackets   every wall fixture has a bracket: a plate that is solid in every frame of the
##                 sprite and overlaps a back-wall cell, so a torch hangs on the wall and does not hover.
##                 The plate is `mounts` in assets/manifest.json (from `mode8 tile`), or `mount` in the layout
##   S2 overlap    no actor or prop intersects a solid cell or another actor or prop
##   S2 clearance  actors that ask for it keep their distance from every wall beside them
##   S2 stairs     the stair cells form one connected run between two walkable floor heights
##   A2 stride     a walking actor covers the ground its walk cycle measures (no sliding feet), and
##                 turns around when a step lands
##   S3 depth      the back wall is darker than the play layer; there is exactly one focal actor,
##                 it stays on screen and the HUD never covers it
##   S4 grid       320x180 viewport, nearest filtering, pixel snap, integer positions, one tile size,
##                 one pixel density (the focal actor is about two tiles tall)
##   S4 palette    every pixel of every texture is one of the scene palette's colors, with binary
##                 alpha. #000000 counts only when the palette's own darkest color is black
##   S4 outline    one outline policy: the actors and props either all carry a dark contour (most of
##                 the silhouette edge in the palette's two darkest colors) or none of them does
##   S5 real       every file under assets/ is listed in assets/manifest.json with the command that
##                 made it; `--strict` also fails while any of them is a placeholder
##
## A layout may list failures it knows about under `known`: [{"rule", "match", "until"}]. They print
## as KNOWN and do not stop a capture, so work in progress can be looked at; with `--strict` (the
## release setting) they are failures like any other.
##
## Prints one line per rule, then `CHECK_JSON {...}`. Exit code 0 only when every rule passes.

const SAMPLES := 16         # moments of the loop that are checked
const RAY_BELOW := 2.0      # how far under the feet a ray looks for ground (px)

var scene: Node2D
var strict := false
var results := {}           # rule -> Array of failure strings (empty = pass)
var notes := {}             # rule -> short description of what was measured
var _seen := {}
var _landed := {}           # thing -> true once a sampled moment shows it on the ground


func _ready() -> void:
	var args := OS.get_cmdline_user_args()
	if not args.has("--check"):
		return
	strict = args.has("--strict")
	_run.call_deferred()


## Record a failure once. `when` says at which moment of the loop it was first seen.
func _fail(rule: String, msg: String, when := "") -> void:
	if _seen.has(rule + msg):
		return
	_seen[rule + msg] = true
	results[rule].append(msg if when == "" else "%s (first at %s)" % [msg, when])


func _run() -> void:
	await get_tree().process_frame
	scene = get_tree().current_scene
	if scene == null or not scene.has_method("apply"):
		print("CHECK error: the current scene is not the hero scene")
		get_tree().quit(2)
		return
	scene.set_process(false)
	await get_tree().physics_frame      # the TileMapLayer bodies enter the physics space
	await get_tree().physics_frame
	for rule in ["S1 support", "S1 fixtures", "S1 brackets", "S2 overlap", "S2 clearance", "S2 stairs", "A2 stride",
			"S3 depth", "S4 grid", "S4 palette", "S4 outline", "S5 real"]:
		results[rule] = []
	_check_stairs()
	_check_stride()
	_check_fixtures()
	_check_brackets()
	_check_grid_static()
	_check_palette()
	_check_outline()
	_check_real()
	for i in SAMPLES:
		var t: float = scene.loop_seconds * i / SAMPLES
		scene.apply(t)
		await get_tree().physics_frame
		_check_moment(t)
	for node in _things():
		if not _landed.get(node.name, false):
			_fail("S1 support", "%s never touches the ground in the loop" % node.name)
	var failed := 0
	var known := 0
	for rule in results:
		var open: Array = []
		for msg in results[rule]:
			var until := _known(rule, msg)
			if until == "" or strict:
				open.append(msg)
			else:
				known += 1
				print("CHECK %-13s KNOWN %s  (%s)" % [rule, msg, until])
		if results[rule].is_empty():
			print("CHECK %-13s PASS  %s" % [rule, notes.get(rule, "")])
		elif not open.is_empty():
			failed += 1
			for msg in open:
				print("CHECK %-13s FAIL  %s" % [rule, msg])
	print("CHECK_JSON " + JSON.stringify({"pass": failed == 0, "strict": strict, "failed_rules": failed,
		"known_failures": known, "samples": SAMPLES, "results": results}))
	get_tree().quit(0 if failed == 0 else 1)


## The `until` note of the layout's `known` entry that covers a failure, or "" when nothing does.
func _known(rule: String, msg: String) -> String:
	for k in scene.spec.get("known", []):
		if str(k.get("rule", "")) == rule and msg.contains(str(k.get("match", ""))):
			return str(k.get("until", "known"))
	return ""


# ----------------------------------------------------------------------------- measuring

## What a node really shows: its frame as an Image, and where that image sits on screen.
func _shown(node: Node2D) -> Dictionary:
	var tex: Texture2D
	var top_left: Vector2
	var flip := false
	if node is AnimatedSprite2D:
		var a: AnimatedSprite2D = node
		tex = a.sprite_frames.get_frame_texture(a.animation, a.frame)
		top_left = a.position + a.offset
		flip = a.flip_h
	else:
		var s: Sprite2D = node
		tex = s.texture
		top_left = s.position + s.offset
		flip = s.flip_h
	var img := tex.get_image()
	if img.is_compressed():
		img.decompress()
	if flip:
		img = img.duplicate()
		img.flip_x()
	var used := img.get_used_rect()
	return {"img": img, "top_left": top_left, "used": used,
		"ink": Rect2(top_left + Vector2(used.position), Vector2(used.size))}


func _solid_cells_under(rect: Rect2) -> Array[Vector2i]:
	var cells: Array[Vector2i] = []
	var a := Vector2i(((rect.position - scene.origin) / scene.tile).floor())
	var b := Vector2i(((rect.end - Vector2(0.001, 0.001) - scene.origin) / scene.tile).floor())
	for y in range(a.y, b.y + 1):
		for x in range(a.x, b.x + 1):
			if scene.solid.get_cell_source_id(Vector2i(x, y)) != -1:
				cells.append(Vector2i(x, y))
	return cells


func _things() -> Array:
	return get_tree().get_nodes_in_group("actor") + get_tree().get_nodes_in_group("prop")


# ----------------------------------------------------------------------------- per moment

func _check_moment(t: float) -> void:
	var space := scene.get_world_2d().direct_space_state
	var stamp := "t=%.1fs" % t
	var inks := {}
	var view := Rect2(Vector2.ZERO, scene.get_viewport_rect().size)
	for node in _things():
		var shown := _shown(node)
		var ink: Rect2 = shown.ink
		inks[node.name] = ink
		# S4 grid: nothing sits between pixels
		if node.position != node.position.round() or node.offset != node.offset.round():
			_fail("S4 grid", "%s is off the pixel grid (position %s, offset %s)" % [node.name, node.position, node.offset], stamp)
		# S1 support: a ray under every opaque pixel of the feet row
		var img: Image = shown.img
		var used: Rect2i = shown.used
		var feet_y: float = ink.end.y
		var worst := ""
		# a frame of an airborne animation (a hop) may be off the ground, by at most `max_air` px
		var air: float = 0.0
		if node is AnimatedSprite2D and scene.is_airborne(node):
			air = float(node.get_meta("spec").get("max_air", 16))
		var reach: float = RAY_BELOW + air
		var down := true
		for x in range(used.position.x, used.end.x):
			if img.get_pixel(x, used.end.y - 1).a < 0.5:
				continue
			var gx: float = shown.top_left.x + x + 0.5
			var q := PhysicsRayQueryParameters2D.create(Vector2(gx, feet_y - 0.5), Vector2(gx, feet_y + reach))
			q.hit_from_inside = true
			var hit := space.intersect_ray(q)
			if hit.is_empty():
				worst = "floats: no ground within %d px under x=%d" % [int(reach), int(gx)]
				down = false
				break
			var gap: float = hit.position.y - feet_y
			if gap > 0.01:
				down = false
				if air <= 0.0:
					worst = "hovers %d px above the ground at x=%d" % [int(round(gap)), int(gx)]
			elif gap < -0.01:
				worst = "is sunk into the ground at x=%d" % int(gx)
		if down and worst == "":
			_landed[node.name] = true
		if worst != "":
			_fail("S1 support", "%s %s (feet line y=%d)" % [node.name, worst, int(feet_y)], stamp)
		# S2 overlap with terrain
		for cell in _solid_cells_under(ink):
			var cut: Rect2 = ink.intersection(scene.solid_rect(cell))
			if cut.get_area() > 0.0:
				_fail("S2 overlap", "%s is %dx%d px inside solid cell %s" % [node.name, int(cut.size.x), int(cut.size.y), cell], stamp)
		# S2 clearance: free space to the left and right at body height
		var want := float(node.get_meta("spec").get("clearance", 0))
		if want > 0.0:
			var band := Rect2(ink.position.x - want, ink.position.y, ink.size.x + want * 2.0, ink.size.y - 1.0)
			for cell in _solid_cells_under(band):
				var c: Rect2 = scene.solid_rect(cell)
				if not band.intersects(c):
					continue
				var gap_px: float = max(c.position.x - ink.end.x, ink.position.x - c.end.x)
				if gap_px < 0.0:
					continue      # inside the wall: the overlap rule reports that
				_fail("S2 clearance", "%s is %d px from wall cell %s, needs %d" % [node.name, int(gap_px), cell, int(want)], stamp)
		# S3: the focal actor stays whole and on screen
		if node.get_meta("spec").get("focal", false) and not view.encloses(ink):
			_fail("S3 depth", "focal actor %s leaves the screen (ink %s)" % [node.name, ink], stamp)
	# S2 overlap between things
	var names := inks.keys()
	for i in names.size():
		for j in range(i + 1, names.size()):
			var cut: Rect2 = inks[names[i]].intersection(inks[names[j]])
			if cut.get_area() > 0.0:
				_fail("S2 overlap", "%s and %s overlap by %dx%d px" % [names[i], names[j], int(cut.size.x), int(cut.size.y)], stamp)
	# S3: the HUD never covers the focal actor
	var hud := scene.get_node_or_null("HUD/Root")
	if hud:
		for node in get_tree().get_nodes_in_group("actor"):
			if not node.get_meta("spec").get("focal", false):
				continue
			for c in hud.get_children():
				if c is Control and (c as Control).get_global_rect().intersects(inks[node.name]):
					_fail("S3 depth", "HUD element %s covers focal actor %s" % [c.name, node.name], stamp)
	notes["S1 support"] = "%d things x %d moments, ray %d px under each feet pixel" % [_things().size(), SAMPLES, int(RAY_BELOW)]
	notes["S2 overlap"] = "%d things against each other and the solid cells" % _things().size()
	notes["S2 clearance"] = "actors that ask for clear space have it"


# ----------------------------------------------------------------------------- static rules

func _check_fixtures() -> void:
	var n := 0
	for node in get_tree().get_nodes_in_group("fixture"):
		n += 1
		var ink: Rect2 = _shown(node).ink
		if not _solid_cells_under(ink).is_empty():
			_fail("S1 fixtures", "%s is inside a solid cell" % node.name)
		var corners := [ink.position, Vector2(ink.end.x - 1, ink.position.y), Vector2(ink.position.x, ink.end.y - 1), ink.end - Vector2.ONE]
		for p in corners:
			var cell := Vector2i(((p - scene.origin) / scene.tile).floor())
			var entry: Dictionary = scene.cell_entry("back", cell)
			if entry.is_empty():
				_fail("S1 fixtures", "%s hangs in the open: no back wall at pixel %s" % [node.name, p])
			elif entry.get("window", false):
				_fail("S1 fixtures", "%s hangs across a window (cell %s)" % [node.name, cell])
	notes["S1 fixtures"] = "%d fixtures, all four corners on back-wall cells" % n


## S1 brackets: a wall fixture is held by a plate that is part of the sprite and sits on the wall.
func _check_brackets() -> void:
	var mounts: Dictionary = _manifest().get("mounts", {})
	var n := 0
	for node in get_tree().get_nodes_in_group("fixture"):
		n += 1
		var d: Dictionary = node.get_meta("spec")
		var m = d.get("mount", mounts.get(d.image))
		if m == null:
			_fail("S1 brackets", "%s has no bracket: no plate is known for %s (`mode8 tile` reported none, the layout names none)" % [node.name, d.image])
			continue
		var plate := Rect2i(int(m[0]), int(m[1]), int(m[2]), int(m[3]))
		if plate.size.x < 3 or plate.size.y < 3:
			_fail("S1 brackets", "%s: a %dx%d px plate is too small to hold anything" % [node.name, plate.size.x, plate.size.y])
			continue
		for i in int(d.get("frames", 1)):      # the plate is solid in every frame: it never flickers with the flame
			var rel := str(d.image) if i == 0 else str(d.image).replace(".png", "_%d.png" % (i + 1))
			var img := Image.load_from_file(ProjectSettings.globalize_path("res://assets/" + rel))
			if img == null or not Rect2i(Vector2i.ZERO, img.get_size()).encloses(plate):
				_fail("S1 brackets", "%s: the plate %s is not inside %s" % [node.name, plate, rel])
				break
			var holes := 0
			for y in range(plate.position.y, plate.end.y):
				for x in range(plate.position.x, plate.end.x):
					if img.get_pixel(x, y).a < 0.5:
						holes += 1
			if holes > 0:
				_fail("S1 brackets", "%s: the plate has %d empty pixels in %s, so it is not a bracket" % [node.name, holes, rel])
				break
		var top_left: Vector2 = (node as Sprite2D).position + (node as Sprite2D).offset
		for corner in [plate.position, Vector2i(plate.end.x - 1, plate.position.y),
				Vector2i(plate.position.x, plate.end.y - 1), plate.end - Vector2i.ONE]:
			var at: Vector2 = top_left + Vector2(corner)
			var cell := Vector2i(((at - scene.origin) / scene.tile).floor())
			var entry: Dictionary = scene.cell_entry("back", cell)
			if entry.is_empty():
				_fail("S1 brackets", "%s: its bracket is bolted to nothing (no back wall at pixel %s)" % [node.name, at])
			elif entry.get("window", false):
				_fail("S1 brackets", "%s: its bracket is bolted to a window (cell %s)" % [node.name, cell])
	notes["S1 brackets"] = "%d fixtures: each has a plate that is solid in every frame and lies on a back-wall cell" % n


func _check_stairs() -> void:
	var steps: Array[Vector2i] = []
	var rows: Array = scene.spec.solid
	for y in rows.size():
		for x in (rows[y] as String).length():
			if scene.cell_entry("solid", Vector2i(x, y)).get("stair", false):
				steps.append(Vector2i(x, y))
	notes["S2 stairs"] = "%d stair cells" % steps.size()
	if steps.is_empty():
		return
	steps.sort_custom(func(a, b): return a.x < b.x)
	var is_solid := func(c: Vector2i) -> bool: return not scene.cell_entry("solid", c).is_empty()
	var rise := 0     # -1: climbs to the right, +1: climbs to the left
	for i in range(1, steps.size()):
		var d: Vector2i = steps[i] - steps[i - 1]
		if d.x != 1 or abs(d.y) != 1 or (rise != 0 and d.y != rise):
			_fail("S2 stairs", "stair cells %s and %s do not form one diagonal run" % [steps[i - 1], steps[i]])
			return
		rise = d.y
	var low: Vector2i = steps[0]
	var high: Vector2i = steps[-1]
	var dir := 1      # x direction from the low end to the high end
	if rise == 1:
		low = steps[-1]
		high = steps[0]
		dir = -1
	elif rise == 0:   # a single step: it climbs towards whichever neighbour is solid at its own height
		dir = 1 if is_solid.call(low + Vector2i(1, 0)) else -1
	for s in steps:
		if not is_solid.call(s + Vector2i(0, 1)):
			_fail("S2 stairs", "stair cell %s has nothing under it" % s)
		if is_solid.call(s + Vector2i(0, -1)):
			_fail("S2 stairs", "stair cell %s is buried under a solid cell" % s)
	# low end: a walkable floor one tile below the step's top, beside it
	var foot: Vector2i = low + Vector2i(-dir, 1)
	if not is_solid.call(foot) or is_solid.call(foot + Vector2i(0, -1)):
		_fail("S2 stairs", "the stairs do not start on a floor (expected walkable ground at cell %s)" % foot)
	# high end: a walkable floor level with the top step, beside it
	var landing: Vector2i = high + Vector2i(dir, 0)
	if not is_solid.call(landing) or is_solid.call(landing + Vector2i(0, -1)):
		_fail("S2 stairs", "the stairs do not reach a floor (expected walkable ground at cell %s)" % landing)
	notes["S2 stairs"] = "%d stair cells: one run from the floor at row %d up to the floor at row %d" % [steps.size(), foot.y, landing.y]


## A2: the patrol speed is the speed the walk frames were drawn for. assets/manifest.json carries
## the measured stride (`motion.<asset>.walk`: frames per cycle and pixels one cycle covers).
func _check_stride() -> void:
	var motion: Dictionary = _manifest().get("motion", {})
	var n := 0
	for node in get_tree().get_nodes_in_group("actor"):
		var d: Dictionary = node.get_meta("spec")
		if not d.has("patrol"):
			continue
		n += 1
		var walk: Dictionary = motion.get(d.asset, {}).get(d.get("anim", "walk"), {})
		if walk.is_empty():
			_fail("A2 stride", "%s walks, but assets/manifest.json has no measured stride for %s" % [node.name, d.asset])
			continue
		var fps: float = float(d.patrol.get("fps", node.sprite_frames.get_animation_speed(d.get("anim", "walk"))))
		var drawn: float = float(walk.cycle_px) * fps / float(walk.frames)      # px per second the frames show
		var speed := float(d.patrol.speed)
		if abs(speed - drawn) > drawn * 0.1:
			_fail("A2 stride", "%s moves at %.1f px/s but its walk covers %.1f px/s at %d fps: the feet slide" % [node.name, speed, drawn, int(fps)])
		var out_frames: float = float(d.patrol.distance) / speed * fps
		var half := float(walk.frames) / 2.0                                    # one step
		if abs(out_frames - round(out_frames)) > 0.01 or fmod(round(out_frames), half) != 0.0:
			_fail("A2 stride", "%s turns around %.2f frames into the walk, not on a step" % [node.name, out_frames])
		var laps: float = scene.loop_seconds / scene.lap_seconds(d.patrol)
		if abs(laps - round(laps)) > 0.001:
			_fail("A2 stride", "%s does not finish its patrol when the loop restarts (%.2f laps)" % [node.name, laps])
		notes["A2 stride"] = "%s: %.1f px/s at %d fps, the walk covers %.1f px/s; turns on a step" % [node.name, speed, int(fps), drawn]
	for node in get_tree().get_nodes_in_group("actor"):
		if node.get_meta("spec").has("patrol"):
			continue
		var seconds := 0.0
		for part in scene.play_list(node):
			seconds += float(part[1])
		var times: float = scene.loop_seconds / max(0.001, seconds)
		if abs(times - round(times)) > 0.001:
			_fail("A2 stride", "%s: its animations take %.2f s, which does not divide the %.1f s loop" % [node.name, seconds, scene.loop_seconds])
	if n == 0:
		notes["A2 stride"] = "nobody walks"


func _check_grid_static() -> void:
	var want := {"display/window/size/viewport_width": 320, "display/window/size/viewport_height": 180,
		"rendering/textures/canvas_textures/default_texture_filter": 0,
		"rendering/2d/snap/snap_2d_transforms_to_pixel": true, "rendering/2d/snap/snap_2d_vertices_to_pixel": true,
		"display/window/stretch/scale_mode": "integer"}
	for key in want:
		if ProjectSettings.get_setting(key) != want[key]:
			_fail("S4 grid", "project setting %s is %s, expected %s" % [key, ProjectSettings.get_setting(key), want[key]])
	for layer in [scene.solid, scene.back]:
		var ts: TileSet = layer.tile_set
		for i in ts.get_source_count():
			var src: TileSetAtlasSource = ts.get_source(ts.get_source_id(i))
			if Vector2i(src.texture.get_size()) != Vector2i(scene.tile, scene.tile):
				_fail("S4 grid", "tile %s is %s, the grid is %d px" % [src.texture.resource_path, src.texture.get_size(), scene.tile])
	var hud := scene.get_node_or_null("HUD/Root")
	if hud:
		for c in hud.get_children():
			if c is Control:
				var r: Rect2 = (c as Control).get_global_rect()
				if r.position != r.position.round() or r.size != r.size.round():
					_fail("S4 grid", "HUD element %s is off the pixel grid (%s)" % [c.name, r])
	var focal := 0
	for node in get_tree().get_nodes_in_group("actor"):
		if node.get_meta("spec").get("focal", false):
			focal += 1
			var tall: float = _shown(node).ink.size.y / scene.tile
			if tall < 1.5 or tall > 2.5:
				_fail("S4 grid", "pixel density: %s is %.2f tiles tall, expected about 2 (32 px on 16 px tiles, or 64 on 32)" % [node.name, tall])
			notes["S4 grid"] = "320x180, nearest, integer positions; %s is %.2f tiles tall" % [node.name, tall]
	if focal != 1:
		_fail("S3 depth", "%d focal actors, expected exactly 1" % focal)
	var tint: Color = scene.back.modulate
	if tint.get_luminance() > 0.8:
		_fail("S3 depth", "the back wall is not pushed back (tint luminance %.2f, needs 0.80 or less)" % tint.get_luminance())
	notes["S3 depth"] = "back wall tint luminance %.2f, one focal actor" % tint.get_luminance()


func _manifest() -> Dictionary:
	var text := FileAccess.get_file_as_string("res://assets/manifest.json")
	if text == "":
		return {}
	var doc = JSON.parse_string(text)
	return doc if doc is Dictionary else {}


func _check_palette() -> void:
	var doc := _manifest()
	var allowed := {}
	for hex in doc.get("palette_colors", []):
		allowed[Color(str(hex)).to_rgba32()] = true
	if allowed.is_empty():
		_fail("S4 palette", "assets/manifest.json declares no palette_colors")
		return
	var files := 0
	for rel in doc.get("files", {}):
		if not str(rel).ends_with(".png") or doc.files[rel].get("shown", true) == false:
			continue
		files += 1
		var img := Image.load_from_file(ProjectSettings.globalize_path("res://assets/" + rel))
		if img == null:
			_fail("S4 palette", "%s cannot be read" % rel)
			continue
		img.convert(Image.FORMAT_RGBA8)
		var data := img.get_data()
		var off := {}
		var soft := 0
		for i in range(0, data.size(), 4):
			var a := data[i + 3]
			if a == 0:
				continue
			if a != 255:
				soft += 1
			var key := (data[i] << 24) | (data[i + 1] << 16) | (data[i + 2] << 8) | 255
			if not allowed.has(key):
				off[key] = off.get(key, 0) + 1
		if soft > 0:
			_fail("S4 palette", "%s has %d semi-transparent pixels" % [rel, soft])
		if not off.is_empty():
			var first: int = off.keys()[0]
			var black: int = off.get(Color.BLACK.to_rgba32(), 0)
			if black > 0:
				_fail("S4 palette", "%s has %d pixels of #000000, which %s does not have: outlines use the palette's darkest color" % [rel, black, doc.get("palette", "the palette")])
			if off.size() > (1 if black > 0 else 0):
				for key in off:
					if key != Color.BLACK.to_rgba32():
						first = key
						break
				_fail("S4 palette", "%s uses %d colors outside %s (for example #%s)" % [rel, off.size() - (1 if black > 0 else 0), doc.get("palette", "the palette"), Color.hex(first).to_html(false)])
	notes["S4 palette"] = "%d textures, all on %s (%d colors) with binary alpha, no stray #000000" % [files, doc.get("palette", "?"), allowed.size()]


## S4 outline: how much of a sprite's silhouette edge is drawn in the palette's two darkest colors.
func _contour_share(img: Image, dark: Dictionary) -> float:
	var w := img.get_width()
	var h := img.get_height()
	var edge := 0
	var inked := 0
	for y in h:
		for x in w:
			if img.get_pixel(x, y).a < 0.5:
				continue
			var open := x == 0 or y == 0 or x == w - 1 or y == h - 1
			if not open:
				open = img.get_pixel(x - 1, y).a < 0.5 or img.get_pixel(x + 1, y).a < 0.5 \
					or img.get_pixel(x, y - 1).a < 0.5 or img.get_pixel(x, y + 1).a < 0.5
			if open:
				edge += 1
				if dark.has(img.get_pixel(x, y).to_rgba32()):
					inked += 1
	return float(inked) / max(1, edge)


func _check_outline() -> void:
	var colors: Array = _manifest().get("palette_colors", []).duplicate()
	if colors.size() < 2:
		return
	colors.sort_custom(func(a, b): return Color(str(a)).get_luminance() < Color(str(b)).get_luminance())
	var dark := {Color.BLACK.to_rgba32(): true}      # black is the palette check's business, not this one's
	for i in 2:
		dark[Color(str(colors[i])).to_rgba32()] = true
	var outlined: Array = []
	var bare: Array = []
	var share := {}
	scene.apply(0.0)
	for node in _things():
		var img: Image = _shown(node).img
		img.convert(Image.FORMAT_RGBA8)
		share[node.name] = _contour_share(img, dark)
		if share[node.name] >= 0.5:
			outlined.append(node.name)
		else:
			bare.append(node.name)
	var most_outlined := outlined.size() >= bare.size()
	var odd: Array = bare if most_outlined else outlined
	var rest: Array = outlined if most_outlined else bare
	for name in odd:
		_fail("S4 outline", "%s %s (%d%% of its edge is in the two darkest colors) while %s %s" % [
			name, "has no dark contour" if most_outlined else "has a dark contour", int(round(share[name] * 100.0)),
			", ".join(rest), "have one" if most_outlined else "have none"])
	notes["S4 outline"] = "%d of %d things %s a dark contour (%s)" % [
		rest.size(), share.size(), "carry" if most_outlined else "lack",
		", ".join(share.keys().map(func(k): return "%s %d%%" % [k, int(round(share[k] * 100.0))]))]


func _walk(dir: String, into: Array) -> void:
	for f in DirAccess.get_files_at(dir):
		if not (f.ends_with(".import") or f.ends_with(".uid")):
			into.append(dir.path_join(f))
	for d in DirAccess.get_directories_at(dir):
		_walk(dir.path_join(d), into)


func _check_real() -> void:
	var doc := _manifest()
	if doc.is_empty():
		_fail("S5 real", "assets/manifest.json is missing: run `python site/tools/make_showcase.py --hero`")
		return
	var listed: Dictionary = doc.get("files", {})
	var on_disk: Array = []
	_walk("res://assets", on_disk)
	for path in on_disk:
		var rel: String = str(path).trim_prefix("res://assets/")
		if rel == "manifest.json":
			continue
		if not listed.has(rel):
			_fail("S5 real", "%s is not in assets/manifest.json: where did it come from?" % rel)
		elif str(listed[rel].get("command", "")) == "":
			_fail("S5 real", "%s has no command in assets/manifest.json" % rel)
	# everything scene.json asks for made it into the tree (a failed load must not pass quietly)
	for group in [["actor", "actors"], ["prop", "props"], ["fixture", "fixtures"]]:
		var want: int = scene.spec.get(group[1], []).size()
		var have := get_tree().get_nodes_in_group(group[0]).size()
		if want != have:
			_fail("S5 real", "scene.json lists %d %s, the scene tree has %d (see the errors above)" % [want, group[1], have])
	var temp: Array = doc.get("placeholders", [])
	if strict and not temp.is_empty():
		_fail("S5 real", "%d placeholder assets: %s" % [temp.size(), ", ".join(temp)])
	notes["S5 real"] = "%d files, each with the command that made it; %d placeholder assets%s" % [
		listed.size(), temp.size(), "" if temp.is_empty() or strict else " (allowed without --strict)"]
