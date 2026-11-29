"""Mode 8: Offline, agent-first pixel-art & zero-boiling sprite animation pipeline.

The names in ``__all__`` are the stable v1 Python API. They are resolved lazily (PEP 562), so
``import mode8`` stays light: the submodule behind a name (and NumPy / Pillow) is only imported
the first time that name is used. The optional ``mcp`` / ``starlette`` / ``uvicorn`` extras are
never imported by any of these names.
"""

from typing import TYPE_CHECKING

__version__ = "1.0.0"

# Public name -> defining submodule (relative to this package).
_EXPORTS: dict[str, str] = {
    "pixelize_image": "pixelize",
    "pixelize_render": "pixelize",
    "make_draft_image": "drafts",
    "make_draft_from_image": "drafts",
    "ramp": "ramps",
    "palette_ramps": "ramps",
    "lint_image": "lint",
    "check_quality": "quality",
    "animate_image": "anim",
    "generate_tile_image": "tile",
    "generate_fx": "fx",
    "export_sprites": "export",
    "generate_lighting_maps": "maps",
    "recolor_sprites": "recolor",
    "generate_ui": "ui",
    "export_font": "font",
    "scaffold_project": "starters",
    "import_to_project": "importer",
    "read_aseprite": "aseprite",
    "write_aseprite": "aseprite",
    "Mode8Project": "project",
    "init_project": "project",
    "InputError": "errors",
    "AssetExistsError": "errors",
    "ConflictError": "errors",
    "LayeredAssetError": "errors",
    "NotFoundError": "errors",
    "NothingToRedoError": "errors",
    "NothingToUndoError": "errors",
    "ProjectVersionError": "errors",
}

__all__ = sorted([*_EXPORTS, "__version__"])

if TYPE_CHECKING:  # static re-exports for type checkers; at runtime every name stays lazy
    from .anim import animate_image as animate_image
    from .aseprite import read_aseprite as read_aseprite
    from .aseprite import write_aseprite as write_aseprite
    from .export import export_sprites as export_sprites
    from .font import export_font as export_font
    from .fx import generate_fx as generate_fx
    from .importer import import_to_project as import_to_project
    from .lint import lint_image as lint_image
    from .maps import generate_lighting_maps as generate_lighting_maps
    from .pixelize import pixelize_image as pixelize_image
    from .pixelize import pixelize_render as pixelize_render
    from .drafts import make_draft_from_image as make_draft_from_image
    from .drafts import make_draft_image as make_draft_image
    from .ramps import palette_ramps as palette_ramps
    from .ramps import ramp as ramp
    from .errors import AssetExistsError as AssetExistsError
    from .errors import ConflictError as ConflictError
    from .errors import InputError as InputError
    from .errors import LayeredAssetError as LayeredAssetError
    from .errors import NotFoundError as NotFoundError
    from .errors import NothingToRedoError as NothingToRedoError
    from .errors import NothingToUndoError as NothingToUndoError
    from .errors import ProjectVersionError as ProjectVersionError
    from .project import Mode8Project as Mode8Project
    from .project import init_project as init_project
    from .quality import check_quality as check_quality
    from .recolor import recolor_sprites as recolor_sprites
    from .starters import scaffold_project as scaffold_project
    from .tile import generate_tile_image as generate_tile_image
    from .ui import generate_ui as generate_ui


def __getattr__(name: str):
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    value = getattr(importlib.import_module(f".{module}", __name__), name)
    globals()[name] = value  # cache: later lookups skip __getattr__
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
