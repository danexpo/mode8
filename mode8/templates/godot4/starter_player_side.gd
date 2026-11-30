extends "res://art/hero/mode8_actor.gd"
## Mode 8 starter: side-view hero controller (MIT, like every script in mode8/templates/godot4).
##
## Arrows or A/D walk, Space/W/Up jump, J or X attack. The actions are added to the Input Map at start
## only when the project does not define them, so Project Settings > Input Map can rebind them.
## Animations come from the exported SpriteFrames: idle, walk, jump and attack, when present.
## Walking into a step no taller than `step_height` climbs it (the stair tiles are 16 px steps).

@export var speed := 120.0
@export var jump_velocity := -460.0  # clears a 3-tile shelf (96 px) with room to spare
@export var step_height := 22.0

const KEYS := {
	"move_left": [KEY_A, KEY_LEFT],
	"move_right": [KEY_D, KEY_RIGHT],
	"jump": [KEY_SPACE, KEY_W, KEY_UP],
	"attack": [KEY_J, KEY_X],
}

var _busy := false  # a one-shot animation (attack) is playing


func _ready() -> void:
	super()
	floor_snap_length = step_height + 2.0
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


func _physics_process(delta: float) -> void:
	var dir := Input.get_axis("move_left", "move_right")
	if not is_on_floor():
		velocity.y += gravity * delta
	elif Input.is_action_just_pressed("jump"):
		velocity.y = jump_velocity
	velocity.x = dir * speed
	face(dir)
	if dir != 0.0 and is_on_floor():
		_step_up(dir)
	move_and_slide()
	if Input.is_action_just_pressed("attack") and _has(&"attack") and not _busy:
		_busy = true
		play_animation(&"attack")
	elif not _busy:
		var want := idle_animation
		if not is_on_floor() and _has(&"jump"):
			want = &"jump"
		elif dir != 0.0 and _has(&"walk"):
			want = &"walk"
		if sprite.animation != want or not sprite.is_playing():
			play_animation(want)


## Climb a step in front of the feet: blocked ahead, free above and free ahead once raised.
func _step_up(dir: float) -> void:
	var ahead := Vector2(dir * 2.0, 0.0)
	if not test_move(global_transform, ahead):
		return
	var up := Vector2(0.0, -step_height)
	if test_move(global_transform, up):
		return
	if test_move(global_transform.translated(up), ahead):
		return
	global_position += up + ahead  # move_and_slide's floor snap puts the feet back on the step
