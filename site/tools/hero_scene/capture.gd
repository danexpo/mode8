extends Node
## Frame capture for the hero scene (autoload).
## User args, after `--`:   --shots=<name>:<frame>[,<name>:<frame>...]  [--out=<dir>]  [--scale=N]
## Saves the root viewport at the given process-frame numbers and quits after the last one.
## Run with `--fixed-fps 60` so frame N is always t = N/60 s. A real renderer is required:
## `--headless` uses the dummy renderer and saves nothing (capture.sh runs under Xvfb instead).
var out_dir := "res://captures"
var shots := {}
var last := 0
var frame := 0
var scale := 1


func _ready() -> void:
	process_mode = Node.PROCESS_MODE_ALWAYS
	for a in OS.get_cmdline_user_args():
		if a.begins_with("--out="):
			out_dir = a.substr(6)
		elif a.begins_with("--scale="):
			scale = int(a.substr(8))
		elif a.begins_with("--shots="):
			for s in a.substr(8).split(","):
				var kv := s.split(":")
				shots[int(kv[1])] = kv[0]
				last = max(last, int(kv[1]))
	if shots.is_empty():
		set_process(false)
		return
	DirAccess.make_dir_recursive_absolute(ProjectSettings.globalize_path(out_dir))
	print("CAPTURE driver=%s method=%s" % [RenderingServer.get_current_rendering_driver_name(),
		RenderingServer.get_current_rendering_method()])


func _process(_delta: float) -> void:
	frame += 1
	if not shots.has(frame):
		return
	var at := frame
	await RenderingServer.frame_post_draw
	var img := get_viewport().get_texture().get_image()
	if scale > 1:
		img.resize(img.get_width() * scale, img.get_height() * scale, Image.INTERPOLATE_NEAREST)
	var path := out_dir.path_join(str(shots[at]) + ".png")
	var err := img.save_png(path)
	print("CAPTURED %s frame=%d size=%dx%d err=%d" % [path, at, img.get_width(), img.get_height(), err])
	if at >= last:
		get_tree().quit(0 if err == OK else 1)
