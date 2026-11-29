"""Boolean operations on spatial selections within one octree address space."""

from ...core.errors import WorldError
from .cell_selection import normalize_regions


def _emit_run(result, start, end, max_depth, limit):
    # Eight aligned sibling spans combine into their parent. Emit the largest
    # aligned power of eight that fits, so depth-17 operations stay sparse.
    while start < end:
        if len(result) >= limit:
            raise WorldError("cell selection exceeds max_regions")
        levels = ((end - start).bit_length() - 1) // 3
        if start:
            trailing_zero_bits = (start & -start).bit_length() - 1
            levels = min(levels, trailing_zero_bits // 3)
        result.append({"depth": max_depth - levels, "morton": start >> (3 * levels)})
        start += 1 << (3 * levels)


def combine_regions(left, right, max_depth, operation, *, max_regions=65536):
    """Return canonical spatial addresses for union, intersection or left-minus-right.

    Each Morton prefix is a contiguous half-open interval at the finest depth.
    Sweep the interval endpoints and decompose only selected runs into octants.
    This operation uses addresses alone and does not query occupancy.
    """
    accepted = {"union": {1, 2, 3}, "intersection": {3}, "difference": {1}}
    if not isinstance(operation, str) or operation not in accepted:
        raise WorldError("operation must be union, intersection or difference")
    if type(max_regions) is not int or max_regions < 0:
        raise WorldError("max_regions must be a non-negative integer")

    toggles = {}
    for selection, bit in ((left, 1), (right, 2)):
        for region in normalize_regions(selection, max_depth):
            shift = 3 * (max_depth - region["depth"])
            start = region["morton"] << shift
            end = (region["morton"] + 1) << shift
            for endpoint in (start, end):
                toggles[endpoint] = toggles.get(endpoint, 0) ^ bit

    result = []
    included_states = accepted[operation]
    membership = 0
    run_start = None
    for endpoint, bits in sorted(toggles.items()):
        membership ^= bits
        if membership in included_states:
            if run_start is None:
                run_start = endpoint
        elif run_start is not None:
            _emit_run(result, run_start, endpoint, max_depth, max_regions)
            run_start = None
    return sorted(result, key=lambda region: (region["depth"], region["morton"]))
