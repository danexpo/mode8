extends Node2D
## Directional light response: the unlit SpriteFrames (left) and the lit ones (right) under the same
## PointLight2D offset, in a dark room. Run with -- --right to put the lights on the right.
func _radial(size: int) -> GradientTexture2D:
	var g := Gradient.new()
	g.set_color(0, Color(1, 1, 1, 1))
	g.set_color(1, Color(0, 0, 0, 0))
	var gt := GradientTexture2D.new()
	gt.gradient = g
	gt.fill = GradientTexture2D.FILL_RADIAL
	gt.fill_from = Vector2(0.5, 0.5)
	gt.fill_to = Vector2(1.0, 0.5)
	gt.width = size
	gt.height = size
	return gt

func _ready() -> void:
	var cm := CanvasModulate.new()
	cm.color = Color(0.22, 0.22, 0.3)
	add_child(cm)
	var side := 1.0 if "--right" in OS.get_cmdline_user_args() else -1.0
	var frames := ["res://assets/chars/knight/knight.tres", "res://assets/chars/knight/knight_lit_frames.tres"]
	for i in 2:
		var s := AnimatedSprite2D.new()
		s.sprite_frames = load(frames[i])
		s.animation = &"idle"
		s.centered = false
		s.offset = Vector2(-17, -36)
		s.position = Vector2(100 + i * 120, 120)
		s.light_mask = 1 << i
		add_child(s)
		var l := PointLight2D.new()
		l.texture = _radial(256)
		l.position = s.position + Vector2(side * 28, -27)
		l.color = Color(1.0, 0.9, 0.75)
		l.energy = 2.2
		l.height = 18.0
		l.range_item_cull_mask = 1 << i
		add_child(l)
