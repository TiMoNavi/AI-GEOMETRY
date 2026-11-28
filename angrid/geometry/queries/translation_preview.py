"""Read back a point-to-plane translation candidate using the normal edit kernel."""

from fractions import Fraction
import math

from ...core.errors import WorldError
from ...core.rotation import IDENTITY, rotate_vector
from ...core.world import subtree_entity_ids, world_poses
from ..editing.operations import translate
from .datum_constraints import measure_constraint
from .datum_frames import datum_frame_poses


def verify_translation(world, moving_entity_id, fixed_entity_id, constraints, delta_world, tolerance_m,
                       *, direction_world, travel_range_m=None):
    """Dry-run a candidate from a validated solve request. The source snapshot is retained."""
    requested = list(delta_world)
    result = {"verified": False, "residuals_m": [], "requested_delta_world_m": requested}
    if fixed_entity_id in subtree_entity_ids(world, [moving_entity_id]):
        return {**result, "reason": "fixed_frame_moves_with_entity"}
    try:
        candidate = translate(world, world["version"], [moving_entity_id], requested, "m")
        moving_pose, fixed_pose = datum_frame_poses(candidate, moving_entity_id, fixed_entity_id)
        for constraint in constraints:
            point = {"kind": "point", "point_m": constraint["point_m"]}
            measurement = measure_constraint(point, constraint["plane"], "point_plane_offset",
                                             constraint.get("target_offset_m", 0),
                                             first_pose=moving_pose, second_pose=fixed_pose)
            result["residuals_m"].append(measurement["distance_residual_m"])

        # Translation writes a parent-local offset. Subtract these stored values
        # before rotating the difference, even for children at distant world origins.
        before = next(e for e in world["entities"] if e["id"] == moving_entity_id)
        after = next(e for e in candidate["entities"] if e["id"] == moving_entity_id)
        parent = before.get("parent_id")
        axes = world_poses(world)[parent][0] if parent is not None else IDENTITY
        local_delta = [Fraction(y) - Fraction(x) for x, y in zip(before["translation_m"], after["translation_m"])]
        actual = rotate_vector(axes, local_delta)
        direction = list(map(Fraction, direction_world))
        norm2 = sum(d * d for d in direction)
        dot = sum(a * d for a, d in zip(actual, direction))
        projected = [dot * d / norm2 for d in direction]
        transverse = [a - p for a, p in zip(actual, projected)]
        error = [a - r for a, r in zip(actual, map(Fraction, requested))]
        error_m = math.hypot(*error)
        off_axis_m = math.hypot(*transverse)
        travel = math.hypot(*projected) * (-1 if dot < 0 else 1)
        if not all(map(math.isfinite, (error_m, off_axis_m, travel))):
            raise WorldError("translated displacement exceeds finite coordinates")
        result.update(actual_delta_world_m=list(map(float, actual)), displacement_error_m=error_m,
                      off_axis_error_m=off_axis_m, actual_travel_m=travel)
    except (WorldError, OverflowError) as exc:
        return {**result, "reason": "translation_readback_failed", "detail": str(exc)}

    # A locked axis has no transverse degree of freedom. Allow storage/rotation
    # roundoff within the requested tolerance, capped relative to the move itself
    # so a distant origin cannot excuse a materially different direction.
    scale = max(map(abs, requested))
    local_ulp = max(math.ulp(x) for x in (*before["translation_m"], *after["translation_m"]))
    axis_allowance = min(tolerance_m, 16 * max(local_ulp, math.ulp(scale)), math.sqrt(math.ulp(1.0)) * scale)
    result["axis_roundoff_allowance_m"] = axis_allowance
    if any(requested) and not any(actual):
        return {**result, "reason": "displacement_lost"}
    if (not tolerance_m and any(transverse)) or off_axis_m > axis_allowance:
        return {**result, "reason": "locked_direction_changed"}
    if (not tolerance_m and any(error)) or error_m > tolerance_m:
        return {**result, "reason": "stored_displacement_mismatch"}
    if travel_range_m is not None:
        # t -> t*abs(t) preserves ordering and avoids rounding a hard travel bound.
        low, high = map(Fraction, travel_range_m)
        signed_square = dot * abs(dot) / norm2
        if not low * abs(low) <= signed_square <= high * abs(high):
            return {**result, "reason": "stored_travel_outside_range"}
    if any(residual > tolerance_m for residual in result["residuals_m"]):
        return {**result, "reason": "constraint_residual_exceeds_tolerance"}
    return {**result, "verified": True, "reason": "verified_on_translated_snapshot"}
