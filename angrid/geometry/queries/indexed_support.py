"""Directional vertex extrema of an indexed surface in its world pose."""

from ..assets.adaptive import Frontier
from .queries import _float_enclosure


def indexed_axis_interval(root, face_count, axis, side, budget):
    coord = "xyz".index(axis)
    if root is None:
        return None, {"stop_reason": "incomplete_source_surface_coverage"}

    def extreme(sign):
        # In signed coordinates both a minimum and a maximum are minimizations.
        def bound(region):
            return sign * region.bounds[int(sign < 0)][coord]

        best = witness = None
        seen = set()
        visits = 0
        def inspect_face(face):
            nonlocal best, witness
            seen.add(face)
            triangle = root.triangle(face)
            vertex = min(range(3), key=lambda i: sign * triangle[i][coord])
            position = triangle[vertex]
            value = sign * position[coord]
            if best is None or value < best:
                best = value
                witness = {"face_id": face, "vertex_index": vertex, "point_world_m": list(map(float, position))}

        queue = Frontier()
        if face_count <= min(budget, 32):
            for face in range(face_count):
                inspect_face(face)
        else:
            queue.push(bound(root), root)
        while queue and visits < budget and (best is None or queue.lower_bound < best):
            lower, region = queue.pop()
            children, faces = region.inspect()
            visits += 1
            for child in children:
                child_bound = bound(child)
                if best is None or child_bound < best:
                    queue.push(child_bound, child)
            for face in faces:
                if face in seen:
                    continue
                if len(seen) >= budget:
                    queue.push(lower, region)
                    break
                inspect_face(face)
            else:
                continue
            break
        low = min(best, queue.lower_bound) if best is not None and queue else best
        info = {"face_witness": witness, "visited_nodes": visits, "unique_faces_tested": len(seen),
                "extreme_exact": best is not None and low == best}
        if best is None:
            return None, info
        return ((low, best) if sign == 1 else (-best, -low)), info

    directions = [1, -1] if side == "center" else [1 if side == "min" else -1]
    values, evidence = [], {}
    for sign in directions:
        span, evidence["min" if sign == 1 else "max"] = extreme(sign)
        if span is None:
            return None, evidence
        values.append(span)
    lo, hi = (sum(ends) / len(values) for ends in zip(*values))
    return [_float_enclosure(lo)[0], _float_enclosure(hi)[1]], evidence
