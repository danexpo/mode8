extends "res://art/slime/mode8_actor.gd"
## Mode 8 starter: an enemy on patrol (MIT, like every script in mode8/templates/godot4).
##
## It waits `wait` seconds in its idle animation, then travels `distance` px along `axis` (screen
## pixels; `facing` picks the way out) playing `move_animation`, turns round, waits again and comes
## back, forever. It moves only while the animation shows one of `move_frames` (a slime's hop moves
## while it is in the air, so its feet never slide on the ground); an empty list moves on every frame.
## With `gravity` set (side view) it falls and stays on the floor like any CharacterBody2D.

@export var axis := Vector2(1, 0)
@export var distance := 64.0
@export var speed := 32.0
@export var wait := 1.0
@export var move_animation: StringName = &"walk"
@export var move_frames: PackedInt32Array = PackedInt32Array()

var _dir := 1.0
var _waited := 0.0
var _travelled := 0.0
var _moving := false


func _ready() -> void:
	super()
	_dir = -1.0 if facing < 0 else 1.0
	if gravity == 0.0:
		motion_mode = CharacterBody2D.MOTION_MODE_FLOATING


func _loops(anim: StringName) -> bool:
	return sprite.sprite_frames != null and sprite.sprite_frames.has_animation(anim) \
		and sprite.sprite_frames.get_animation_loop(anim)


func _physics_process(delta: float) -> void:
	var step := Vector2.ZERO
	if not _moving:
		_waited += delta
		if _waited >= wait and sprite.sprite_frames and sprite.sprite_frames.has_animation(move_animation):
			_moving = true
			_travelled = 0.0
			play_animation(move_animation)
	elif sprite.animation == move_animation and (move_frames.is_empty() or move_frames.has(sprite.frame)):
		var d := minf(speed * delta, distance - _travelled)
		step = axis.normalized() * _dir * d
		_travelled += d
	if _moving and _travelled >= distance - 0.001 and _loops(move_animation):
		_turn()
		play_animation(idle_animation)
	velocity.x = step.x / maxf(delta, 0.000001)
	if gravity != 0.0:
		if not is_on_floor():
			velocity.y += gravity * delta
	else:
		velocity.y = step.y / maxf(delta, 0.000001)
	move_and_slide()


## A one-shot move (a hop) ended: hop again, or turn round once the distance is covered and go back
## to idle. (Overrides mode8_actor.gd, which would always return to idle.)
func _on_sprite_finished() -> void:
	if not (_moving and sprite.animation == move_animation):
		super()
		return
	if _travelled >= distance - 0.001:
		_turn()
		play_animation(idle_animation)
	else:
		sprite.frame = 0
		sprite.play(move_animation)


func _turn() -> void:
	_moving = false
	_waited = 0.0
	_dir = -_dir
	face(_dir * (signf(axis.x) if axis.x != 0.0 else 1.0))
