extends SceneTree
## Mode 8 starter scene check (tests/test_starters_v11.py): the composed-scene rules S1-S4 of the
## quality bar, measured on the live main.tscn with real physics, headless.
##
##   godot --headless --path <project>/godot -s res://mode8_starter_check.gd -- --mode8-check=<abs json>
##
## The JSON (written by the test from mode8.starters.check_spec) lists every placed thing with its
## node path, its ink rect and feet pixels relative to its position, and the level's stairs. The
## test separately proves Godot draws the scene exactly like Mode 8's preview, so these rects are
## what is on screen.
##
##   S1 support   side view: a ray under every opaque feet pixel finds solid ground exactly at the
##                feet line; top/iso: the feet stand on a floor cell, never on a solid cell
##   S1 fixtures  wall fixtures lie on back-wall cells only (never on a window or a door)
##   S2 overlap   no thing's ink intersects a solid (terrain or another body) or another thing
##   S2 stairs    stair cells form one diagonal run from a walkable floor to a walkable floor
##   S3 depth     exactly one focal actor, fully on screen, never covered by the HUD
##   S4 grid      pixel-correct project settings, integer positions and HUD rects, hero density
##   S1 brackets  every wall fixture's bracket plate (solid in every frame, measured by the test) lies on
##                back-wall cells: a torch hangs on the wall, it does not hover
##   S4 palette   every texture under res://art is the scene palette with binary alpha (#000000 only
##                when the palette has it); a contact-shadow decal is one palette color at one alpha
##   S4 outline   one outline policy: the actors, props and fixtures either all carry a dark contour
##                (most of the silhouette edge in the palette's two darkest colors) or none of them does
##   S5 real      main.tscn is the project's main scene and every resource it uses exists in the project
##   life         lights flicker in step with their fixture, every actor breathes (idle >= 2 frames), the
##                enemy waits, patrols its distance and back, stays on the floor and never slides
##                (it only moves on its move frames)
##   walk         the player walks with the real controller (stairs climbed / solids block)
## Prints `MODE8_REPORT {...}` and exits 0 (the test asserts on the report).

var spec := {}
var main: Node
var results := {}
var notes := {}


func _initialize() -> void:
	var path := ""
	for a in OS.get_cmdline_user_args():
		if a.begins_with("--mode8-check="):
			path = a.substr(14)
	spec = JSON.parse_string(FileAccess.get_file_as_string(path))
	main = load("res://main.tscn").instantiate()
	root.add_child(main)
	current_scene = main
	for rule in ["S1 support", "S1 fixtures", "S1 brackets", "S2 overlap", "S2 stairs", "S3 depth", "S4 grid",
			"S4 palette", "S4 outline", "S5 real", "life", "walk"]:
		results[rule] = []
	_run.call_deferred()


func _fail(rule: String, msg: String) -> void:
	if not results[rule].has(msg):
		results[rule].append(msg)


func _layer(layer_name: String) -> TileMapLayer:
	return main.get_node_or_null(layer_name) as TileMapLayer


func _ink(t: Dictionary, node: Node2D) -> Rect2:
	var r: Array = t["ink"]
	var p := node.global_position
	return Rect2(p.x + r[0], p.y + r[1], r[2] - r[0], r[3] - r[1])


func _run() -> void:
	for i in 3:
		await physics_frame
	var things := {}
	for t in spec["things"]:
		var node := main.get_node_or_null(t["path"]) as Node2D
		if node == null:
			_fail("S4 grid", "%s is missing from main.tscn" % t["path"])
			continue
		things[t["name"]] = node
		for g in t["groups"]:
			if not node.is_in_group(g):
				_fail("S4 grid", "%s is not in group %s" % [t["name"], g])
		var want := Vector2(t["x"], t["y"])
		if node.global_position.distance_to(want) > 0.01:
			_fail("S4 grid", "%s stands at %s, planned at %s" % [t["name"], node.global_position, want])
		if node.global_position.distance_to(node.global_position.round()) > 0.01:
			_fail("S4 grid", "%s is off the pixel grid (%s)" % [t["name"], node.global_position])
	_check_support(things)
	_check_brackets(things)
	_check_overlap(things)
	_check_stairs()
	_check_depth_and_grid(things)
	_check_palette()
	_check_outline(things)
	_check_real()
	await _check_life(things)
	await _walk(things)
	var failed := 0
	for rule in results:
		if not results[rule].is_empty():
			failed += 1
	print("MODE8_REPORT " + JSON.stringify({"pass": failed == 0, "results": results, "notes": notes}))
	quit(0)


func _space() -> PhysicsDirectSpaceState2D:
	return main.get_viewport().world_2d.direct_space_state


func _check_support(things: Dictionary) -> void:
	var view: String = spec["view"]
	var n := 0
	for t in spec["things"]:
		if not things.has(t["name"]):
			continue
		var node: Node2D = things[t["name"]]
		var ink := _ink(t, node)
		if t["kind"] == "fixture":
			_check_fixture(t, ink)
			continue
		n += 1
		if view == "side":
			var feet_y := node.global_position.y
			for fx in t["feet"]:
				var gx: float = node.global_position.x + fx + 0.5
				var q := PhysicsRayQueryParameters2D.create(Vector2(gx, feet_y - 0.5), Vector2(gx, feet_y + 2.0))
				q.hit_from_inside = true
				q.collide_with_bodies = true
				var ex := []
				if node is CollisionObject2D:
					ex.append((node as CollisionObject2D).get_rid())
				q.exclude = ex
				var hit := _space().intersect_ray(q)
				if hit.is_empty():
					_fail("S1 support", "%s floats: no ground under x=%d" % [t["name"], int(gx)])
					break
				var gap: float = hit.position.y - feet_y
				if absf(gap) > 0.01:
					_fail("S1 support", "%s is %+d px off the ground at x=%d" % [t["name"], int(round(gap)), int(gx)])
					break
		else:
			var p := node.global_position + Vector2(0, -1)
			var on_floor := false
			for lname in spec["floor_layers"]:
				var l := _layer(lname)
				if l and l.get_cell_source_id(l.local_to_map(l.to_local(p))) != -1:
					on_floor = true
			if not on_floor:
				_fail("S1 support", "%s does not stand on a floor cell" % t["name"])
			for lname in spec["solid_layers"]:
				var l := _layer(lname)
				if l and l.get_cell_source_id(l.local_to_map(l.to_local(p))) != -1:
					_fail("S1 support", "%s stands on solid layer %s" % [t["name"], lname])
	notes["S1 support"] = "%d things" % n


func _check_fixture(t: Dictionary, ink: Rect2) -> void:
	var back := _layer(spec["back_layer"])
	var corners := [ink.position, Vector2(ink.end.x - 1, ink.position.y), Vector2(ink.position.x, ink.end.y - 1),
		ink.end - Vector2.ONE]
	for c in corners:
		var cell := back.local_to_map(back.to_local(c))
		if back.get_cell_source_id(cell) == -1:
			_fail("S1 fixtures", "%s hangs in the open at %s" % [t["name"], c])
		elif spec["no_fixture_cells"].has([back.get_cell_atlas_coords(cell).x, back.get_cell_atlas_coords(cell).y]):
			_fail("S1 fixtures", "%s hangs across a window or door (cell %s)" % [t["name"], cell])
	for lname in spec["solid_layers"]:
		var l := _layer(lname)
		for c in corners:
			if l.get_cell_source_id(l.local_to_map(l.to_local(c))) != -1:
				_fail("S1 fixtures", "%s overlaps solid layer %s" % [t["name"], lname])


func _check_overlap(things: Dictionary) -> void:
	var inks := {}
	for t in spec["things"]:
		if not things.has(t["name"]):
			continue
		var node: Node2D = things[t["name"]]
		var ink := _ink(t, node)
		inks[t["name"]] = ink
		if t["kind"] == "fixture":
			continue
		# The ink's own box, shrunk by half a pixel so touching the floor is not an overlap.
		var shape := RectangleShape2D.new()
		shape.size = ink.size - Vector2(1, 1)
		var q := PhysicsShapeQueryParameters2D.new()
		q.shape = shape
		q.transform = Transform2D(0, ink.get_center())
		q.collide_with_bodies = true
		var ex := []
		if node is CollisionObject2D:
			ex.append((node as CollisionObject2D).get_rid())
		q.exclude = ex
		for hit in _space().intersect_shape(q, 8):
			var other = hit.get("collider")
			var who: String = other.name if other else "?"
			if spec["view"] == "side" or not (other is CharacterBody2D or other is StaticBody2D):
				_fail("S2 overlap", "%s intersects solid %s" % [t["name"], who])
	var names := inks.keys()
	for i in names.size():
		for j in range(i + 1, names.size()):
			var cut: Rect2 = inks[names[i]].intersection(inks[names[j]])
			if cut.get_area() > 0.0:
				_fail("S2 overlap", "%s and %s overlap by %dx%d px" % [names[i], names[j], int(cut.size.x), int(cut.size.y)])
	notes["S2 overlap"] = "%d things against solids and each other" % names.size()


func _check_stairs() -> void:
	var steps: Array = spec.get("stairs", [])
	notes["S2 stairs"] = "%d stair cells" % steps.size()
	if steps.is_empty():
		return
	var l := _layer(spec["solid_layers"][0])
	var solid := func(c: Vector2i) -> bool: return l.get_cell_source_id(c) != -1
	var cells: Array[Vector2i] = []
	for s in steps:
		cells.append(Vector2i(s[0], s[1]))
	cells.sort_custom(func(a, b): return a.x < b.x)
	for i in range(1, cells.size()):
		var d: Vector2i = cells[i] - cells[i - 1]
		if d != Vector2i(1, -1):
			_fail("S2 stairs", "stair cells %s and %s do not climb one diagonal run" % [cells[i - 1], cells[i]])
			return
	for c in cells:
		if not solid.call(c + Vector2i(0, 1)):
			_fail("S2 stairs", "stair %s has nothing under it" % c)
		if solid.call(c + Vector2i(0, -1)):
			_fail("S2 stairs", "stair %s is buried" % c)
	var foot: Vector2i = cells[0] + Vector2i(-1, 1)
	if not solid.call(foot) or solid.call(foot + Vector2i(0, -1)):
		_fail("S2 stairs", "the stairs do not start on a walkable floor (cell %s)" % foot)
	var landing: Vector2i = cells[-1] + Vector2i(1, 0)
	if not solid.call(landing) or solid.call(landing + Vector2i(0, -1)):
		_fail("S2 stairs", "the stairs do not reach a walkable floor (cell %s)" % landing)
	notes["S2 stairs"] = "%d steps from floor cell %s up to floor cell %s" % [cells.size(), foot, landing]


func _check_depth_and_grid(things: Dictionary) -> void:
	var want := {"display/window/size/viewport_width": spec["viewport"][0],
		"display/window/size/viewport_height": spec["viewport"][1],
		"rendering/textures/canvas_textures/default_texture_filter": 0,
		"rendering/2d/snap/snap_2d_transforms_to_pixel": true, "rendering/2d/snap/snap_2d_vertices_to_pixel": true,
		"display/window/stretch/mode": "viewport", "display/window/stretch/scale_mode": "integer"}
	for key in want:
		if ProjectSettings.get_setting(key) != want[key]:
			_fail("S4 grid", "project setting %s is %s, expected %s" % [key, ProjectSettings.get_setting(key), want[key]])
	var focal := get_nodes_in_group("focal")
	if focal.size() != 1:
		_fail("S3 depth", "%d focal actors, expected 1" % focal.size())
	var view := Rect2(Vector2.ZERO, Vector2(spec["viewport"][0], spec["viewport"][1]))
	var hud := main.get_node_or_null("HUD/Root") as Control
	for t in spec["things"]:
		if not things.has(t["name"]) or not t["groups"].has("focal"):
			continue
		var ink := _ink(t, things[t["name"]])
		if not view.encloses(ink):
			_fail("S3 depth", "focal %s leaves the screen (%s)" % [t["name"], ink])
		if hud:
			for c in hud.get_children():
				if c is Control and (c as Control).get_global_rect().intersects(ink):
					_fail("S3 depth", "HUD %s covers focal %s" % [c.name, t["name"]])
		var tall: float = ink.size.y / float(spec["density_unit"])
		notes["S4 grid"] = "%s is %.2f units tall" % [t["name"], tall]
		if tall < spec["density"][0] or tall > spec["density"][1]:
			_fail("S4 grid", "pixel density: %s is %.2f units tall, expected %s" % [t["name"], tall, spec["density"]])
	if hud:
		for c in hud.get_children():
			if c is Control:
				var r := (c as Control).get_global_rect()
				if r.position != r.position.round() or r.size != r.size.round():
					_fail("S4 grid", "HUD %s is off the pixel grid (%s)" % [c.name, r])


func _walk(things: Dictionary) -> void:
	var w: Dictionary = spec.get("walk", {})
	if w.is_empty():
		return
	var hero := main.get_node(w["path"]) as CharacterBody2D
	hero.global_position = Vector2(w["start"][0], w["start"][1])
	for i in 3:
		await physics_frame
	for a in w["actions"]:
		Input.action_press(a)
	var poly := PackedVector2Array()
	for v in w.get("forbid_poly", []):
		poly.append(Vector2(v[0], v[1]))
	for i in int(w["frames"]):
		await physics_frame
		if poly.size() > 2 and Geometry2D.is_point_in_polygon(hero.global_position, poly):
			_fail("walk", "%s walked into a solid footprint at %s (%s)" % [hero.name, hero.global_position, w.get("why", "")])
	for a in w["actions"]:
		Input.action_release(a)
	for i in 20:
		await physics_frame
	var p := hero.global_position
	notes["walk"] = "from %s to %s, on floor %s" % [Vector2(w["start"][0], w["start"][1]), p, hero.is_on_floor()]
	if w.has("max_y") and p.y > float(w["max_y"]) + 0.5:
		_fail("walk", "%s ends at y=%.1f, expected <= %s (%s)" % [hero.name, p.y, w["max_y"], w.get("why", "")])
	if w.has("min_x") and p.x < float(w["min_x"]):
		_fail("walk", "%s ends at x=%.1f, expected >= %s (%s)" % [hero.name, p.x, w["min_x"], w.get("why", "")])
	if w.has("max_x") and p.x > float(w["max_x"]):
		_fail("walk", "%s ends at x=%.1f, expected <= %s (%s)" % [hero.name, p.x, w["max_x"], w.get("why", "")])
	if spec["view"] == "side" and not hero.is_on_floor():
		_fail("walk", "%s is not on the floor after walking" % hero.name)


# ----------------------------------------------------------------------------- round-2 rules

func _check_brackets(things: Dictionary) -> void:
	var back := _layer(spec["back_layer"])
	var n := 0
	for t in spec["things"]:
		if t["kind"] != "fixture" or not things.has(t["name"]):
			continue
		n += 1
		if not t.has("mount"):
			_fail("S1 brackets", "%s has no bracket: no plate is solid in every frame below its flame" % t["name"])
			continue
		var m: Array = t["mount"]
		var p: Vector2 = (things[t["name"]] as Node2D).global_position
		var plate := Rect2(p.x + m[0], p.y + m[1], m[2], m[3])
		for c in [plate.position, Vector2(plate.end.x - 1, plate.position.y), Vector2(plate.position.x, plate.end.y - 1),
				plate.end - Vector2.ONE]:
			var cell := back.local_to_map(back.to_local(c))
			if back.get_cell_source_id(cell) == -1:
				_fail("S1 brackets", "%s: its bracket is bolted to nothing at %s" % [t["name"], c])
			elif spec["no_fixture_cells"].has([back.get_cell_atlas_coords(cell).x, back.get_cell_atlas_coords(cell).y]):
				_fail("S1 brackets", "%s: its bracket is bolted to a window or door (cell %s)" % [t["name"], cell])
			for lname in spec["solid_layers"]:
				var l := _layer(lname)
				if l.get_cell_source_id(l.local_to_map(l.to_local(c))) != -1:
					_fail("S1 brackets", "%s: its bracket is inside solid layer %s" % [t["name"], lname])
	notes["S1 brackets"] = "%d fixtures, each plate on back-wall cells" % n


func _pngs(dir: String, into: Array) -> void:
	for f in DirAccess.get_files_at(dir):
		if f.ends_with(".png"):
			into.append(dir.path_join(f))
	for d in DirAccess.get_directories_at(dir):
		_pngs(dir.path_join(d), into)


func _check_palette() -> void:
	var allowed := {}
	for hex in spec.get("palette_colors", []):
		allowed[Color(str(hex)).to_rgba32()] = true
	if allowed.is_empty():
		_fail("S4 palette", "the check spec lists no palette colors")
		return
	var black := Color.BLACK.to_rgba32()
	var files: Array = []
	_pngs("res://art", files)
	var decals := 0
	for path in files:
		var img := Image.load_from_file(ProjectSettings.globalize_path(path))
		if img == null:
			_fail("S4 palette", "%s cannot be read" % path)
			continue
		img.convert(Image.FORMAT_RGBA8)
		var data := img.get_data()
		var decal: bool = str(path).begins_with("res://art/shadows/")
		var off := {}
		var alphas := {}
		var colors := {}
		for i in range(0, data.size(), 4):
			var a := data[i + 3]
			if a == 0:
				continue
			var key := (data[i] << 24) | (data[i + 1] << 16) | (data[i + 2] << 8) | 255
			alphas[a] = true
			colors[key] = true
			if not allowed.has(key) and not (key == black and spec.get("black_allowed", false)):
				off[key] = off.get(key, 0) + 1
		if decal:
			decals += 1
			if colors.size() != 1 or alphas.size() != 1:
				_fail("S4 palette", "%s is not a shadow decal (%d colors, %d alpha levels; expected one of each)" % [path, colors.size(), alphas.size()])
		elif alphas.size() > 1 or (alphas.size() == 1 and not alphas.has(255)):
			_fail("S4 palette", "%s has semi-transparent pixels" % path)
		if not off.is_empty():
			var first: int = off.keys()[0]
			if off.has(black):
				_fail("S4 palette", "%s has %d pixels of #000000, which %s does not have: outlines use the palette's darkest color" % [path, off[black], spec.get("palette", "the palette")])
			elif true:
				_fail("S4 palette", "%s uses %d colors outside %s (for example #%s)" % [path, off.size(), spec.get("palette", "the palette"), Color.hex(first).to_html(false)])
	notes["S4 palette"] = "%d textures on %s (%d colors) with binary alpha, %d one-color shadow decals" % [files.size() - decals, spec.get("palette", "?"), allowed.size(), decals]


## The image a thing shows right now (its Sprite2D texture or its AnimatedSprite2D's current frame).
func _shown_image(node: Node) -> Image:
	var spr: Node = node
	if not (spr is Sprite2D or spr is AnimatedSprite2D):
		spr = node.get_node_or_null("AnimatedSprite2D")
		if spr == null:
			spr = node.get_node_or_null("Sprite2D")
	var tex: Texture2D = null
	if spr is Sprite2D:
		tex = (spr as Sprite2D).texture
	elif spr is AnimatedSprite2D:
		var a := spr as AnimatedSprite2D
		tex = a.sprite_frames.get_frame_texture(a.animation, a.frame)
	if tex == null:
		return null
	var region := Rect2i()
	if tex is AtlasTexture:
		region = Rect2i((tex as AtlasTexture).region)
		tex = (tex as AtlasTexture).atlas
	if tex is CanvasTexture:
		tex = (tex as CanvasTexture).diffuse_texture
	var img := tex.get_image()
	if img == null:
		return null
	if img.is_compressed():
		img.decompress()
	img.convert(Image.FORMAT_RGBA8)
	if region.size != Vector2i.ZERO:
		img = img.get_region(region)
	return img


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


func _check_outline(things: Dictionary) -> void:
	var colors: Array = spec.get("palette_colors", []).duplicate()
	if colors.size() < 2:
		return
	colors.sort_custom(func(a, b): return Color(str(a)).get_luminance() < Color(str(b)).get_luminance())
	var dark := {Color.BLACK.to_rgba32(): true}
	for i in 2:
		dark[Color(str(colors[i])).to_rgba32()] = true
	var outlined: Array = []
	var bare: Array = []
	var share := {}
	for t in spec["things"]:
		if not things.has(t["name"]):
			continue
		var img := _shown_image(things[t["name"]])
		if img == null:
			_fail("S4 outline", "%s: cannot read the image it shows" % t["name"])
			continue
		share[t["name"]] = _contour_share(img, dark)
		if share[t["name"]] >= 0.5:
			outlined.append(t["name"])
		else:
			bare.append(t["name"])
	var most := outlined.size() >= bare.size()
	var odd: Array = bare if most else outlined
	var rest: Array = outlined if most else bare
	for name in odd:
		_fail("S4 outline", "%s %s (%d%% of its edge in the two darkest colors) while %d others %s" % [
			name, "has no dark contour" if most else "has a dark contour", int(round(share[name] * 100.0)),
			rest.size(), "have one" if most else "have none"])
	notes["S4 outline"] = "%d of %d things %s a dark contour" % [rest.size(), share.size(), "carry" if most else "lack"]


func _check_real() -> void:
	var main_scene := str(ProjectSettings.get_setting("application/run/main_scene"))
	if main_scene != "res://main.tscn":
		_fail("S5 real", "the project's main scene is %s, not res://main.tscn" % main_scene)
	var n := 0
	for dep in ResourceLoader.get_dependencies("res://main.tscn"):
		var path := str(dep).get_slice("::", 2) if str(dep).contains("::") else str(dep)
		n += 1
		if not path.begins_with("res://"):
			_fail("S5 real", "main.tscn uses %s from outside the project" % path)
		elif not ResourceLoader.exists(path):
			_fail("S5 real", "main.tscn uses %s, which does not exist" % path)
	notes["S5 real"] = "main.tscn is the main scene; %d resources, all in the project" % n


func _check_life(things: Dictionary) -> void:
	var lit := 0
	for l in spec.get("lights", []):
		var light := main.get_node_or_null("Lights/" + str(l["name"])) as AnimatedSprite2D
		var fix: Node = things.get(l["fixture"])
		var flame: AnimatedSprite2D = fix.get_node_or_null("AnimatedSprite2D") if fix else null
		if light == null or flame == null:
			_fail("life", "light %s or its fixture %s is missing" % [l["name"], l["fixture"]])
			continue
		lit += 1
		if not light.is_playing() or not flame.is_playing():
			_fail("life", "%s does not flicker (light playing %s, flame playing %s)" % [l["fixture"], light.is_playing(), flame.is_playing()])
		var lf := light.sprite_frames
		var ff := flame.sprite_frames
		if lf.get_frame_count(light.animation) != ff.get_frame_count(flame.animation) \
				or absf(lf.get_animation_speed(light.animation) - ff.get_animation_speed(flame.animation)) > 0.001:
			_fail("life", "%s: the light pool and the flame do not flicker in step" % l["fixture"])
	var breathing := 0
	for t in spec["things"]:
		if t["kind"] != "actor" or not things.has(t["name"]):
			continue
		var spr := (things[t["name"]] as Node).get_node_or_null("AnimatedSprite2D") as AnimatedSprite2D
		if spr == null or not spr.sprite_frames.has_animation(&"idle") or spr.sprite_frames.get_frame_count(&"idle") < 2:
			_fail("life", "%s does not breathe: its idle has fewer than 2 frames" % t["name"])
		elif not spr.is_playing():
			_fail("life", "%s is frozen: its animation is not playing" % t["name"])
		else:
			breathing += 1
	var patrols := []
	for t in spec["things"]:
		if t.has("patrol") and things.has(t["name"]):
			var node := things[t["name"]] as CharacterBody2D
			var moves: Array[int] = []
			for f in t["patrol"]["move_frames"]:
				moves.append(int(f))  # JSON numbers are floats
			patrols.append({"t": t, "node": node, "start": node.global_position, "far": 0.0, "side": 0.0,
				"slid": 0, "prev": node.global_position, "air": false, "moves": moves})
	var frames := 0
	for p in patrols:
		var pt: Dictionary = p.t["patrol"]
		frames = max(frames, int(ceil((float(pt["wait"]) + float(pt["distance"]) / float(pt["speed"]) * 2.5) * 60.0)) + 30)
	for i in frames:
		await physics_frame
		for p in patrols:
			var node: CharacterBody2D = p.node
			var pt: Dictionary = p.t["patrol"]
			var axis := Vector2(pt["axis"][0], pt["axis"][1]).normalized() * float(pt["dir"])
			var d: Vector2 = node.global_position - p.start
			p.far = maxf(p.far, d.dot(axis))
			p.side = maxf(p.side, absf(d.dot(axis.orthogonal())))
			var spr := node.get_node("AnimatedSprite2D") as AnimatedSprite2D
			var moving_frame: bool = spr.animation == StringName(pt["animation"]) and p.moves.has(spr.frame)
			if not moving_frame and node.global_position.distance_to(p.prev) > 0.01 and not p.air:
				p.slid += 1
				if not p.has("first_slide"):
					p["first_slide"] = "frame %d: %s -> %s on %s/%d" % [i, p.prev, node.global_position, spr.animation, spr.frame]
			p.air = moving_frame
			p.prev = node.global_position
			if spec["view"] == "side" and not node.is_on_floor():
				_fail("life", "%s leaves the floor while it patrols (frame %d)" % [node.name, i])
	for p in patrols:
		var pt: Dictionary = p.t["patrol"]
		var dist := float(pt["distance"])
		if p.far < dist - 2.0:
			_fail("life", "%s patrols only %.1f of its %d px" % [p.node.name, p.far, int(dist)])
		if p.far > dist + 2.0:
			_fail("life", "%s overshoots its patrol: %.1f px of %d" % [p.node.name, p.far, int(dist)])
		if p.side > 1.0 and spec["view"] != "side":
			_fail("life", "%s drifts %.1f px off its patrol line" % [p.node.name, p.side])
		if p.slid > 0:
			_fail("life", "%s slides on %d physics frames where its feet are on the ground (first at %s)" % [p.node.name, p.slid, p.get("first_slide", "?")])
	notes["life"] = "%d lights flicker with their flame, %d actors breathe, %d patrols (%s)" % [lit, breathing, patrols.size(),
		", ".join(patrols.map(func(p): return "%s %.0f px" % [p.node.name, p.far]))]
