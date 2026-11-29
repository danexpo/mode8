"""Unity engine writer (experimental): a `TextureImporter` `.meta` that slices the atlas.

Writes `<name>_atlas.png.meta` beside `<name>_atlas.png`. Dropping both files into a Unity
project (2021 LTS, 2022 LTS or Unity 6) imports the atlas as a pixel-art *Sprite (2D and UI)*
texture in *Multiple* mode: point filtering, no mipmaps, uncompressed, alpha-as-transparency and
one named sprite per frame.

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
from . import ExportContext, clamped_frames, frame_anchor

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


def validate(ctx: ExportContext) -> None:
    """Raise `ValueError` for options / atlas metadata `render` would reject (writes nothing)."""
    validate_pixels_per_unit(ctx.options.get("pixels_per_unit", DEFAULT_PIXELS_PER_UNIT))
    _validate_namespace(ctx.options.get("guid_namespace"))
    _sprites(ctx)


def write(ctx: ExportContext) -> dict:
    """Write `<name>_atlas.png.meta` beside the atlas PNG and return its report."""
    text, guid, ppu, sprites = render(ctx)
    path = os.path.join(ctx.out_dir, os.path.basename(ctx.atlas_png) + ".meta")
    _fsio.write_text(path, text)
    return {
        "meta": path,
        "files": [path],
        "guid": guid,
        "pixels_per_unit": ppu,
        "sprite_count": len(sprites),
        "pivot_clamped": clamped_frames(ctx),
    }


__all__ = [
    "DEFAULT_PIXELS_PER_UNIT",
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
