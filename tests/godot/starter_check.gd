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
	for rule in ["S1 support", "S1 fixtures", "S2 overlap", "S2 stairs", "S3 depth", "S4 grid", "walk"]:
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
	_check_overlap(things)
	_check_stairs()
	_check_depth_and_grid(things)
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
