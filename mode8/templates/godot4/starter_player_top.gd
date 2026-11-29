extends "res://art/hero/mode8_actor.gd"
## Mode 8 starter: top-down / isometric hero controller (MIT, like every script in mode8/templates/godot4).
##
## Arrows or WASD walk in eight directions, J or X attack. The actions are added to the Input Map at
## start only when the project does not define them, so Project Settings > Input Map can rebind them.
## Animations come from the exported SpriteFrames: idle, walk and attack, when present.

@export var speed := 90.0

const KEYS := {
	"move_left": [KEY_A, KEY_LEFT],
	"move_right": [KEY_D, KEY_RIGHT],
	"move_up": [KEY_W, KEY_UP],
	"move_down": [KEY_S, KEY_DOWN],
	"attack": [KEY_J, KEY_X],
}

var _busy := false  # a one-shot animation (attack) is playing


func _ready() -> void:
	super()
	motion_mode = CharacterBody2D.MOTION_MODE_FLOATING
	for action in KEYS:
		if not InputMap.has_action(action):
			InputMap.add_action(action)
			for key in KEYS[action]:
				var ev := InputEventKey.new()
				ev.physical_keycode = key
				InputMap.action_add_event(action, ev)
	animation_done.connect(func(_anim): _busy = false)


func _has(anim: StringName) -> bool:
	return sprite.sprite_frames != null and sprite.sprite_frames.has_animation(anim)


func _physics_process(_delta: float) -> void:
	var dir := Input.get_vector("move_left", "move_right", "move_up", "move_down")
	velocity = dir * speed
	face(dir.x)
	move_and_slide()
	if Input.is_action_just_pressed("attack") and _has(&"attack") and not _busy:
		_busy = true
		play_animation(&"attack")
	elif not _busy:
		var want := &"walk" if dir != Vector2.ZERO and _has(&"walk") else idle_animation
		if sprite.animation != want or not sprite.is_playing():
			play_animation(want)
