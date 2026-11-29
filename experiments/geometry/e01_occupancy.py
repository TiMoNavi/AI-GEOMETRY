"""E01: point membership from a single intersection bit versus fresh observations."""

from fractions import Fraction
from hashlib import sha256
from itertools import product
import random
from struct import Struct


# Three signed cell indices, width in millimetres, one intersection flag.
PACKET = Struct(">iiiHB")
WIDTH = 10
CENTER = (5, 5, 5)
QUERY = (7, 5, 5)
SEED = 20261126
LEVELS = range(6)


def distance_range_sq(low, width):
    near = [max(a - c, c - (a + width), 0) for a, c in zip(low, CENTER)]
    far = [max(abs(a - c), abs(a + width - c)) for a, c in zip(low, CENTER)]
    return sum(x*x for x in near), sum(x*x for x in far)


def encode(radius):
    low, _ = distance_range_sq((0, 0, 0), WIDTH)
    return PACKET.pack(0, 0, 0, WIDTH, low <= radius**2)


def copied_path(packet, point):
    """Only inputs available to the coarse solver; copy the bit down the query path."""
    x, y, z, width, bit = PACKET.unpack(packet)
    low = tuple(i * width for i in (x, y, z))
    for level in LEVELS:
        h = Fraction(width, 2**level)
        cell = tuple(origin + ((p - origin) // h) * h for p, origin in zip(point, low))
        yield level, cell, h, bit


def observed(cell, width, radius):
    near, far = distance_range_sq(cell, width)
    if near > radius**2:
        return "outside"
    if far <= radius**2:
        return "inside"
    return "undetermined"


def main():
    radii = [1, 3]
    packets = {r: encode(r) for r in radii}
    random.Random(SEED).shuffle(radii)
    order = [list(copied_path(packets[r], QUERY)) for r in radii]
    reverse = [list(copied_path(packets[r], QUERY)) for r in reversed(radii)]
    assert packets[1] == packets[3] and order == reverse and order[0] == order[1]
    print(f"E01 | mm | seed={SEED} | evaluated order={radii}, then reversed")
    print(f"centre={CENTER}, query={QUERY}, levels=0..5, exact rational bounds")
    print(f"r=1 and r=3: identical {PACKET.size} bytes {packets[1].hex()}")
    print(f"sha256={sha256(packets[1]).hexdigest()}")

    answers = []
    for r in sorted(radii):
        # Independent point oracle: no occupancy bit or cell distance range.
        dsq = sum((q - c)**2 for q, c in zip(QUERY, CENTER))
        truth = "inside" if dsq <= r*r else "outside"
        answers.append(truth)
        corners_inside = sum(sum((a - c)**2 for a, c in zip(corner, CENTER)) <= r*r
                             for corner in product((0, WIDTH), repeat=3))
        assert corners_inside == 0
        print(f"r={r}: dist^2={dsq}, r^2={r*r}, analytic={truth}, corners inside=0/8")
        print("level width_mm child_lower_mm propagated_bit coarse_point_answer resampled")
        for level, cell, width, bit in copied_path(packets[r], QUERY):
            coarse = "undetermined" if bit else "outside"
            fresh = observed(cell, width, r)
            assert fresh in ("undetermined", truth)
            print(level, str(width), ",".join(map(str, cell)), bit, coarse, fresh)
        assert fresh == truth
    assert answers == ["outside", "inside"]
    print("Forced inside or forced outside is wrong in 1/2 cases at every copied level.")
    print("The intersection bit permits undetermined. Fresh analytic observations resolve both.")


if __name__ == "__main__":
    main()
