"""Unity engine writer (experimental): a `TextureImporter` `.meta` that slices the atlas, plus
AnimationClips and an AnimatorController that play it.

Writes `<name>_atlas.png.meta` beside `<name>_atlas.png`. Dropping both files into a Unity
project (2021 LTS, 2022 LTS or Unity 6) imports the atlas as a pixel-art *Sprite (2D and UI)*
texture in *Multiple* mode: point filtering, no mipmaps, uncompressed, alpha-as-transparency and
one named sprite per frame. Every animation also becomes `<name>_<anim>.anim`, an `AnimationClip`
that keys a `SpriteRenderer`'s sprite at each frame's start (per-frame ticks honored, the last
sprite keyed again at the clip's end so it holds its full time, loop flag from the animation), and
`<name>.controller` holds one state per clip with `idle` as the default: add an `Animator` with it
to a GameObject that has a `SpriteRenderer` and it plays; `Animator.Play("walk")` switches. Clip and
controller `.meta` files carry deterministic guids, so re-exporting keeps references.

Unity's texture space has a bottom-left origin, so each sprite rect is Y-flipped
(``y = atlas_h - (y_top + h)``) and the shared feet pivot is converted to a normalized,
bottom-left custom pivot (``alignment: 9``), clamped into each frame (frames are top-left aligned
like the Godot export -- see `ExportContext`). The asset `guid`, every sprite `internalID` and
`spriteID` are derived from sha256 hashes of the export name and frame names, so re-exporting
keeps Unity references (animations, prefabs) stable. Two projects exporting the same name into one
Unity project would collide, so ``options["guid_namespace"]`` (any string, e.g. the project name)
is mixed into every hash when given; without it the ids are unchanged.

Options: ``pixels_per_unit`` (int, 1..`MAX_PIXELS_PER_UNIT`, default 16; see
`validate_pixels_per_unit`) and ``guid_namespace`` (str or None).

Names are emitted as plain YAML scalars when unambiguous, otherwise as double-quoted scalars that
keep printable Unicode (emoji included) as UTF-8 and escape everything else, so the file is valid
YAML 1.1. The layout is marked experimental because the importer schema varies slightly between
Unity versions.
"""
from __future__ import annotations

import hashlib
import os
import re

from ..errors import InputError
from .. import _fsio
from . import ExportContext, clamped_frames, context_animations, frame_anchor

SPRITE_CLASS_ID = 213  # Unity's class id for `Sprite`, used by `internalIDToNameTable`.
DEFAULT_PIXELS_PER_UNIT = 16
MAX_PIXELS_PER_UNIT = 4096
_PLAIN = re.compile(r"[A-Za-z_][A-Za-z0-9_.\-]*\Z")
_YAML_RESERVED = {"true", "false", "yes", "no", "on", "off", "null", "y", "n"}
_YAML_NAMED_ESCAPES = {"\0": "\\0", "\a": "\\a", "\b": "\\b", "\t": "\\t", "\n": "\\n", "\v": "\\v",
                       "\f": "\\f", "\r": "\\r", "\x1b": "\\e", '"': '\\"', "\\": "\\\\",
                       "\x85": "\\N", "\u2028": "\\L", "\u2029": "\\P"}


def validate_pixels_per_unit(value) -> int:
    """Return `value` as Unity's `spritePixelsToUnits`: an int in 1..`MAX_PIXELS_PER_UNIT`.

    Raises `ValueError` for anything else (bools, floats and strings included).
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise InputError(f"pixels_per_unit must be an integer, got {type(value).__name__}", param="pixels_per_unit")
    if not 1 <= value <= MAX_PIXELS_PER_UNIT:
        raise InputError(f"pixels_per_unit must be between 1 and {MAX_PIXELS_PER_UNIT}, got {value}",
                         param="pixels_per_unit")
    return int(value)


def _validate_namespace(value) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise InputError(f"guid_namespace must be a string, got {type(value).__name__}", param="guid_namespace")
    return value or None


def _ns(namespace: str | None) -> str:
    # Length-prefixed so namespace/name boundaries cannot be shifted to forge a collision.
    return f"ns{len(namespace)}={namespace}:" if namespace else ""


def guid_for(name: str, atlas_basename: str, namespace: str | None = None) -> str:
    """The deterministic 32-hex asset guid for atlas `atlas_basename` of export `name`."""
    key = f"mode8:unity:guid:{_ns(namespace)}{name}:{atlas_basename}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


def internal_id_for(name: str, frame: str, salt: int = 0, namespace: str | None = None) -> int:
    """A deterministic, non-zero signed 64-bit sprite `internalID` for `frame` of export `name`."""
    key = f"mode8:unity:internalID:{_ns(namespace)}{name}:{frame}" + (f":{salt}" if salt else "")
    value = int.from_bytes(hashlib.sha256(key.encode("utf-8")).digest()[:8], "big", signed=True)
    return value or 1


def sprite_id_for(name: str, frame: str, namespace: str | None = None) -> str:
    key = f"mode8:unity:spriteID:{_ns(namespace)}{name}:{frame}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


def _yaml_printable(ch: str) -> bool:
    """YAML 1.1 `c-printable` minus the line breaks (TAB/LF/CR, NEL, U+2028/U+2029 are escaped)."""
    o = ord(ch)
    return ((0x20 <= o <= 0x7E or 0xA0 <= o <= 0xD7FF or 0xE000 <= o <= 0xFFFD or 0x10000 <= o <= 0x10FFFF)
            and o not in (0x2028, 0x2029))


def yaml_scalar(value: str) -> str:
    """`value` as a YAML scalar: plain when unambiguous, otherwise a double-quoted string.

    Printable characters (non-ASCII included, e.g. emoji) are kept verbatim -- the file is UTF-8 --
    and everything else uses YAML escapes (``\\n``, ``\\xNN``, ``\\uXXXX``), so the output never
    contains UTF-16 surrogate escapes and round-trips through any YAML 1.1 parser.
    """
    s = str(value)
    if _PLAIN.match(s) and s.lower() not in _YAML_RESERVED:
        return s
    out = []
    for ch in s:
        if ch in _YAML_NAMED_ESCAPES:
            out.append(_YAML_NAMED_ESCAPES[ch])
        elif _yaml_printable(ch):
            out.append(ch)
        elif ord(ch) <= 0xFF:
            out.append(f"\\x{ord(ch):02X}")
        elif ord(ch) <= 0xFFFF:  # lone surrogates (undecodable file names) and U+FFFE/U+FFFF
            out.append(f"\\u{ord(ch):04X}")
        else:
            out.append(f"\\U{ord(ch):08X}")
    return '"' + "".join(out) + '"'


def _num(v: float) -> str:
    r = round(float(v), 6)
    if r == 0:
        return "0"
    if r.is_integer():
        return str(int(r))
    return format(r, ".6f").rstrip("0").rstrip(".")


def _sprites(ctx: ExportContext) -> list[dict]:
    frames = ctx.meta.get("frames") or {}
    if not frames:
        raise InputError("unity export needs at least one packed frame", param="inputs")
    size = (ctx.meta.get("meta") or {}).get("size") or {}
    atlas_h = int(size.get("h", ctx.atlas.height))
    rects = {str(n): {k: int(e["frame"][k]) for k in ("x", "y", "w", "h")} for n, e in frames.items()}
    ns = _validate_namespace(ctx.options.get("guid_namespace"))
    out: list[dict] = []
    seen: set[int] = set()
    for fname, r in rects.items():
        salt = 0
        iid = internal_id_for(ctx.name, fname, namespace=ns)
        while iid in seen:  # astronomically unlikely, but IDs must be unique within the asset
            salt += 1
            iid = internal_id_for(ctx.name, fname, salt, namespace=ns)
        seen.add(iid)
        ax, ay = frame_anchor(ctx, r["w"], r["h"])  # top-left origin, clamped to [0, 1]
        out.append({
            "name": fname,
            "x": r["x"],
            "y": atlas_h - (r["y"] + r["h"]),
            "w": r["w"],
            "h": r["h"],
            "pivot_x": ax,
            "pivot_y": 1.0 - ay,  # Unity pivots have a bottom-left origin
            "internal_id": iid,
            "sprite_id": sprite_id_for(ctx.name, fname, namespace=ns),
        })
    return out


def render(ctx: ExportContext) -> tuple[str, str, int, list[dict]]:
    """Return `(meta_text, guid, pixels_per_unit, sprites)` for `ctx`."""
    atlas_base = os.path.basename(ctx.atlas_png)
    guid = guid_for(ctx.name, atlas_base, _validate_namespace(ctx.options.get("guid_namespace")))
    ppu = validate_pixels_per_unit(ctx.options.get("pixels_per_unit", DEFAULT_PIXELS_PER_UNIT))
    sprites = _sprites(ctx)
    size = (ctx.meta.get("meta") or {}).get("size") or {}
    max_side = max(int(size.get("w", ctx.atlas.width)), int(size.get("h", ctx.atlas.height)))
    max_size = 32
    while max_size < max_side and max_size < 16384:
        max_size *= 2

    L = [
        "fileFormatVersion: 2",
        f"guid: {guid}",
        "TextureImporter:",
        "  internalIDToNameTable:",
    ]
    for s in sprites:
        L += ["  - first:", f"      {SPRITE_CLASS_ID}: {s['internal_id']}", f"    second: {yaml_scalar(s['name'])}"]
    L += [
        "  externalObjects: {}",
        "  serializedVersion: 12",
        "  mipmaps:",
        "    mipMapMode: 0",
        "    enableMipMap: 0",
        "    sRGBTexture: 1",
        "    linearTexture: 0",
        "    fadeOut: 0",
        "    borderMipMap: 0",
        "    mipMapsPreserveCoverage: 0",
        "    alphaTestReferenceValue: 0.5",
        "    mipMapFadeDistanceStart: 1",
        "    mipMapFadeDistanceEnd: 3",
        "  bumpmap:",
        "    convertToNormalMap: 0",
        "    externalNormalMap: 0",
        "    heightScale: 0.25",
        "    normalMapFilter: 0",
        "  isReadable: 0",
        "  streamingMipmaps: 0",
        "  streamingMipmapsPriority: 0",
        "  vTOnly: 0",
        "  ignoreMasterTextureLimit: 0",
        "  grayScaleToAlpha: 0",
        "  generateCubemap: 6",
        "  cubemapConvolution: 0",
        "  seamlessCubemap: 0",
        "  textureFormat: 1",
        f"  maxTextureSize: {max_size}",
        "  textureSettings:",
        "    serializedVersion: 2",
        "    filterMode: 0",
        "    aniso: 1",
        "    mipBias: 0",
        "    wrapU: 1",
        "    wrapV: 1",
        "    wrapW: 1",
        "  nPOTScale: 0",
        "  lightmap: 0",
        "  compressionQuality: 50",
        "  spriteMode: 2",
        "  spriteExtrude: 1",
        "  spriteMeshType: 0",
        "  alignment: 0",
        "  spritePivot: {x: 0.5, y: 0.5}",
        f"  spritePixelsToUnits: {ppu}",
        "  spriteBorder: {x: 0, y: 0, z: 0, w: 0}",
        "  spriteGenerateFallbackPhysicsShape: 1",
        "  alphaUsage: 1",
        "  alphaIsTransparency: 1",
        "  spriteTessellationDetail: -1",
        "  textureType: 8",
        "  textureShape: 1",
        "  singleChannelComponent: 0",
        "  flipbookRows: 1",
        "  flipbookColumns: 1",
        "  maxTextureSizeSet: 0",
        "  compressionQualitySet: 0",
        "  textureFormatSet: 0",
        "  ignorePngGamma: 0",
        "  applyGammaDecoding: 0",
        "  swizzle: 50462976",
        "  cookieLightType: 0",
        "  platformSettings:",
        "  - serializedVersion: 3",
        "    buildTarget: DefaultTexturePlatform",
        f"    maxTextureSize: {max_size}",
        "    resizeAlgorithm: 0",
        "    textureFormat: -1",
        "    textureCompression: 0",
        "    compressionQuality: 50",
        "    crunchedCompression: 0",
        "    allowsAlphaSplitting: 0",
        "    overridden: 0",
        "    androidETC2FallbackOverride: 0",
        "    forceMaximumCompressionQuality_BC6H_BC7: 0",
        "  spriteSheet:",
        "    serializedVersion: 2",
        "    sprites:",
    ]
    for s in sprites:
        L += [
            "    - serializedVersion: 2",
            f"      name: {yaml_scalar(s['name'])}",
            "      rect:",
            "        serializedVersion: 2",
            f"        x: {s['x']}",
            f"        y: {s['y']}",
            f"        width: {s['w']}",
            f"        height: {s['h']}",
            "      alignment: 9",
            f"      pivot: {{x: {_num(s['pivot_x'])}, y: {_num(s['pivot_y'])}}}",
            "      border: {x: 0, y: 0, z: 0, w: 0}",
            "      outline: []",
            "      physicsShape: []",
            "      tessellationDetail: 0",
            "      bones: []",
            f"      spriteID: {s['sprite_id']}",
            f"      internalID: {s['internal_id']}",
            "      vertices: []",
            "      indices: ",
            "      edges: []",
            "      weights: []",
        ]
    L += [
        "    outline: []",
        "    physicsShape: []",
        "    bones: []",
        "    spriteID: ",
        "    internalID: 0",
        "    vertices: []",
        "    indices: ",
        "    edges: []",
        "    weights: []",
        "    secondaryTextures: []",
        "    nameFileIdTable:",
    ]
    L += [f"      {yaml_scalar(s['name'])}: {s['internal_id']}" for s in sprites]
    L += [
        "  spritePackingTag: ",
        "  pSDRemoveMatte: 0",
        "  pSDShowRemoveMatteOption: 0",
        "  userData: ",
        "  assetBundleName: ",
        "  assetBundleVariant: ",
        "",
    ]
    return "\n".join(L), guid, ppu, sprites


CLIP_FILE_ID = 7400000          # an AnimationClip asset's main object
CONTROLLER_FILE_ID = 9100000    # an AnimatorController asset's main object
SPRITE_RENDERER_CLASS_ID = 212
_YAML_HEAD = ["%YAML 1.1", "%TAG !u! tag:unity3d.com,2011:"]


def clip_guid_for(name: str, animation: str, namespace: str | None = None) -> str:
    """The deterministic 32-hex guid of the `<name>_<animation>.anim` clip."""
    key = f"mode8:unity:clip:{_ns(namespace)}{name}:{animation}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


def controller_guid_for(name: str, namespace: str | None = None) -> str:
    key = f"mode8:unity:controller:{_ns(namespace)}{name}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


def _local_id(*parts: str) -> int:
    """A deterministic positive 63-bit local file id for an object inside a controller file."""
    v = int.from_bytes(hashlib.sha256(":".join(parts).encode("utf-8")).digest()[:8], "big") >> 1
    return v or 1


def _clip_stem(name: str, animation: str, used: set[str]) -> str:
    stem = re.sub(r"[^A-Za-z0-9_.-]", "_", f"{name}_{animation}").strip(".") or f"{name}_anim"
    out, k = stem, 2
    while out.lower() in used:
        out, k = f"{stem}_{k}", k + 1
    used.add(out.lower())
    return out


def _native_meta(guid: str, main_id: int) -> str:
    return "\n".join(["fileFormatVersion: 2", f"guid: {guid}", "NativeFormatImporter:", "  externalObjects: {}",
                      f"  mainObjectFileID: {main_id}", "  userData: ", "  assetBundleName: ",
                      "  assetBundleVariant: ", ""])


def render_clip(clip_name: str, keys: list[tuple[float, int]], tex_guid: str, fps, loop: bool,
                stop_time: float) -> str:
    """An `AnimationClip` (`.anim`) that swaps a `SpriteRenderer`'s sprite: `keys` are
    `(time_seconds, sprite_internal_id)`; the last sprite is keyed again at `stop_time` so it holds
    for its whole duration."""
    def ref(iid: int) -> str:
        return f"{{fileID: {iid}, guid: {tex_guid}, type: 3}}"

    L = _YAML_HEAD + [
        f"--- !u!74 &{CLIP_FILE_ID}",
        "AnimationClip:",
        "  m_ObjectHideFlags: 0",
        "  m_CorrespondingSourceObject: {fileID: 0}",
        "  m_PrefabInstance: {fileID: 0}",
        "  m_PrefabAsset: {fileID: 0}",
        f"  m_Name: {yaml_scalar(clip_name)}",
        "  serializedVersion: 7",
        "  m_Legacy: 0",
        "  m_Compressed: 0",
        "  m_UseHighQualityCurve: 1",
        "  m_RotationCurves: []",
        "  m_CompressedRotationCurves: []",
        "  m_EulerCurves: []",
        "  m_PositionCurves: []",
        "  m_ScaleCurves: []",
        "  m_FloatCurves: []",
        "  m_PPtrCurves:",
        "  - curve:",
    ]
    for t, iid in keys:
        L += [f"    - time: {_num(t)}", f"      value: {ref(iid)}"]
    L += [
        "    attribute: m_Sprite",
        "    path: ",
        f"    classID: {SPRITE_RENDERER_CLASS_ID}",
        "    script: {fileID: 0}",
        "    flags: 2",
        f"  m_SampleRate: {_num(fps)}",
        "  m_WrapMode: 0",
        "  m_Bounds:",
        "    m_Center: {x: 0, y: 0, z: 0}",
        "    m_Extent: {x: 0, y: 0, z: 0}",
        "  m_ClipBindingConstant:",
        "    genericBindings:",
        "    - serializedVersion: 2",
        "      path: 0",
        "      attribute: 0",
        "      script: {fileID: 0}",
        f"      typeID: {SPRITE_RENDERER_CLASS_ID}",
        "      customType: 23",
        "      isPPtrCurve: 1",
        "      isIntCurve: 0",
        "      isSerializeReferenceCurve: 0",
        "    pptrCurveMapping:",
    ]
    L += [f"    - {ref(iid)}" for _, iid in keys]
    L += [
        "  m_AnimationClipSettings:",
        "    serializedVersion: 2",
        "    m_AdditiveReferencePoseClip: {fileID: 0}",
        "    m_AdditiveReferencePoseTime: 0",
        "    m_StartTime: 0",
        f"    m_StopTime: {_num(stop_time)}",
        "    m_OrientationOffsetY: 0",
        "    m_Level: 0",
        "    m_CycleOffset: 0",
        "    m_HasAdditiveReferencePose: 0",
        f"    m_LoopTime: {1 if loop else 0}",
        "    m_LoopBlend: 0",
        "    m_LoopBlendOrientation: 0",
        "    m_LoopBlendPositionY: 0",
        "    m_LoopBlendPositionXZ: 0",
        "    m_KeepOriginalOrientation: 0",
        "    m_KeepOriginalPositionY: 1",
        "    m_KeepOriginalPositionXZ: 0",
        "    m_HeightFromFeet: 0",
        "    m_Mirror: 0",
        "  m_EditorCurves: []",
        "  m_EulerEditorCurves: []",
        "  m_HasGenericRootTransform: 0",
        "  m_HasMotionFloatCurves: 0",
        "  m_Events: []",
        "",
    ]
    return "\n".join(L)


def render_controller(name: str, states: list[tuple[str, str]], default: str | None) -> str:
    """An `AnimatorController` with one state per `(animation, clip_guid)` on its base layer, entering
    `default` (``idle`` when there is one). No transitions: play a state with ``Animator.Play(name)``."""
    sm = _local_id("mode8", name, "state_machine")
    ids = {a: _local_id("mode8", name, "state", a) for a, _ in states}
    default = default if default in ids else (states[0][0] if states else None)
    L = _YAML_HEAD + [
        f"--- !u!91 &{CONTROLLER_FILE_ID}",
        "AnimatorController:",
        "  m_ObjectHideFlags: 0",
        "  m_CorrespondingSourceObject: {fileID: 0}",
        "  m_PrefabInstance: {fileID: 0}",
        "  m_PrefabAsset: {fileID: 0}",
        f"  m_Name: {yaml_scalar(name)}",
        "  serializedVersion: 5",
        "  m_AnimatorParameters: []",
        "  m_AnimatorLayers:",
        "  - serializedVersion: 5",
        "    m_Name: Base Layer",
        f"    m_StateMachine: {{fileID: {sm}}}",
        "    m_Mask: {fileID: 0}",
        "    m_Motions: []",
        "    m_Behaviours: []",
        "    m_BlendingMode: 0",
        "    m_SyncedLayerIndex: -1",
        "    m_DefaultWeight: 0",
        "    m_IKPass: 0",
        "    m_SyncedLayerAffectsTiming: 0",
        f"    m_Controller: {{fileID: {CONTROLLER_FILE_ID}}}",
        f"--- !u!1107 &{sm}",
        "AnimatorStateMachine:",
        "  serializedVersion: 6",
        "  m_ObjectHideFlags: 1",
        "  m_CorrespondingSourceObject: {fileID: 0}",
        "  m_PrefabInstance: {fileID: 0}",
        "  m_PrefabAsset: {fileID: 0}",
        "  m_Name: Base Layer",
        "  m_ChildStates:" + ("" if states else " []"),
    ]
    for i, (a, _) in enumerate(states):
        L += ["  - serializedVersion: 1", f"    m_State: {{fileID: {ids[a]}}}",
              f"    m_Position: {{x: {300 + 220 * (i % 3)}, y: {60 + 70 * (i // 3)}, z: 0}}"]
    L += [
        "  m_ChildStateMachines: []",
        "  m_AnyStateTransitions: []",
        "  m_EntryTransitions: []",
        "  m_StateMachineTransitions: {}",
        "  m_StateMachineBehaviours: []",
        "  m_AnyStatePosition: {x: 50, y: 20, z: 0}",
        "  m_EntryPosition: {x: 50, y: 120, z: 0}",
        "  m_ExitPosition: {x: 900, y: 120, z: 0}",
        "  m_ParentStateMachinePosition: {x: 900, y: 20, z: 0}",
        f"  m_DefaultState: {{fileID: {ids[default] if default else 0}}}",
    ]
    for a, guid in states:
        L += [
            f"--- !u!1102 &{ids[a]}",
            "AnimatorState:",
            "  serializedVersion: 6",
            "  m_ObjectHideFlags: 1",
            "  m_CorrespondingSourceObject: {fileID: 0}",
            "  m_PrefabInstance: {fileID: 0}",
            "  m_PrefabAsset: {fileID: 0}",
            f"  m_Name: {yaml_scalar(a)}",
            "  m_Speed: 1",
            "  m_CycleOffset: 0",
            "  m_Transitions: []",
            "  m_StateMachineBehaviours: []",
            "  m_Position: {x: 50, y: 50, z: 0}",
            "  m_IKOnFeet: 0",
            "  m_WriteDefaultValues: 1",
            "  m_Mirror: 0",
            "  m_SpeedParameterActive: 0",
            "  m_MirrorParameterActive: 0",
            "  m_CycleOffsetParameterActive: 0",
            "  m_TimeParameterActive: 0",
            f"  m_Motion: {{fileID: {CLIP_FILE_ID}, guid: {guid}, type: 2}}",
            "  m_Tag: ",
            "  m_SpeedParameter: ",
            "  m_MirrorParameter: ",
            "  m_CycleOffsetParameter: ",
            "  m_TimeParameter: ",
        ]
    L.append("")
    return "\n".join(L)


def clips(ctx: ExportContext, sprites: list[dict], tex_guid: str) -> list[dict]:
    """One clip plan per animation: `{"animation", "stem", "guid", "text", "meta", "keys", "length"}`."""
    ns = _validate_namespace(ctx.options.get("guid_namespace"))
    by_name = {s["name"]: s["internal_id"] for s in sprites}
    used: set[str] = set()
    out = []
    for aname, anim in context_animations(ctx, list(by_name)).items():
        t, keys = 0, []
        for f, ticks in zip(anim["frames"], anim["ticks"]):
            keys.append((t / float(anim["fps"]), by_name[f]))
            t += ticks
        length = t / float(anim["fps"])
        keys_written = keys + [(length, keys[-1][1])]
        stem = _clip_stem(ctx.name, aname, used)
        guid = clip_guid_for(ctx.name, aname, ns)
        out.append({"animation": aname, "stem": stem, "guid": guid, "keys": keys, "length": length,
                    "text": render_clip(stem, keys_written, tex_guid, anim["fps"], anim["loop"], length),
                    "meta": _native_meta(guid, CLIP_FILE_ID)})
    return out


def validate(ctx: ExportContext) -> None:
    """Raise `ValueError` for options / atlas metadata `render` would reject (writes nothing)."""
    validate_pixels_per_unit(ctx.options.get("pixels_per_unit", DEFAULT_PIXELS_PER_UNIT))
    _validate_namespace(ctx.options.get("guid_namespace"))
    _sprites(ctx)


def write(ctx: ExportContext) -> dict:
    """Write `<name>_atlas.png.meta` beside the atlas PNG, one `<name>_<anim>.anim` AnimationClip per
    animation and a `<name>.controller` AnimatorController (each with a `.meta` carrying a stable
    guid), and return the report."""
    text, guid, ppu, sprites = render(ctx)
    path = os.path.join(ctx.out_dir, os.path.basename(ctx.atlas_png) + ".meta")
    _fsio.write_text(path, text)
    files = [path]
    clip_report: dict[str, dict] = {}
    plans = clips(ctx, sprites, guid)
    for plan in plans:
        anim_path = os.path.join(ctx.out_dir, plan["stem"] + ".anim")
        _fsio.write_text(anim_path, plan["text"])
        _fsio.write_text(anim_path + ".meta", plan["meta"])
        files += [anim_path, anim_path + ".meta"]
        clip_report[plan["animation"]] = {"path": anim_path, "guid": plan["guid"], "length": round(plan["length"], 6),
                                          "keys": len(plan["keys"])}
    controller = None
    if plans:
        ns = _validate_namespace(ctx.options.get("guid_namespace"))
        cguid = controller_guid_for(ctx.name, ns)
        names = [p["animation"] for p in plans]
        default = "idle" if "idle" in names else next((n for n in names if n.endswith("_idle")), names[0])
        controller = os.path.join(ctx.out_dir, f"{ctx.name}.controller")
        _fsio.write_text(controller, render_controller(ctx.name, [(p["animation"], p["guid"]) for p in plans], default))
        _fsio.write_text(controller + ".meta", _native_meta(cguid, CONTROLLER_FILE_ID))
        files += [controller, controller + ".meta"]
    return {
        "meta": path,
        "files": files,
        "guid": guid,
        "pixels_per_unit": ppu,
        "sprite_count": len(sprites),
        "pivot_clamped": clamped_frames(ctx),
        "clips": clip_report,
        "controller": controller,
    }


__all__ = [
    "CLIP_FILE_ID",
    "CONTROLLER_FILE_ID",
    "DEFAULT_PIXELS_PER_UNIT",
    "clip_guid_for",
    "clips",
    "controller_guid_for",
    "render_clip",
    "render_controller",
    "MAX_PIXELS_PER_UNIT",
    "guid_for",
    "internal_id_for",
    "render",
    "sprite_id_for",
    "validate",
    "validate_pixels_per_unit",
    "write",
    "yaml_scalar",
]
