extends CharacterBody2D
## Mode 8 actor script, written next to every scene `mode8 export --formats godot_scene` makes and
## shared by them. It is rewritten on each export: extend it instead of editing it
##     extends "res://path/to/mode8_actor.gd"
## or detach it from the scene root and use your own controller.
##
## * Plays `idle_animation` on start. play_animation(name) plays any animation; a one-shot animation
##   (loop off) emits `animation_done` when it ends and returns to idle.
## * `facing` (1 = right, -1 = left), or face(direction), mirrors the sprite with flip_h around the
##   feet pivot and mirrors the body shape and the hitbox with it.
## * Animations with a hitbox (attack, fire, ...) run through the AnimationPlayer, which switches the
##   Hitbox on exactly on their active frames.
## * `gravity` in px/s^2 (0 = off, e.g. 980 for a platformer) is applied with move_and_slide().

signal animation_done(anim: StringName)

@export var idle_animation: StringName = &"idle"
@export var gravity: float = 0.0
## Set when the art itself faces left (Mode 8 sprites face right unless drawn with facing=left).
@export var art_faces_left: bool = false
@export var facing: int = 1:
	set(value):
		facing = -1 if value < 0 else 1
		if is_node_ready():
			_apply_facing()

@onready var sprite: AnimatedSprite2D = $AnimatedSprite2D
@onready var anim_player: AnimationPlayer = get_node_or_null("AnimationPlayer")
@onready var emission: AnimatedSprite2D = get_node_or_null("AnimatedSprite2D/Emission")

var _pivot_x := 0.0
var _base_x := {}


func _ready() -> void:
	_pivot_x = -sprite.offset.x
	for path in ["CollisionShape2D", "Hitbox/CollisionShape2D"]:
		var node := get_node_or_null(path) as Node2D
		if node:
			_base_x[node] = node.position.x
	sprite.animation_finished.connect(_on_sprite_finished)
	sprite.frame_changed.connect(_sync_emission)
	sprite.animation_changed.connect(_sync_emission)
	if anim_player:
		anim_player.animation_finished.connect(_on_player_finished)
	if emission:
		emission.stop()
	_apply_facing()
	if not sprite.is_playing():
		play_animation(idle_animation)


## Turn towards `direction` (negative = left, positive = right, 0 keeps the current facing).
func face(direction: float) -> void:
	if direction != 0.0:
		facing = -1 if direction < 0.0 else 1


func play_animation(anim: StringName) -> void:
	if anim_player and anim_player.has_animation(anim):
		sprite.stop()
		anim_player.play(anim)
	elif sprite.sprite_frames and sprite.sprite_frames.has_animation(anim):
		if anim_player and anim_player.is_playing():
			anim_player.stop()
		sprite.play(anim)


func _physics_process(delta: float) -> void:
	if gravity != 0.0:
		if not is_on_floor():
			velocity.y += gravity * delta
		move_and_slide()


func _frame_width() -> float:
	if sprite.sprite_frames == null or not sprite.sprite_frames.has_animation(sprite.animation):
		return 0.0
	var tex := sprite.sprite_frames.get_frame_texture(sprite.animation, sprite.frame)
	return float(tex.get_width()) if tex else 0.0


func _apply_facing() -> void:
	var mirrored := (facing < 0) != art_faces_left
	sprite.flip_h = mirrored
	sprite.offset.x = (_pivot_x - _frame_width()) if mirrored else -_pivot_x
	for node in _base_x:
		node.position.x = -_base_x[node] if mirrored else _base_x[node]
	_sync_emission()


func _sync_emission() -> void:
	if emission == null:
		return
	if emission.animation != sprite.animation:
		emission.animation = sprite.animation
	emission.frame = sprite.frame
	emission.flip_h = sprite.flip_h
	emission.offset = sprite.offset


func _on_sprite_finished() -> void:
	var anim := sprite.animation
	if anim != idle_animation and not sprite.sprite_frames.get_animation_loop(anim):
		animation_done.emit(anim)
		play_animation(idle_animation)


func _on_player_finished(anim: StringName) -> void:
	if anim == &"RESET":
		return
	animation_done.emit(anim)
	play_animation(idle_animation)
