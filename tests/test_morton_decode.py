"""Morton addresses used in octree geometry and spatial evidence."""

from itertools import product
from random import Random

from angrid.geometry.assets.voxel_assets import MAX_OCTREE_DEPTH, _decode_morton


def encode_coordinates(point):
    """Independent arithmetic encoder, accumulating base-eight octant digits."""
    x, y, z = point
    address = 0
    place = 1
    while x or y or z:
        address += place * (x % 2 + 2 * (y % 2) + 4 * (z % 2))
        x, y, z = x // 2, y // 2, z // 2
        place *= 8
    return address


def test_all_low_depth_addresses():
    for depth in range(5):
        for point in product(range(2 ** depth), repeat=3):
            assert _decode_morton(encode_coordinates(point), depth) == list(point)


def test_axis_order_at_every_bit_and_mixed_deep_addresses():
    rng = Random(1957)
    for depth in range(1, MAX_OCTREE_DEPTH + 1):
        for bit in range(depth):
            for axis in range(3):
                point = [0, 0, 0]
                point[axis] = 2 ** bit
                assert _decode_morton(8 ** bit * 2 ** axis, depth) == point
        side = 2 ** depth
        for _ in range(96):
            point = [rng.randrange(side) for _ in range(3)]
            assert _decode_morton(encode_coordinates(point), depth) == point
        assert _decode_morton(8 ** depth - 1, depth) == [side - 1] * 3


def test_address_ignores_bits_above_depth_and_returns_independent_coordinates():
    for depth in range(MAX_OCTREE_DEPTH + 1):
        point = [value % (2 ** depth) for value in (81435, 31688, 95710)]
        code = encode_coordinates(point)
        for high in (-1, 1, 8 ** 100):
            address = high * 8 ** depth + code
            result = _decode_morton(address, depth)
            assert result == point
            result[0] = -1
            assert _decode_morton(address, depth) == point
