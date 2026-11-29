"""Apply this project's import and query resolution to a first execution."""

import math

from ..core.errors import WorldError
from ..persistence.project_data import read_project_settings


class ProjectPrecisionError(WorldError):
    code = "project_precision"


def apply_project_precision(tool, args, db):
    if tool not in ("import_model", "geometry-measure-cell-opening-distance", "geometry-refine-region"):
        return args
    settings = read_project_settings(db, default_if_missing=False)
    if settings is None:
        # A standalone geometry Session has no project-level resolution limit.
        return args
    minimum = settings["minimum_cell_size_m"]
    if tool == "import_model":
        pitch = args.get("voxel_size_m", settings["import_voxel_size_m"])
        if type(pitch) not in (int, float) or not math.isfinite(pitch) or pitch < minimum:
            raise ProjectPrecisionError("模型导入格宽不能小于本工程设置的最小计算格宽")
        refinement = args.get("local_refinement")
        regions = refinement.get("regions", []) if isinstance(refinement, dict) else []
        for items, key in ((regions, "target_cell_size_m"), (args.get("projection_grids"), "pitch_m")):
            for item in items if isinstance(items, list) else ():
                value = item.get(key) if isinstance(item, dict) else None
                if isinstance(value, (int, float)) and value < minimum:
                    raise ProjectPrecisionError("局部导入格宽不能小于本工程设置的最小计算格宽")
        return {**args, "voxel_size_m": pitch}
    if tool == "geometry-refine-region":
        pitch = args.get("target_cell_size_m")
        if type(pitch) in (int, float) and pitch < minimum:
            raise ProjectPrecisionError("目标细化格宽不能小于本工程设置的最小计算格宽")
    else:
        pitch = args.get("indexed_grid_pitch_m")
        if isinstance(pitch, (int, float)) and pitch < minimum:
            raise ProjectPrecisionError("按需投影格宽不能小于本工程设置的最小计算格宽")
    return args
