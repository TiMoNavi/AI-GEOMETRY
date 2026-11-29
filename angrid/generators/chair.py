"""A deterministic six-part chair generator for AnGrid's first object asset."""

from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import math
import os
from pathlib import Path
from sys import float_info
from tempfile import NamedTemporaryFile

from ..core.errors import WorldError
from ..core.validation import finite_number


CHAIR_GENERATOR_VERSION = 1
MAX_GRID_CELLS = 2_000_000
MAX_OCCUPANCY_RUNS = 500_000
PART_IDS = (
    "seat",
    "back",
    "leg_front_left",
    "leg_front_right",
    "leg_back_left",
    "leg_back_right",
)


@dataclass(frozen=True)
class ChairParameters:
    width_m: float = 0.4
    depth_m: float = 0.4
    height_m: float = 0.8
    seat_bottom_m: float = 0.4
    seat_thickness_m: float = 0.05
    leg_width_m: float = 0.05
    back_thickness_m: float = 0.05
    voxel_size_m: float = 0.025


def _aligned_index(length, voxel_size):
    cells = length / voxel_size
    if cells > MAX_GRID_CELLS:
        raise WorldError("chair dimensions exceed the supported voxel grid")
    index = round(cells)
    # Only allow floating-point arithmetic noise. A tolerance in metres can
    # exceed an entire cell at small grid widths.
    if index < 1 or abs(cells - index) > 2 * math.ulp(cells):
        raise WorldError("all chair dimensions must span positive whole voxel cells")
    return index


def _check_parameters(parameters):
    values = asdict(parameters)
    if any(not finite_number(value) or value <= 0 for value in values.values()):
        raise WorldError("all chair dimensions must be finite and positive metres")
    if parameters.leg_width_m > min(parameters.width_m, parameters.depth_m):
        raise WorldError("leg_width_m must fit inside the seat footprint")
    if parameters.back_thickness_m > parameters.depth_m:
        raise WorldError("back_thickness_m must fit inside the chair depth")
    if parameters.seat_bottom_m + parameters.seat_thickness_m >= parameters.height_m:
        raise WorldError("seat top must leave positive height for the back")
    # Combine the dimension counts in integer space. Re-rounding derived metre
    # coordinates can lose the low bits in e.g. depth_m - back_thickness_m.
    grid = ChairParameters(**{name: _aligned_index(value, parameters.voxel_size_m)
                              for name, value in values.items()})
    if grid.seat_bottom_m + grid.seat_thickness_m >= grid.height_m:
        raise WorldError("back must have positive height in the voxel grid")
    if 2 * grid.leg_width_m > min(grid.width_m, grid.depth_m):
        raise WorldError("the four legs must have disjoint interiors")
    dimensions = (grid.width_m, grid.depth_m, grid.height_m)
    if math.prod(dimensions) > MAX_GRID_CELLS:
        raise WorldError(f"voxel grid exceeds the {MAX_GRID_CELLS}-cell generator limit")
    if 6 * dimensions[1] * dimensions[2] > MAX_OCCUPANCY_RUNS:
        raise WorldError(f"chair occupancy exceeds the {MAX_OCCUPANCY_RUNS}-run generator limit")
    return grid


def _normalise_parameters(parameters):
    values = asdict(parameters)
    if any(not finite_number(value) for value in values.values()):
        raise WorldError("chair dimensions must be JSON numbers")
    return ChairParameters(**{key: float(value) for key, value in values.items()})


def _box(bounds, grid_bounds):
    minimum, maximum = bounds
    low, high = (list(map(int, vector)) for vector in grid_bounds)
    runs = []
    for z in range(low[2], high[2]):
        for y in range(low[1], high[1]):
            runs.append([y, z, low[0], high[0]])
    count = (high[0] - low[0]) * (high[1] - low[1]) * (high[2] - low[2])
    return {
        "bounds_m": {"min": list(minimum), "max": list(maximum)},
        "grid_bounds": {"min": low, "max_exclusive": high},
        "voxel_count": count,
        "x_runs": runs,
    }


def _parameter_boxes(p):
    width, depth = p.width_m, p.depth_m
    top = p.seat_bottom_m + p.seat_thickness_m
    leg = p.leg_width_m
    x_spans = ((0.0, leg), (width - leg, width))
    y_spans = ((0.0, leg), (depth - leg, depth))
    return {
        "seat": ((0.0, 0.0, p.seat_bottom_m), (width, depth, top)),
        "back": ((0.0, depth - p.back_thickness_m, top), (width, depth, p.height_m)),
        "leg_front_left": ((x_spans[0][0], y_spans[0][0], 0.0),
                           (x_spans[0][1], y_spans[0][1], p.seat_bottom_m)),
        "leg_front_right": ((x_spans[1][0], y_spans[0][0], 0.0),
                            (x_spans[1][1], y_spans[0][1], p.seat_bottom_m)),
        "leg_back_left": ((x_spans[0][0], y_spans[1][0], 0.0),
                          (x_spans[0][1], y_spans[1][1], p.seat_bottom_m)),
        "leg_back_right": ((x_spans[1][0], y_spans[1][0], 0.0),
                           (x_spans[1][1], y_spans[1][1], p.seat_bottom_m)),
    }


def _asset_digest(asset):
    content = {key: value for key, value in asset.items() if key != "asset_ref"}
    encoded = json.dumps(content, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return "sha256:" + sha256(encoded).hexdigest()


def _iter_part_cells(parts):
    for part in parts:
        for y, z, x0, x1 in part["geometry"]["x_runs"]:
            for x in range(x0, x1):
                yield x, y, z


def _volume(counts, voxel_size):
    try:
        cell_volume = voxel_size ** 3
        if cell_volume >= float_info.min:
            volume = math.fsum(count * cell_volume for count in counts)
        else:
            # Multiplying by the count first can preserve a representable total.
            volume = ((sum(counts) * voxel_size) * voxel_size) * voxel_size
    except OverflowError as exc:
        raise WorldError("chair volume exceeds the supported cubic-metre range") from exc
    if not math.isfinite(volume) or volume <= 0:
        raise WorldError("chair volume cannot be represented in cubic metres")
    return volume


def generate_chair(parameters=None, *, object_id="chair"):
    """Build an exact, voxel-aligned chair asset without changing a world snapshot."""
    parameters = ChairParameters() if parameters is None else parameters
    if not isinstance(parameters, ChairParameters):
        raise WorldError("parameters must be a ChairParameters instance")
    if not isinstance(object_id, str) or not object_id.strip():
        raise WorldError("object_id must be a non-empty string")
    parameters = _normalise_parameters(parameters)
    grid = _check_parameters(parameters)

    boxes = _parameter_boxes(parameters)
    grid_boxes = _parameter_boxes(grid)
    parts = [
        {"part_id": part_id, "geometry": {"type": "box", **_box(boxes[part_id], grid_boxes[part_id])}}
        for part_id in PART_IDS
    ]
    counts = [part["geometry"]["voxel_count"] for part in parts]
    asset = {
        "asset_format": 1,
        "generator": {"name": "angrid.generators.chair", "version": CHAIR_GENERATOR_VERSION},
        "unit": "m",
        "up_axis": "Z",
        "object": {
            "id": object_id,
            "bounds_m": {"min": [0.0, 0.0, 0.0],
                         "max": [parameters.width_m, parameters.depth_m, parameters.height_m]},
            "volume_m3": _volume(counts, parameters.voxel_size_m),
        },
        "parameters": asdict(parameters),
        "voxel_grid": {
            "cell_size_m": parameters.voxel_size_m,
            "dimensions": [grid.width_m, grid.depth_m, grid.height_m],
            "part_ids": list(PART_IDS),
            "voxel_count": sum(counts),
            "occupancy_encoding": "per-part, half-open x-runs [y,z,x_start,x_end]",
        },
        "parts": parts,
    }
    asset["asset_ref"] = _asset_digest(asset)
    validate_chair_asset(asset)
    return asset


def iter_voxels(asset, part_id=None):
    """Yield unique local integer (x, y, z) addresses without building a dense grid."""
    validate_chair_asset(asset)
    parts = asset["parts"]
    if part_id is not None:
        parts = [part for part in parts if part["part_id"] == part_id]
        if not parts:
            raise WorldError(f"unknown part_id: {part_id}")
    yield from _iter_part_cells(parts)


def connected_component_count(asset):
    """Count six-neighbour voxel components for the exact grid representation."""
    occupied = set(iter_voxels(asset))
    components = 0
    while occupied:
        components += 1
        pending = [occupied.pop()]
        while pending:
            x, y, z = pending.pop()
            for neighbour in ((x - 1, y, z), (x + 1, y, z), (x, y - 1, z),
                              (x, y + 1, z), (x, y, z - 1), (x, y, z + 1)):
                if neighbour in occupied:
                    occupied.remove(neighbour)
                    pending.append(neighbour)
    return components


def validate_chair_asset(asset):
    if not isinstance(asset, dict) or asset.get("asset_format") != 1:
        raise WorldError("expected chair asset_format 1")
    if asset.get("unit") != "m" or asset.get("up_axis") != "Z":
        raise WorldError("chair asset must use metres and Z up")
    if asset.get("generator") != {"name": "angrid.generators.chair", "version": CHAIR_GENERATOR_VERSION}:
        raise WorldError("unsupported chair generator version")
    if not isinstance(asset.get("parameters"), dict):
        raise WorldError("chair parameters must be an object")
    try:
        p = ChairParameters(**asset["parameters"])
    except TypeError as exc:
        raise WorldError(f"chair parameters are invalid: {exc}") from exc
    grid_dimensions = _check_parameters(p)
    if (not isinstance(asset.get("object"), dict) or
            not isinstance(asset["object"].get("id"), str) or not asset["object"]["id"].strip()):
        raise WorldError("chair object metadata is invalid")
    parts = asset.get("parts")
    if (not isinstance(parts, list) or any(not isinstance(part, dict) for part in parts) or
            [part.get("part_id") for part in parts] != list(PART_IDS)):
        raise WorldError("chair asset must contain the six stable part IDs in canonical order")
    boxes = _parameter_boxes(p)
    grid_boxes = _parameter_boxes(grid_dimensions)
    count = 0
    for part in parts:
        part_id = part["part_id"]
        geometry = part.get("geometry", {})
        expected = _box(boxes[part_id], grid_boxes[part_id])
        if geometry != {"type": "box", **expected}:
            raise WorldError(f"{part_id}: grid geometry differs from the exact parameters")
        count += geometry["voxel_count"]
    grid = asset.get("voxel_grid", {})
    dimensions = [grid_dimensions.width_m, grid_dimensions.depth_m, grid_dimensions.height_m]
    if (grid != {"cell_size_m": p.voxel_size_m, "dimensions": dimensions, "part_ids": list(PART_IDS),
                 "voxel_count": count, "occupancy_encoding": "per-part, half-open x-runs [y,z,x_start,x_end]"}):
        raise WorldError("chair voxel grid summary does not match the parts")
    expected_bounds = {"min": [0.0, 0.0, 0.0], "max": [p.width_m, p.depth_m, p.height_m]}
    expected_volume = _volume([part["geometry"]["voxel_count"] for part in parts], p.voxel_size_m)
    if (asset["object"].get("bounds_m") != expected_bounds or
            not finite_number(asset["object"].get("volume_m3")) or
            not math.isclose(asset["object"]["volume_m3"], expected_volume, rel_tol=1e-12) or
            asset.get("asset_ref") != _asset_digest(asset)):
        raise WorldError("chair bounds, volume or content digest does not match the generated geometry")
    return asset


def write_chair_asset(path, asset):
    """Atomically persist a validated manifest so its asset_ref stays content-addressed."""
    validate_chair_asset(asset)
    path = Path(path)
    stream = NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8", newline="\n")
    temporary = Path(stream.name)
    try:
        with stream:
            json.dump(asset, stream, ensure_ascii=False, allow_nan=False, indent=2)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def read_chair_asset(path):
    with Path(path).open(encoding="utf-8-sig") as stream:
        asset = json.load(stream)
    return validate_chair_asset(asset)


_NUMBER = {"type": "number", "exclusiveMinimum": 0}
_DIMENSION_LABELS = {
    "width_m": "Overall width in metres, aligned to voxel_size_m.",
    "depth_m": "Overall depth in metres, aligned to voxel_size_m.",
    "height_m": "Overall height in metres, aligned to voxel_size_m.",
    "seat_bottom_m": "Seat underside height in metres, aligned to voxel_size_m.",
    "seat_thickness_m": "Seat thickness in metres, aligned to voxel_size_m.",
    "leg_width_m": "Square leg width in metres, aligned to voxel_size_m.",
    "back_thickness_m": "Back thickness in metres, aligned to voxel_size_m.",
    "voxel_size_m": "Uniform local-grid cell width in metres.",
}
CHAIR_INPUT_SCHEMA = {
    "type": "object",
    "properties": {
        **{name: {**_NUMBER, "default": value, "description": _DIMENSION_LABELS[name]}
           for name, value in asdict(ChairParameters()).items()},
        "object_id": {"type": "string", "minLength": 1, "default": "chair"},
    },
    "additionalProperties": False,
}


def generate_chair_asset(args=None, *, output_path=None):
    """Tool adapter accepting the flat JSON args schema used by the registry."""
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise WorldError("generate_chair_asset args must be an object")
    allowed = set(CHAIR_INPUT_SCHEMA["properties"])
    extra = set(args) - allowed
    if extra:
        raise WorldError(f"unexpected chair parameters: {sorted(extra)}")
    object_id = args.get("object_id", "chair")
    parameters = ChairParameters(**{key: value for key, value in args.items() if key != "object_id"})
    asset = generate_chair(parameters, object_id=object_id)
    if output_path is not None:
        write_chair_asset(output_path, asset)
    return asset
