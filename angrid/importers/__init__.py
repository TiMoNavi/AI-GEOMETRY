"""Versioned external geometry importers."""

from pathlib import Path

from ..core.errors import WorldError
from ..core.world import DEFAULT_CELL_SIZE_M
from .gltf import GLB_IMPORT_SCHEMA, import_glb

MODEL_IMPORT_SCHEMA = GLB_IMPORT_SCHEMA
_IMPORTERS = {".glb": import_glb}


def import_model(source_path, voxel_size_m=DEFAULT_CELL_SIZE_M, part_ids=None, *, surface_faces=None,
                 local_refinement=None, projection_grids=None):
    """Route a model path to a reader returning (voxel manifest, immutable source bytes)."""
    if not isinstance(source_path, str) or not source_path.strip():
        raise WorldError("source_path must be a non-empty path")
    handler = _IMPORTERS.get(Path(source_path).suffix.lower())
    if handler is None:
        raise WorldError(f"unsupported model format; supported extensions: {', '.join(sorted(_IMPORTERS))}")
    return handler(source_path, voxel_size_m=voxel_size_m, part_ids=part_ids, surface_faces=surface_faces,
                   local_refinement=local_refinement, projection_grids=projection_grids)


__all__ = ["MODEL_IMPORT_SCHEMA", "import_glb", "import_model"]
