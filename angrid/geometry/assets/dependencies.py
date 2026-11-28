"""A serializable dependency graph for scalar parameters and geometry invalidation."""

from copy import deepcopy
import math
import re

from ...core.errors import WorldError
from ...core.validation import finite_number


def _ids(names):
    if not isinstance(names, (list, tuple)) or not names:
        raise WorldError("expected a non-empty list of dependencies")
    if any(not isinstance(name, str) or not name.strip() for name in names):
        raise WorldError("dependency IDs must be non-empty strings")
    if len(set(names)) != len(names):
        raise WorldError("duplicate dependency IDs")
    return list(names)


def _region(bounds):
    if not isinstance(bounds, dict) or set(bounds) != {"min", "max"}:
        raise WorldError("affected local bounds require min and max")
    lo, hi = bounds["min"], bounds["max"]
    for point in (lo, hi):
        if not isinstance(point, (list, tuple)) or len(point) != 3 or not all(map(finite_number, point)):
            raise WorldError("affected local bounds require three finite coordinates per endpoint")
    if any(a > b for a, b in zip(lo, hi)):
        raise WorldError("affected local bounds are reversed")
    return {"min": list(lo), "max": list(hi)}


def _octree_node(node):
    if not isinstance(node, dict) or set(node) != {"asset_ref", "part_id", "depth", "morton"}:
        raise WorldError("octree node requires asset_ref, part_id, depth, and morton")
    asset_ref, part_id = node["asset_ref"], node["part_id"]
    if not isinstance(asset_ref, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", asset_ref):
        raise WorldError("octree node requires a content-addressed asset_ref")
    if not isinstance(part_id, str) or not part_id.strip():
        raise WorldError("octree node requires a part_id")
    depth, morton = node["depth"], node["morton"]
    if (type(depth) is not int or depth < 0 or type(morton) is not int or morton < 0
            or morton.bit_length() > 3 * depth):
        raise WorldError("invalid octree node depth or Morton address")
    return dict(node)


def _feature_value(node, values):
    try:
        terms = [node["offset"]]
        terms.extend(weight * values[name] for name, weight in node["weights"].items())
        value = math.fsum(terms)
    except (ValueError, OverflowError) as exc:
        raise WorldError(f'{node["id"]}: derived scalar overflow') from exc
    if not finite_number(value):
        raise WorldError(f'{node["id"]}: derived scalar overflow')
    return value


class ParameterDependencyGraph:
    """Add nodes after their inputs, then edit one or more input values atomically.

    Feature values are affine combinations of existing scalars. Geometry IDs
    identify entities or geometry regions in the caller's model. Each geometry
    can also depend on earlier geometry (for example a frame on its wall).
    """

    def __init__(self):
        self._nodes = {}
        self._values = {}

    def _check_new(self, node_id):
        if not isinstance(node_id, str) or not node_id.strip() or node_id in self._nodes:
            raise WorldError(f"expected a unique non-empty graph ID, got {node_id!r}")

    def add_parameter(self, node_id, value):
        self._check_new(node_id)
        if not finite_number(value):
            raise WorldError("expected a finite scalar parameter")
        self._nodes[node_id] = {"id": node_id, "kind": "parameter"}
        self._values[node_id] = value

    def add_feature(self, node_id, weights, *, offset=0):
        """Define offset + sum(weight * value) over previously declared scalars."""
        self._check_new(node_id)
        if not isinstance(weights, dict) or not weights or not finite_number(offset):
            raise WorldError("affine features require scalar inputs and a finite offset")
        for name, weight in weights.items():
            if name not in self._values or not finite_number(weight):
                raise WorldError(f"{node_id}: invalid scalar input or weight for {name!r}")
        node = {"id": node_id, "kind": "feature", "weights": dict(weights), "offset": offset}
        value = _feature_value(node, self._values)
        self._nodes[node_id] = node
        self._values[node_id] = value

    def add_geometry(self, node_id, depends_on, *, local_bounds_m=(), octree_nodes=()):
        """Register a dependent geometry and optional conservative rebuild scope.

        Bounds are in the geometry's own metre frame and must include all old
        and new locations permitted by this binding. Addresses identify
        subtrees of a specific asset revision. Omitting both scopes invalidates
        the entire geometry.
        """
        self._check_new(node_id)
        parents = _ids(depends_on)
        if any(name not in self._nodes for name in parents):
            raise WorldError(f"{node_id}: dependencies must be declared first")
        if not all(isinstance(items, (list, tuple)) for items in (local_bounds_m, octree_nodes)):
            raise WorldError("geometry rebuild scopes must be arrays")
        self._nodes[node_id] = {
            "id": node_id, "kind": "geometry", "depends_on": parents,
            "local_bounds_m": [_region(bounds) for bounds in local_bounds_m],
            "octree_nodes": [_octree_node(node) for node in octree_nodes],
        }

    def value(self, node_id):
        """Read an input parameter or derived scalar."""
        if not isinstance(node_id, str) or node_id not in self._values:
            raise WorldError(f"unknown scalar ID: {node_id!r}")
        return self._values[node_id]

    def set_parameters(self, edits):
        """Return before/after values and a rebuild list in dependency order.

        A validation or arithmetic failure leaves the previous values intact.
        The caller can retain the receipt in its own edit history.
        """
        if not isinstance(edits, dict):
            raise WorldError("parameter edits must be an object")
        values = self._values.copy()
        dirty = set()
        changes = {}
        affected = []
        for name, value in edits.items():
            if name not in self._nodes or self._nodes[name]["kind"] != "parameter":
                raise WorldError(f"unknown input parameter: {name!r}")
            if not finite_number(value):
                raise WorldError(f"{name}: expected a finite scalar")
            values[name] = value
        for name, node in self._nodes.items():
            if node["kind"] == "geometry":
                if not dirty.isdisjoint(node["depends_on"]):
                    dirty.add(name)
                    affected.append({
                        "geometry_id": name,
                        "whole_geometry": not (node["octree_nodes"] or node["local_bounds_m"]),
                        "local_bounds_m": deepcopy(node["local_bounds_m"]),
                        "octree_nodes": deepcopy(node["octree_nodes"]),
                    })
                continue
            if node["kind"] == "feature" and not dirty.isdisjoint(node["weights"]):
                values[name] = _feature_value(node, values)
            if values[name] != self._values[name]:
                changes[name] = {"before": self._values[name], "after": values[name]}
                dirty.add(name)
        self._values = values
        return {"value_changes": changes, "affected_geometry": affected}

    def to_dict(self):
        """Snapshot the dependency order, bindings, and current input parameters."""
        nodes = deepcopy(list(self._nodes.values()))
        for node in nodes:
            if node["kind"] == "parameter":
                node["value"] = self._values[node["id"]]
        return {"format_version": 1, "nodes": nodes}

    @classmethod
    def from_dict(cls, snapshot):
        """Restore a JSON snapshot, validating every dependency and scalar."""
        if (not isinstance(snapshot, dict) or type(snapshot.get("format_version")) is not int
                or snapshot["format_version"] != 1 or not isinstance(snapshot.get("nodes"), list)):
            raise WorldError("invalid parameter dependency graph snapshot")
        graph = cls()
        for node in snapshot["nodes"]:
            if not isinstance(node, dict):
                raise WorldError("invalid dependency node")
            fields = dict(node)
            kind = fields.pop("kind", None)
            node_id = fields.pop("id", None)
            if kind == "parameter" and set(fields) == {"value"}:
                graph.add_parameter(node_id, **fields)
            elif kind == "feature" and set(fields) == {"weights", "offset"}:
                graph.add_feature(node_id, **fields)
            elif kind == "geometry" and set(fields) == {"depends_on", "local_bounds_m", "octree_nodes"}:
                graph.add_geometry(node_id, **fields)
            else:
                raise WorldError(f"invalid dependency node fields: {node_id!r}")
        return graph
