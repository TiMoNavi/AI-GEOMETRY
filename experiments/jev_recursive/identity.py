"""Blind object-role decisions on pre-grouped contest geometry."""

import numpy as np
from PIL import Image, ImageDraw
import trimesh


ROLES = {
    "rocket": "the toy rocket body",
    "platform": "the matching docking platform or launch stand",
    "chair": "a chair",
}
HEIGHTS = (0.07, 0.27, 0.51, 0.73, 0.93)


def _silhouette(points, axes, center, span):
    side = 17
    uv = (points[:, :, axes] - center[list(axes)]) * (side - 2) / span
    pixels = np.rint(uv * [1, -1] + (side - 1) / 2).astype(int)
    image = Image.new("1", (side, side))
    draw = ImageDraw.Draw(image)
    for face in pixels:
        draw.polygon([tuple(v) for v in face], fill=1)
    return ["".join("#" if p else "." for p in row) for row in np.asarray(image)]


def _summary(triangles):
    points = np.asarray(triangles, dtype=float)
    flat = points.reshape(-1, 3)
    lo, hi = flat.min(axis=0), flat.max(axis=0)
    size = hi - lo
    center = (lo + hi) / 2
    mesh = trimesh.Trimesh(vertices=flat, faces=np.arange(len(flat)).reshape(-1, 3), process=False)
    sections = []
    for fraction in HEIGHTS:
        z = lo[2] + size[2] * fraction
        edges = trimesh.intersections.mesh_plane(mesh, [0, 0, 1], [0, 0, z])
        width = np.ptp(edges[:, :, :2].reshape(-1, 2), axis=0) if len(edges) else np.zeros(2)
        loops = len(trimesh.load_path(edges).discrete) if len(edges) else 0
        sections.append({"width_xy_m": width.round(3).tolist(), "closed_loops": loops})
    return {
        "size_xyz_m": size.round(3).tolist(),
        "xz": _silhouette(points, (0, 2), center, size.max()),
        "yz": _silhouette(points, (1, 2), center, size.max()),
        "horizontal_sections": sections,
    }


def build_identity(fixture, omit_roles=()):
    """Return only public observations and typed questions for one blind trial."""
    omitted = {fixture.role_ids[role] for role in omit_roles}
    objects = {key: _summary(points) for key, points in fixture.objects.items() if key not in omitted}
    state = {
        "observation": "Each ID is one pre-grouped anonymous contest object. Input contains "
                       "dimensions in metres, two projected silhouettes, and horizontal sections. "
                       "Z is up. Each silhouette uses square pixels and fits the object at its own "
                       "scale; # is projected material. A section reports the union's horizontal "
                       "span and the count of closed mesh intersection loops.",
        "section_heights_bottom_to_top_fraction": list(HEIGHTS),
        "objects": objects,
    }
    options = {key: f"The observed object {key}." for key in objects}
    options["unknown"] = "The requested object is absent or its geometry is insufficient to identify it."
    questions = {
        role: {
            "type": "choice",
            "instructions": f"Which single candidate is {description}? Select unknown if absent or ambiguous.",
            "criteria": dict(options),
        }
        for role, description in ROLES.items()
    }
    return state, questions


def build_bound_identity(fixture, omit_roles=()):
    """Attach each unchanged observation to its option instead of the shared state."""
    state, questions = build_identity(fixture, omit_roles)
    objects = state.pop("objects")
    for question in questions.values():
        for key, evidence in objects.items():
            question["criteria"][key] = {
                "description": question["criteria"][key],
                "observation": evidence,
            }
    return state, questions


def _shape_rule(objects, role):
    """Use the same dimensions and sections as the model, without names or size lookups."""
    ranked = []
    for key, row in objects.items():
        x, y, z = row["size_xyz_m"]
        low, _, mid, _, top = row["horizontal_sections"]
        middle_width = max(mid["width_xy_m"])
        top_width = max(top["width_xy_m"])
        if role == "rocket":
            if z > max(x, y) and middle_width and top_width < 0.7 * middle_width:
                ranked.append((z / max(x, y) * (1 - top_width / middle_width), key))
        elif role == "platform":
            if z < min(x, y) and top["closed_loops"] > 1:
                ranked.append((min(x, y) / z, key))
        elif role == "chair":
            if (z > max(x, y) and low["closed_loops"] >= 3 and top_width
                    and min(top["width_xy_m"]) < 0.4 * top_width):
                ranked.append((low["closed_loops"], key))
    ranked.sort(reverse=True)
    if not ranked or (len(ranked) > 1 and ranked[0][0] == ranked[1][0]):
        return "unknown"
    return ranked[0][1]


def identity_scores(fixture, state, predictions):
    """Score selected IDs locally after freezing the three decisions."""
    available = state["objects"]
    result = {}
    for role in ROLES:
        expected = fixture.role_ids[role]
        if expected not in available:
            expected = "unknown"
        selected = predictions.get(role)
        rule = _shape_rule(available, role)
        result[role] = {
            "expected": expected, "choice": selected, "correct": selected == expected,
            "rule_choice": rule, "rule_correct": rule == expected,
        }
    return result
