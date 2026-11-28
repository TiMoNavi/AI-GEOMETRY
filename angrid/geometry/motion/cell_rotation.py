"""Continuous world-axis rotation of two immutable occupancy selections."""

from collections import deque
from decimal import Decimal, localcontext
from fractions import Fraction
from math import inf, nextafter
from itertools import islice

from ...core.errors import WorldError
from ...core.rotation import axis_angle_rotation, rotate_bounds, rotate_vector
from ...core.validation import finite_number
from ..spatial.cell_cover import CellCover
from ..spatial.oriented_box import OrientedBox, _cross, _dot, _sub


def _mid_rotation(axis, angle, axial):
    """Return a rational midpoint matrix and an absolute coefficient error bound."""
    if angle % 360 == 0 or axial is not None and angle % 90 == 0:
        return axis_angle_rotation(axis, angle), 0
    # Keep the enclosure independent of platform libm accuracy. At |theta| <= pi
    # the 69th Taylor remainder is below 1e-63. Decimal arithmetic here has 55
    # significant digits. Rounding the final coefficients to double dominates.
    with localcontext() as context:
        context.prec = 55
        n = [Decimal(x) for x in axis]
        length = sum(x*x for x in n).sqrt()
        n = [x / length for x in n]
        pi = Decimal("3.14159265358979323846264338327950288419716939937510582097494")
        deg = Decimal(angle) % 360
        if deg > 180:
            deg -= 360
        elif deg < -180:
            deg += 360
        theta = deg * pi / 180
        negative_square = -theta * theta
        sine, cosine = theta, Decimal(1)
        term_s, term_c = sine, cosine
        for k in range(1, 36):
            term_s *= negative_square / (2*k * (2*k+1))
            term_c *= negative_square / ((2*k-1) * 2*k)
            sine += term_s
            cosine += term_c
        rows = []
        for i in range(3):
            row = []
            for j in range(3):
                cross = 0 if i == j else n[3-i-j] * (1 if i == (j+1) % 3 else -1)
                value = int(i == j)*cosine + (1-cosine)*n[i]*n[j] + sine*cross
                if axial is not None and axial in (i, j):
                    value = int(i == j)
                row.append(Fraction(float(value)))
            rows.append(tuple(row))
    return tuple(rows), Fraction(1, 1 << 49)


class _SweepWindow:
    def __init__(self, moving, fixed, axis, axial, low, high, radial_spans):
        self.moving, self.fixed = moving, fixed
        self.axial = axial
        self.mid = low + (high - low) / 2
        self.rotation, self.roundoff = _mid_rotation(axis, self.mid, axial)
        # Chord <= arc length, and no point travels further than a diameter
        # from its midpoint position. The rational 22/7 is an upper bound on pi.
        half = max(Fraction(high)-Fraction(self.mid), Fraction(self.mid)-Fraction(low))
        self.travel = min(2, half * Fraction(22, 7*180))
        self.cache = {}
        self.radial_spans = radial_spans
        self.radial_prunes = 0

    def radial_span(self, cover, node):
        if node not in self.radial_spans:
            bounds = cover.geometry(node)
            extents = [(lo, hi) for i, (lo, hi) in enumerate(zip(*bounds)) if i != self.axial]
            near = sum(max(lo, -hi, 0)**2 for lo, hi in extents)
            far = sum(max(abs(lo), abs(hi))**2 for lo, hi in extents)
            self.radial_spans[node] = near, far
        return self.radial_spans[node]

    def bounds(self, node):
        if node not in self.cache:
            first, last = self.moving.geometry(node)
            radius = sum(max(abs(lo), abs(hi)) for i, (lo, hi) in enumerate(zip(first, last)) if i != self.axial)
            error = radius * self.roundoff
            displacement = radius * self.travel
            low, high = rotate_bounds(self.rotation, first, last)
            def envelope(pad):
                return (tuple(v-pad if i != self.axial else v for i, v in enumerate(low)),
                        tuple(v+pad if i != self.axial else v for i, v in enumerate(high)))
            self.cache[node] = envelope(error + displacement), envelope(error), error, displacement
        return self.cache[node]

    def pair(self, a, b, mid_only):
        if self.axial is not None:
            near_a, far_a = self.radial_span(self.moving, a)
            near_b, far_b = self.radial_span(self.fixed, b)
            if far_a < near_b or far_b < near_a:
                self.radial_prunes += 1
                return "clear"
        swept, midpoint, error, displacement = self.bounds(a)
        low_a, high_a = midpoint if mid_only else swept
        low_b, high_b = self.fixed.geometry(b)
        if any(ua < lb or ub < la for la, ua, lb, ub in zip(low_a, high_a, low_b, high_b)):
            return "clear"
        if a.children or b.children:
            return "expand"
        if a.solid is None or b.solid is None:
            return "unresolved"
        # The origin is inside B - A iff the two box interiors overlap.
        # Its distance to every supporting facet must exceed the motion error
        # to keep that conclusion throughout the window. Box-face normals and
        # edge cross products include every possible facet normal of B - A.
        original = self.moving.oriented_box(a)
        moving = OrientedBox(rotate_vector(self.rotation, original.origin),
                             tuple(rotate_vector(self.rotation, edge) for edge in original.edges))
        fixed = self.fixed.oriented_box(b)
        return _solid_relation(moving, fixed, self.axial, error, displacement)


def _solid_relation(a, b, axial, error, travel):
    continuous = sample = True
    directions = (*a.normals, *b.normals, *(_cross(x, y) for x in a.edges for y in b.edges))
    for n in directions:
        if not any(n):
            continue
        reverse = tuple(-v for v in n)
        overlap = min(_dot(n, _sub(a.support(n), b.support(reverse))),
                      _dot(n, _sub(b.support(n), a.support(reverse))))
        weight = sum(abs(v) for i, v in enumerate(n) if i != axial)
        sweep_guard = weight * (error + travel)
        if overlap < -sweep_guard:
            return "clear"
        if overlap <= weight * error:
            sample = False
        if overlap <= sweep_guard:
            continuous = False
    if continuous:
        return "overlap"
    return "sample" if sample else "unresolved"


def _children(window, a, b, solids_only):
    split_a = not b.children or (a.children and window.moving.width / (1 << a.depth)
                                 >= window.fixed.width / (1 << b.depth))
    children = a.children if split_a else b.children
    return [(c, b) if split_a else (a, c) for c in sorted(children, key=lambda n: n.solid is not None)
            if not solids_only or c.solid is not None]


def rotation_parameters(axis, pivot_m, angle_range_deg, angular_tolerance_deg):
    axis_angle_rotation(axis, 0)
    if isinstance(axis, str):
        axis = tuple(int(axis == name) for name in "xyz")
    if not isinstance(pivot_m, (list, tuple)) or len(pivot_m) != 3 or not all(map(finite_number, pivot_m)):
        raise WorldError("pivot_m requires three finite world coordinates")
    if (not isinstance(angle_range_deg, (list, tuple)) or len(angle_range_deg) != 2
            or not all(finite_number(v) and abs(v) <= 36000 for v in angle_range_deg)
            or abs(angle_range_deg[1] - angle_range_deg[0]) > 360):
        raise WorldError("angle_range_deg must span at most 360 degrees within ?36000 degrees")
    if not finite_number(angular_tolerance_deg) or not 0 < angular_tolerance_deg <= 360:
        raise WorldError("angular_tolerance_deg must be greater than zero and at most 360")
    return dict(axis=tuple(axis), pivot_m=tuple(pivot_m), angle_range_deg=tuple(angle_range_deg),
                angular_tolerance_deg=angular_tolerance_deg)


def page_budgets(max_pairs, max_intervals, focus_angle_deg):
    if type(max_pairs) is not int or not 1 <= max_pairs <= 65536:
        raise WorldError("max_pairs must be between 1 and 65536")
    if type(max_intervals) is not int or not 1 <= max_intervals <= 4096:
        raise WorldError("max_intervals must be between 1 and 4096")
    if focus_angle_deg is not None and (not finite_number(focus_angle_deg) or abs(focus_angle_deg) > 36000):
        raise WorldError("focus_angle_deg must be a finite angle within ?36000 degrees")


def rotation_cover(tree, walk, pose, pivot):
    origin = tuple(Fraction(s) - Fraction(p) for s, p in zip(pose[1], pivot))
    cover = CellCover(tree, walk, (pose[0], origin))
    cover.leaf_states = {(c["depth"], c["morton"]): c["state"] for c in walk["cells"]}
    return cover


def _cell_address(cover, node):
    return {"depth": node.depth, "morton": node.morton,
            "state": "mixed" if node.children else cover.leaf_states.get((node.depth, node.morton), "unread"),
            "width_m": float(cover.width / (1 << node.depth))}


def _merge_intervals(items):
    merged = []
    for lo, hi in sorted(items):
        if merged and lo <= merged[-1][1]:
            merged[-1][1] = max(hi, merged[-1][1])
        else:
            merged.append([lo, hi])
    return merged


class _AngleTask:
    """Unexamined pairs and ambiguous leaves partition the remaining sweep candidates."""
    def __init__(self, lo, hi, candidates):
        self.lo, self.hi = lo, hi
        self.candidates = candidates
        self.window = None
        self.pending = None
        self.ambiguous = []
        self.probe = []
        self.probes_used = self.swept_tests = 0
        self.has_witness = False

    def open(self, sweep):
        if self.window is None:
            self.window = _SweepWindow(sweep.moving, sweep.fixed, sweep.axis, sweep.axial,
                                       self.lo, self.hi, sweep.radial_spans)
            self.pending = list(self.candidates)
            # Searching solid descendants at the midpoint finds a collision witness quickly.
            # It cannot remove candidates for the whole angular interval.
            self.probe = [(a, b) for a, b in self.candidates
                          if (a.children or b.children) and a.solid and b.solid]
            self.candidates = ()


class RotationSweep:
    def __init__(self, moving, fixed, *, axis, pivot_m, angle_range_deg, angular_tolerance_deg,
                 separation_proof=None):
        self.moving, self.fixed = moving, fixed
        self.axis, self.pivot = axis, pivot_m
        active = [i for i, x in enumerate(axis) if x]
        self.axial = active[0] if len(active) == 1 else None
        self.tolerance = angular_tolerance_deg
        self.angles = angle_range_deg
        self.radial_spans = {}
        self.pending = deque()
        self.clear, self.overlap, self.limits, self.witnesses = [], [], [], []
        self.total_tests = self.radial_prunes = 0
        self.next_boundary = 0
        self.separation_proof = separation_proof
        lo, hi = sorted(self.angles)
        if moving.root and fixed.root and separation_proof is None:
            self.pending.append(_AngleTask(lo, hi, [(moving.root, fixed.root)]))
        else:
            self.clear.append([lo, hi])

    def _split(self, job):
        remaining = tuple(job.pending + job.ambiguous)
        for lo, hi in ((job.lo, job.window.mid), (job.window.mid, job.hi)):
            self.pending.append(_AngleTask(lo, hi, remaining))

    def _process(self, job, budget):
        job.open(self)
        window = job.window
        can_split = job.hi - job.lo > self.tolerance and job.lo < window.mid < job.hi
        for used in range(1, budget + 1):
            probing = bool(job.probe)
            if probing:
                a, b = job.probe.pop()
                job.probes_used += 1
            else:
                a, b = job.pending.pop()
                job.swept_tests += 1
            before = window.radial_prunes
            state = window.pair(a, b, probing)
            self.radial_prunes += window.radial_prunes - before
            if state == "expand":
                stack = job.probe if probing else job.pending
                stack.extend(_children(window, a, b, probing))
            elif not probing and state != "clear":
                job.ambiguous.append((a, b))
            if state in ("sample", "overlap"):
                witness = {"angle_deg": window.mid, "moving": _cell_address(self.moving, a),
                           "fixed": _cell_address(self.fixed, b)}
                if not job.has_witness:
                    self.witnesses.append(witness)
                    job.has_witness = True
                if state == "overlap":
                    self.overlap.append([job.lo, job.hi])
                    return used
                job.probe.clear()
                if can_split:
                    self._split(job)
                    return used
            if job.probes_used >= 256:
                job.probe.clear()
            if not job.pending:
                if not job.ambiguous:
                    self.clear.append([job.lo, job.hi])
                elif can_split:
                    self._split(job)
                else:
                    a, b = job.ambiguous[0]
                    left, right = _cell_address(self.moving, a), _cell_address(self.fixed, b)
                    states = {left["state"], right["state"]}
                    action = ("increase_max_nodes_for_unread_regions" if "unread" in states
                              else "refine_boundary_occupancy" if states != {"solid"}
                              else "narrow_angle_or_resolve_boundary_contact")
                    travel = window.bounds(a)[3]
                    upper = float(travel)
                    if upper < travel:
                        upper = nextafter(upper, inf)
                    self.limits.append({"angle_interval_deg": [job.lo, job.hi], "moving": left, "fixed": right,
                                        "candidate_leaf_pairs": len(job.ambiguous), "next_action": action,
                                        "midpoint_motion_upper_m": upper})
                return used
            # Split a broad swept envelope before exhaustively enumerating the leaves.
            # Children inherit just the unexamined and ambiguous pairs, including any sample.
            if can_split and job.swept_tests >= 64:
                self._split(job)
                return used
        self.pending.appendleft(job)
        return budget

    def _take_window(self, focus):
        if focus is None and self.clear and self.witnesses:
            # Search between a proved-free angle and a penetration witness on either side.
            # The bracket is a scheduling hint; other unresolved angles still participate in coverage.
            first = min(w["angle_deg"] for w in self.witnesses)
            last = max(w["angle_deg"] for w in self.witnesses)
            before = max((hi for _, hi in self.clear if hi <= first), default=None)
            after = min((lo for lo, _ in self.clear if lo >= last), default=None)
            brackets = [(lo, hi) for lo, hi in ((before, first), (last, after)) if lo is not None and hi is not None]
            if brackets:
                lo, hi = brackets[self.next_boundary % len(brackets)]
                self.next_boundary += 1
                if any(job.lo < hi and lo < job.hi for job in self.pending):
                    focus = lo + (hi-lo)/2
        if focus is None:
            return self.pending.popleft()
        nearest = min((max(job.lo-focus, focus-job.hi, 0), i) for i, job in enumerate(self.pending))[1]
        self.pending.rotate(-nearest)
        job = self.pending.popleft()
        self.pending.rotate(nearest)
        return job

    def advance(self, max_pairs, max_intervals, focus_angle_deg=None):
        tests = windows = 0
        visited = []
        while self.pending and tests < max_pairs and windows < max_intervals:
            job = self._take_window(focus_angle_deg)
            if len(visited) < 8:
                visited.append([job.lo, job.hi])
            tests += self._process(job, max_pairs-tests)
            windows += 1
        self.total_tests += tests
        unresolved = _merge_intervals([job.lo, job.hi] for job in self.pending)
        unresolved = _merge_intervals([*unresolved, *(x["angle_interval_deg"] for x in self.limits)])
        frontier = []
        for job in islice(self.pending, 4):
            a, b = (job.candidates or job.probe or job.pending)[-1]
            frontier.append({"angle_interval_deg": [job.lo, job.hi], "moving": _cell_address(self.moving, a),
                             "fixed": _cell_address(self.fixed, b)})
        reason = ("disjoint_swept_occupied_envelopes" if self.separation_proof is not None else
                  "group_pair_budget_reached" if self.pending and max_pairs == 0 else
                  "pair_budget_reached" if self.pending and tests == max_pairs else
                  "interval_budget_reached" if self.pending else
                  "cell_or_angular_resolution_limit" if self.limits else "angular_coverage_complete")
        return {"status": "blocked" if self.witnesses else "unresolved" if unresolved else "clear",
                **({"separation_proof": self.separation_proof} if self.separation_proof is not None else {}),
                "axis": list(self.axis), "pivot_m": list(self.pivot), "angle_range_deg": list(self.angles),
                "reference_angle_deg": 0, "angular_tolerance_deg": self.tolerance,
                "clear_intervals_deg": _merge_intervals(self.clear), "overlap_intervals_deg": _merge_intervals(self.overlap),
                "unresolved_intervals_deg": unresolved, "overlap_witnesses": list(self.witnesses),
                "pair_tests": tests, "pair_tests_total": self.total_tests, "interval_tests": windows,
                "visited_intervals_preview_deg": visited, "pending_windows": len(self.pending),
                "pending_pair_examples": frontier,
                "resolution_limit_count": len(self.limits), "resolution_examples": self.limits[:8],
                "radial_pruned_pairs": self.radial_prunes, "stop_reason": reason}


def check_cell_rotation(tree_a, walk_a, pose_a, tree_b, walk_b, pose_b, *, axis, pivot_m, angle_range_deg,
                        angular_tolerance_deg=1, max_intervals=64, max_pairs=256, focus_angle_deg=None):
    """Bound every angle swept from the current snapshot pose at zero degrees."""
    options = rotation_parameters(axis, pivot_m, angle_range_deg, angular_tolerance_deg)
    page_budgets(max_pairs, max_intervals, focus_angle_deg)
    move = rotation_cover(tree_a, walk_a, pose_a, pivot_m)
    fixed = rotation_cover(tree_b, walk_b, pose_b, pivot_m)
    return RotationSweep(move, fixed, **options).advance(max_pairs, max_intervals, focus_angle_deg)
