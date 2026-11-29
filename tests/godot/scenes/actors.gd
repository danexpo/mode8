extends Node2D
## Mode 8 Godot harness (tests/test_godot_v11.py): four instances of the exported knight.tscn dropped
## on a floor with gravity. 0 idles, 1 faces left, 2 walks, 3 attacks at frame 60 (hitbox frames are
## recorded). A torch (sconce.tscn, emission overlay) hangs on the back wall. mode8_report() returns
## what the test asserts.
var knights: Array = []
var hit_frames: Array = []
var anims_seen := {}
var t := 0

func _ready() -> void:
	var wall := ColorRect.new()
	wall.position = Vector2(0, 0)
	wall.size = Vector2(320, 150)
	wall.color = Color(0.13, 0.12, 0.18)
	add_child(wall)
	var floor_body := StaticBody2D.new()
	var shape := CollisionShape2D.new()
	var rect := RectangleShape2D.new()
	rect.size = Vector2(320, 30)
	shape.shape = rect
	shape.position = Vector2(160, 165)
	floor_body.add_child(shape)
	add_child(floor_body)
	var floor_vis := ColorRect.new()
	floor_vis.position = Vector2(0, 150)
	floor_vis.size = Vector2(320, 30)
	floor_vis.color = Color(0.3, 0.27, 0.36)
	add_child(floor_vis)
	var torch: Node2D = load("res://assets/props/sconce/sconce.tscn").instantiate()
	torch.position = Vector2(160, 110)
	add_child(torch)
	var scene: PackedScene = load("res://assets/chars/knight/knight.tscn")
	for i in 4:
		var k = scene.instantiate()
		k.position = Vector2(40 + i * 80, 100 + i * 7)
		k.gravity = 980.0
		add_child(k)
		knights.append(k)
	knights[1].facing = -1
	knights[2].play_animation(&"walk")
	knights[3].animation_done.connect(func(a): anims_seen[String(a)] = t)

func _physics_process(_delta: float) -> void:
	t += 1
	if t == 60:
		knights[3].play_animation(&"attack")
	var hb: CollisionShape2D = knights[3].get_node("Hitbox/CollisionShape2D")
	if not hb.disabled:
		hit_frames.append(t)

func mode8_report() -> Dictionary:
	return {
		"on_floor": knights.map(func(k): return k.is_on_floor()),
		"y": knights.map(func(k): return k.position.y),
		"x": knights.map(func(k): return k.position.x),
		"anim": knights.map(func(k): return String(k.get_node("AnimatedSprite2D").animation)),
		"playing": knights.map(func(k): return k.get_node("AnimatedSprite2D").is_playing()),
		"flip": knights.map(func(k): return k.get_node("AnimatedSprite2D").flip_h),
		"body_x": knights.map(func(k): return k.get_node("CollisionShape2D").position.x),
		"hit_frames": hit_frames,
		"done": anims_seen,
	}
