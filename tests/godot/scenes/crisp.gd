extends Node2D
## For a DEFAULT project (linear filtering, no Mode 8 settings): the exported SpriteFrames and the
## plain atlas PNG, both under a 4x camera. The SpriteFrames must stay crisp; the PNG blurs.
func _ready() -> void:
	var a := AnimatedSprite2D.new()
	a.sprite_frames = load("res://deep/er/knight/knight.tres")
	a.animation = &"idle"
	a.position = Vector2(-24, 0)
	add_child(a)
	var b := Sprite2D.new()
	b.texture = load("res://deep/er/knight/knight_atlas.png")
	b.region_enabled = true
	b.region_rect = a.sprite_frames.get_frame_texture(&"idle", 0).region
	b.position = Vector2(24, 0)
	add_child(b)
	var cam := Camera2D.new()
	cam.zoom = Vector2(4, 4)
	add_child(cam)
