"""Measure the area represented by every source triangle of an imported part."""

import math

from ...core.errors import WorldError


def _triangle_area(triangle):
    a, b, c = triangle
    ab = [second - first for first, second in zip(a, b)]
    ac = [third - first for first, third in zip(a, c)]
    cross = (
        ab[1] * ac[2] - ab[2] * ac[1],
        ab[2] * ac[0] - ab[0] * ac[2],
        ab[0] * ac[1] - ab[1] * ac[0],
    )
    return math.hypot(*cross) / 2


def measure_source_surface_area(asset, part, source_bytes):
    """Sum triangle areas in square metres without using the occupied voxel boxes."""
    from ..assets.source_mesh import load_source_part_mesh

    mesh = load_source_part_mesh(source_bytes, asset, part)
    if len(mesh.faces) != part["triangle_count"]:
        raise WorldError(f"{part['part_id']}: source faces do not cover the imported part")

    try:
        areas = [_triangle_area(triangle) for triangle in mesh.triangles]
        total_area = math.fsum(areas)
    except (OverflowError, ValueError) as exc:
        raise WorldError(f"{part['part_id']}: source surface area is outside the finite range") from exc
    if not math.isfinite(total_area):
        raise WorldError(f"{part['part_id']}: source surface area is outside the finite range")

    native = asset.get("source", {}).get("format") == "angrid_native"
    return {
        "asset_ref": asset["asset_ref"],
        "part_id": part["part_id"],
        "geometry_basis": "native_analytic_tessellation" if native else "hash_verified_source_triangles",
        "unit": "m^2",
        "surface_area_m2": total_area,
        "source_triangle_count": len(mesh.faces),
        "degenerate_triangle_count": sum(area == 0 for area in areas),
        "source_complete": True,
        "source_completeness_basis": "native_analytic_boundary_all_faces" if native else "all_imported_part_triangles",
        "calculation": "sum_of_triangle_areas_double_precision",
    }
