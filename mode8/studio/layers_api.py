"""Studio layer-stack HTTP API: layer CRUD, per-layer pixels, atomic wrap-shift and layered exports.

Every handler here is a thin, validated wrapper over the journaled layer API of
:class:`~mode8.project.Mode8Project` (``add_layer``, ``save_layer``, ``set_layer_props``,
``reorder_layers``, ``delete_layer``, ``duplicate_layer``, ``merge_layer_down``,
``flatten_asset_layers``, ``wrap_shift``), so every Studio layer edit is one undoable journal
entry shared with the CLI / MCP server.

Routes (mounted by :func:`mode8.studio.app.create_app`, all behind the Studio session token):

* ``GET    /api/assets/{name}/layers``                         -> stack (or ``null``) + master sha
* ``POST   /api/assets/{name}/layers``                         -> add (auto-inits a flat asset)
* ``PATCH  /api/assets/{name}/layers/{layer_id}``              -> rename / visible / opacity
* ``DELETE /api/assets/{name}/layers/{layer_id}``              -> delete (never the last layer)
* ``POST   /api/assets/{name}/layers/order``                   -> reorder (bottom -> top ids)
* ``POST   /api/assets/{name}/layers/{layer_id}/duplicate``    -> copy just above itself
* ``POST   /api/assets/{name}/layers/{layer_id}/merge-down``   -> merge into the layer below
* ``POST   /api/assets/{name}/layers/flatten``                 -> drop the stack, keep master
* ``POST   /api/assets/{name}/wrap-shift``                     -> toroidal shift, one entry
* ``GET/PUT /api/assets/{name}/pixels/layer:{layer_id}``       -> raw RGBA of one layer

Error mapping (applied by the Studio endpoint wrapper): stale ``expected_sha256`` /
``expected_layer_sha256`` -> 409, unknown asset / layer id -> 404, any other invalid
request (bad opacity, too many layers, deleting the last layer, merging the bottom layer,
bad order) -> 400.
"""
from __future__ import annotations

import contextlib
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterator

from PIL import Image

from ..project import LayeredAssetError, _validate_actor, sha256_file

if TYPE_CHECKING:  # pragma: no cover
    from .app import Studio

# Layer ids addressable from the Studio (URL path segments and ``layer:<id>`` pixel kinds).
LAYER_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
ON_LAYERS_CHOICES = ("error", "flatten")


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------

def validate_layer_id(value: Any, what: str = "layer id") -> str:
    """A Studio-addressable layer id: 1-64 of ``[A-Za-z0-9_-]`` (no dots, slashes or traversal)."""
    if not isinstance(value, str) or LAYER_ID_RE.fullmatch(value) is None:
        raise ValueError(f"invalid {what} {value!r}: use 1-64 letters, digits, '_' or '-'")
    return value


def on_layers_arg(body: dict) -> str:
    """The ``on_layers`` policy of a flat-master write: ``"error"`` (default) or ``"flatten"``."""
    value = body.get("on_layers")
    if value is None or value == "":
        return "error"
    if value not in ON_LAYERS_CHOICES:
        raise ValueError(f"on_layers must be one of {list(ON_LAYERS_CHOICES)}, got {value!r}")
    return value


def layered_payload(exc: LayeredAssetError) -> dict:
    """The HTTP 409 body for a flat write refused on a layered asset."""
    return {"ok": False, "error": str(exc), "layered": True, "layer_count": exc.layer_count}


def _actor(body: dict) -> str:
    return _validate_actor(body.get("actor") or "human")


def _int_or_none(value: Any, what: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{what} must be an integer, got {value!r}")
    return value


def _bool_or_none(value: Any, what: str) -> bool | None:
    if value is None:
        return None
    if not isinstance(value, bool):
        raise ValueError(f"{what} must be true or false, got {value!r}")
    return value


@contextlib.contextmanager
def _layer_errors(layer_id: str | None = None) -> Iterator[None]:
    """Turn the project's "unknown layer" ``ValueError`` into ``FileNotFoundError`` (HTTP 404)."""
    try:
        yield
    except LayeredAssetError:
        raise
    except ValueError as exc:
        msg = str(exc)
        if msg.startswith("unknown layer id") or (layer_id is not None and msg.endswith("has no layers")):
            raise FileNotFoundError(msg) from None
        raise


def _stack_index(studio: "Studio", name: str, layer_id: str) -> int:
    layers = studio.project.get_layers(name)
    for i, layer in enumerate(layers or []):
        if layer["id"] == layer_id:
            return i
    raise FileNotFoundError(f"unknown layer id {layer_id!r} on asset {name!r}")


# ---------------------------------------------------------------------------
# Responses + events
# ---------------------------------------------------------------------------

def _undo_state(studio: "Studio", name: str) -> dict:
    p = studio.project
    return {"can_undo": p.can_undo(name), "can_redo": p.can_redo(name), "stale": p.is_frames_stale(name)}


def _broadcast(studio: "Studio", name: str, op: str, res: dict, actor: str) -> None:
    """Tell connected Studio tabs the asset changed (same shape as the file watcher's event)."""
    paths = [f"assets/{name}/master.png", f"assets/{name}/layers/layers.json"]
    paths += [f"assets/{name}/layers/{l['file']}" for l in (res.get("layers") or []) if l.get("file")]
    for extra in res.get("shifted") or ():
        rel = f"assets/{name}/{extra}"
        if rel not in paths:
            paths.append(rel)
    studio._schedule_broadcast({
        "type": "file_changed", "paths": paths, "asset": name, "op": op, "actor": actor,
        "sha256": res.get("sha256"), "layers_changed": True, "source": "studio",
    })


def _mutation(studio: "Studio", name: str, op: str, res: dict, actor: str, *,
              with_layer_id: bool = False) -> dict:
    out = {
        "ok": True,
        "layers": res.get("layers"),
        "sha256": res.get("sha256"),
        "previous_sha256": res.get("previous_sha256"),
        "entry_id": res.get("entry_id"),
        **_undo_state(studio, name),
        "lint": studio.lint_master(name),
    }
    if with_layer_id:
        out["layer_id"] = res.get("layer_id")
    _broadcast(studio, name, op, res, actor)
    return out


# ---------------------------------------------------------------------------
# Layer stack CRUD
# ---------------------------------------------------------------------------

def list_layers(studio: "Studio", name: str) -> dict:
    p = studio.project
    with p._locked():
        d = p._require_asset(name)
        layers = p.get_layers(name)
        return {"ok": True, "layers": layers, "master_sha256": sha256_file(d / "master.png")}


def add_layer(studio: "Studio", name: str, body: dict) -> dict:
    from .app import _decode_rgba

    p = studio.project
    actor = _actor(body)
    layer_name = body.get("name")
    layer_id = body.get("layer_id")
    if layer_id is not None:
        validate_layer_id(layer_id)
    index = _int_or_none(body.get("index"), "index")
    above, below = body.get("above"), body.get("below")
    if above is not None and below is not None:
        raise ValueError("give at most one of 'above' and 'below'")
    visible = _bool_or_none(body.get("visible"), "visible")
    opacity = body.get("opacity", 255)
    image = _decode_rgba(body) if body.get("rgba_b64") is not None else None
    with p._locked():
        p._require_asset(name)
        if above is not None:
            index = _stack_index(studio, name, validate_layer_id(above, "'above' layer id")) + 1
        elif below is not None:
            index = _stack_index(studio, name, validate_layer_id(below, "'below' layer id"))
        res = p.add_layer(name, image=image, layer_name=layer_name, layer_id=layer_id, index=index,
                          visible=True if visible is None else visible, opacity=opacity,
                          expected_sha256=body.get("expected_sha256"), actor=actor)
    out = _mutation(studio, name, "layer_add", res, actor, with_layer_id=True)
    out["index"] = res.get("index")
    return out


def patch_layer(studio: "Studio", name: str, layer_id: str, body: dict) -> dict:
    validate_layer_id(layer_id)
    actor = _actor(body)
    visible = _bool_or_none(body.get("visible"), "visible")
    with _layer_errors(layer_id):
        res = studio.project.set_layer_props(
            name, layer_id, layer_name=body.get("name"), visible=visible, opacity=body.get("opacity"),
            expected_sha256=body.get("expected_sha256"), actor=actor)
    return _mutation(studio, name, "layer_props", res, actor, with_layer_id=True)


def delete_layer(studio: "Studio", name: str, layer_id: str, body: dict) -> dict:
    validate_layer_id(layer_id)
    actor = _actor(body)
    with _layer_errors(layer_id):
        res = studio.project.delete_layer(name, layer_id, expected_sha256=body.get("expected_sha256"), actor=actor)
    return _mutation(studio, name, "layer_delete", res, actor)


def reorder_layers(studio: "Studio", name: str, body: dict) -> dict:
    actor = _actor(body)
    order = body.get("order")
    if not isinstance(order, list) or not all(isinstance(x, str) for x in order):
        raise ValueError("body needs 'order': a list of layer ids (bottom -> top)")
    with _layer_errors():
        res = studio.project.reorder_layers(name, order, expected_sha256=body.get("expected_sha256"), actor=actor)
    return _mutation(studio, name, "layer_reorder", res, actor)


def duplicate_layer(studio: "Studio", name: str, layer_id: str, body: dict) -> dict:
    validate_layer_id(layer_id)
    actor = _actor(body)
    with _layer_errors(layer_id):
        res = studio.project.duplicate_layer(name, layer_id, expected_sha256=body.get("expected_sha256"),
                                             actor=actor)
    return _mutation(studio, name, "layer_duplicate", res, actor, with_layer_id=True)


def merge_layer_down(studio: "Studio", name: str, layer_id: str, body: dict) -> dict:
    validate_layer_id(layer_id)
    actor = _actor(body)
    with _layer_errors(layer_id):
        res = studio.project.merge_layer_down(name, layer_id, expected_sha256=body.get("expected_sha256"),
                                              actor=actor)
    out = _mutation(studio, name, "layer_merge", res, actor, with_layer_id=True)
    out["merged"] = res.get("merged")
    return out


def flatten_layers(studio: "Studio", name: str, body: dict) -> dict:
    actor = _actor(body)
    with _layer_errors():
        res = studio.project.flatten_asset_layers(name, expected_sha256=body.get("expected_sha256"), actor=actor)
    out = _mutation(studio, name, "layers_flatten", res, actor)
    out["layers"] = None
    out["layers_dropped"] = res.get("layers_dropped")
    return out


# ---------------------------------------------------------------------------
# Per-layer pixels
# ---------------------------------------------------------------------------

def layer_entry(studio: "Studio", name: str, layer_id: str) -> tuple[dict, Path]:
    """``(stack entry, confined PNG path)`` of ``layer_id``; 404 if the asset has no such layer."""
    p = studio.project
    validate_layer_id(layer_id)
    with p._locked():
        p._require_asset(name)
        stack = p._read_stack(name)[0]
        if stack is None:
            raise FileNotFoundError(f"asset {name!r} has no layers")
        for layer in stack:
            if layer["id"] == layer_id:
                return layer, p.resolve_path(p._layers_rel(name, layer["file"]))
    raise FileNotFoundError(f"unknown layer id {layer_id!r} on asset {name!r}")


def get_layer_pixels(studio: "Studio", name: str, layer_id: str) -> dict:
    from .app import _b64e

    p = studio.project
    with p._locked():
        layer, path = layer_entry(studio, name, layer_id)
        if not path.is_file():
            raise FileNotFoundError(f"layer {layer_id!r} of asset {name!r} is missing its image")
        with Image.open(path) as src:
            im = src.convert("RGBA")
        master_sha = sha256_file(p.asset_dir(name) / "master.png")
        layer_sha = sha256_file(path)
    return {"kind": f"layer:{layer_id}", "exists": True, "layer_id": layer_id,
            "layer": {k: layer[k] for k in ("id", "name", "visible", "opacity")},
            "width": im.width, "height": im.height, "rgba_b64": _b64e(im.tobytes()),
            "sha256": layer_sha, "layer_sha256": layer_sha, "master_sha256": master_sha}


def put_layer_pixels(studio: "Studio", name: str, layer_id: str, body: dict) -> dict:
    from .app import _bool, _decode_rgba

    validate_layer_id(layer_id)
    actor = _actor(body)
    im = _decode_rgba(body)
    with _layer_errors(layer_id):
        res = studio.project.save_layer(
            name, layer_id, im, expected_layer_sha256=body.get("expected_layer_sha256"),
            update_pins=_bool(body.get("update_pins"), False), expected_sha256=body.get("expected_sha256"),
            actor=actor, op="studio_layer_edit")
    layer_sha = res.get("layer_sha256")
    out = {
        "ok": True,
        "layer_id": layer_id,
        "sha256": layer_sha,
        "layer_sha256": layer_sha,
        "master_sha256": res.get("sha256"),
        "previous_sha256": res.get("previous_sha256"),
        "layers": res.get("layers"),
        "entry_id": res.get("entry_id"),
        "pins_changed": res.get("pins_changed", 0),
        **_undo_state(studio, name),
        "lint": studio.lint_master(name),
    }
    _broadcast(studio, name, "studio_layer_edit", res, actor)
    return out


# ---------------------------------------------------------------------------
# Atomic wrap-shift
# ---------------------------------------------------------------------------

def wrap_shift(studio: "Studio", name: str, body: dict) -> dict:
    p = studio.project
    actor = _actor(body)
    dx = _int_or_none(body.get("dx", 0), "dx")
    dy = _int_or_none(body.get("dy", 0), "dy")
    res = p.wrap_shift(name, dx or 0, dy or 0, expected_sha256=body.get("expected_sha256"), actor=actor)
    noop = bool(res.get("noop"))
    d = p.asset_dir(name)
    layers = p.get_layers(name) if noop else res.get("layers")
    out = {
        "ok": True,
        "noop": noop,
        "sha256": res.get("sha256"),
        "master_sha256": res.get("sha256"),
        "previous_sha256": res.get("previous_sha256"),
        "pins_sha256": res["pins_sha256"] if "pins_sha256" in res else sha256_file(d / "pins.png"),
        "layers": layers,
        "dx": res.get("dx", 0),
        "dy": res.get("dy", 0),
        "shifted": res.get("shifted") or [],
        "entry_id": res.get("entry_id"),
        **_undo_state(studio, name),
        "lint": studio.lint_master(name),
    }
    if not noop:
        _broadcast(studio, name, "wrap_shift", {**res, "layers": layers}, actor)
    return out


# ---------------------------------------------------------------------------
# Layered Aseprite export
# ---------------------------------------------------------------------------

def export_layered_aseprite(studio: "Studio", name: str, out_dir: Path,
                            palette: list[tuple[int, int, int]] | None) -> tuple[Path, dict] | None:
    """Write ``<out_dir>/<name>_layers.aseprite`` (one Aseprite layer per stack entry), or ``None``."""
    from ..aseprite import write_aseprite_layers

    p = studio.project
    with p._locked():
        p._require_asset(name)
        stack = p._read_stack(name)[0]
        if stack is None:
            return None
        images = p._load_layer_images(name, stack)
    path = out_dir / f"{name}_layers.aseprite"
    rep = write_aseprite_layers(str(path), stack, images, palette=palette)
    return path, rep


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

def _opts(req, body: dict) -> dict:
    """Body, with ``expected_sha256`` / ``actor`` also accepted as query params (DELETE)."""
    out = dict(body)
    for key in ("expected_sha256", "actor"):
        if out.get(key) is None and req.query_params.get(key):
            out[key] = req.query_params.get(key)
    return out


def routes(endpoint: Callable[..., Any], name_of: Callable[[Any], str], prefix: str = "/api/assets/{name}") -> list:
    """Starlette routes for the layer API; ``endpoint`` wraps a sync ``fn(studio, request, body)``."""
    from starlette.routing import Route

    def layers_get(s, req, body):
        return list_layers(s, name_of(req))

    def layers_add(s, req, body):
        return add_layer(s, name_of(req), body)

    def layers_patch(s, req, body):
        return patch_layer(s, name_of(req), req.path_params["layer_id"], body)

    def layers_delete(s, req, body):
        return delete_layer(s, name_of(req), req.path_params["layer_id"], _opts(req, body))

    def layers_order(s, req, body):
        return reorder_layers(s, name_of(req), body)

    def layers_duplicate(s, req, body):
        return duplicate_layer(s, name_of(req), req.path_params["layer_id"], body)

    def layers_merge_down(s, req, body):
        return merge_layer_down(s, name_of(req), req.path_params["layer_id"], body)

    def layers_flatten(s, req, body):
        return flatten_layers(s, name_of(req), body)

    def asset_wrap_shift(s, req, body):
        return wrap_shift(s, name_of(req), body)

    L = prefix + "/layers"
    return [
        Route(L, endpoint(layers_get), methods=["GET"]),
        Route(L, endpoint(layers_add), methods=["POST"]),
        Route(L + "/order", endpoint(layers_order), methods=["POST"]),
        Route(L + "/flatten", endpoint(layers_flatten), methods=["POST"]),
        Route(L + "/{layer_id}", endpoint(layers_patch), methods=["PATCH"]),
        Route(L + "/{layer_id}", endpoint(layers_delete), methods=["DELETE"]),
        Route(L + "/{layer_id}/duplicate", endpoint(layers_duplicate), methods=["POST"]),
        Route(L + "/{layer_id}/merge-down", endpoint(layers_merge_down), methods=["POST"]),
        Route(prefix + "/wrap-shift", endpoint(asset_wrap_shift), methods=["POST"]),
    ]
