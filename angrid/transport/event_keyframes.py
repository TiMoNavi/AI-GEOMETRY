"""Index decision points in the same event sequence that the journal stores."""

from copy import copy
from math import inf


_FIRST_ACTION = {"expand": "expand", "descend": "descend", "select": "select", "accept": "select",
                 "prune": "prune", "reject": "reject", "defer": "defer", "path": "path",
                 "search": "search", "measure": "measure"}


class EventKeyframes:
    """A constant-size index, updated only with the next contiguous journal batch."""

    def __init__(self):
        self.positions = {}
        self.best_upper = None
        self.previous_pruned = 0
        self.largest_prune = 1
        self.max_depth = 0

    def with_batch(self, events, offset):
        if not events:
            return self
        # Stage a copy so a failed event-chunk write cannot advance the public index.
        updated = copy(self)
        updated.positions = self.positions.copy()
        for index, event in enumerate(events, offset):
            if not isinstance(event, dict):
                continue
            action = event.get("action")
            if not isinstance(action, str):
                continue
            if action == "stop":
                updated.positions["stop"] = index
            elif action in _FIRST_ACTION:
                label = _FIRST_ACTION[action]
                if action == "expand" and event.get("reason") == "clip_to_requested_regions":
                    label = "clip"
                updated.positions.setdefault(label, index)

            targets = event.get("targets")
            locations = (event, *targets) if isinstance(targets, list) else (event,)
            for location in locations:
                depth = location.get("depth") if isinstance(location, dict) else None
                if type(depth) is int and depth > updated.max_depth:
                    updated.max_depth = depth
                    updated.positions["deepest"] = index

            pruned = event.get("pruned_pairs")
            if type(pruned) is int:
                delta = pruned - updated.previous_pruned
                updated.previous_pruned = pruned
                if action == "prune" and delta > updated.largest_prune:
                    updated.largest_prune = delta
                    updated.positions["bulk_prune"] = index

            evidence = event.get("evidence")
            if isinstance(evidence, dict) and (evidence.get("points") or evidence.get("segments")):
                updated.positions.setdefault("witness", index)
                upper = event.get("upper_witness_m")
                if type(upper) in (float, int) and event.get("distance_unit") == "m" and 0 <= upper < inf:
                    if updated.best_upper is None or upper < updated.best_upper:
                        if updated.best_upper is not None:
                            updated.positions["improved_witness"] = index
                        updated.best_upper = upper
        return updated
