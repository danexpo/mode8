extends Node2D
## Palette-swap shader against the baked recolor, at 2x: row 0 plain, row 1 with modulate.
## Columns: baked PNG | shader, nearest filter | shader, linear filter.
func _spr(tex: String, pos: Vector2, mat: String, filter: int, mod: Color) -> void:
	var s := Sprite2D.new()
	s.texture = load(tex)
	s.centered = false
	s.position = pos
	s.scale = Vector2(2, 2)
	s.texture_filter = filter
	s.modulate = mod
	if mat != "":
		var m: ShaderMaterial = load(mat).duplicate()
		m.set_shader_parameter("variant_index", 1)
		s.material = m
	add_child(s)

func _ready() -> void:
	var baked := "res://assets/swap/knight_idle.png"
	var src := "res://assets/swap/src/knight_idle.png"
	var mat := "res://assets/swap/knight_palette_swap.tres"
	for row in 2:
		var mod := Color(1, 1, 1) if row == 0 else Color(1.0, 0.55, 0.55)
		var y := 8 + row * 88
		_spr(baked, Vector2(8, y), "", CanvasItem.TEXTURE_FILTER_NEAREST, mod)
		_spr(src, Vector2(88, y), mat, CanvasItem.TEXTURE_FILTER_NEAREST, mod)
		_spr(src, Vector2(168, y), mat, CanvasItem.TEXTURE_FILTER_LINEAR, mod)
