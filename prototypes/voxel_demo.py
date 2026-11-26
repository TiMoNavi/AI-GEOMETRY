"""A voxel plate, a cylindrical edit and a straight sweep of an analytic ball.

Run with Python 3.9+ from the repository root: python prototypes/voxel_demo.py
All input lengths are integer millimetres. The demo writes only to stdout.
"""

from dataclasses import dataclass
from math import isqrt


Cell = tuple[int, int, int]
Position = tuple[int, int, int]
HALF_WIDTH = 16
THICKNESS = 4


def radial_bounds(x: int, y: int, step: int) -> tuple[int, int]:
    """Squared nearest and farthest distances from the axis to a cell's XY face."""
    near_x = max(x, -x - step, 0)
    near_y = max(y, -y - step, 0)
    far_x = max(abs(x), abs(x + step))
    far_y = max(abs(y), abs(y + step))
    return near_x * near_x + near_y * near_y, far_x * far_x + far_y * far_y


@dataclass
class Plate:
    step: int
    # Keys are local lower corners. True = certainly solid, False = boundary.
    # Missing cells are empty. All cells have the same cubic side length.
    cells: dict[Cell, bool]
    origin: Position = (0, 0, 0)

    @classmethod
    def solid(cls, step: int):
        if step <= 0 or HALF_WIDTH % step or THICKNESS % step:
            raise ValueError("Grid spacing must tile both half-width and thickness")
        across = range(-HALF_WIDTH, HALF_WIDTH, step)
        return cls(step, {(x, y, z): True for x in across for y in across
                          for z in range(0, THICKNESS, step)})

    def drill(self, radius: int) -> None:
        """Subtract the open interior of a through-cylinder in the local frame."""
        if not 0 < radius < HALF_WIDTH:
            raise ValueError("The hole must fit inside the plate")
        radius_sq = radius * radius
        for cell in list(self.cells):
            x, y, _ = cell
            near, far = radial_bounds(x, y, self.step)
            if far < radius_sq:
                del self.cells[cell]
            elif near < radius_sq:
                self.cells[cell] = False


@dataclass(frozen=True)
class RadialBounds:
    lower_sq: int
    upper_sq: int

    def classify(self, ball_radius: int) -> str:
        radius_sq = ball_radius * ball_radius
        if self.lower_sq > radius_sq:
            return "clear"
        if self.upper_sq < radius_sq:
            return "blocked"
        return "undetermined"

    def margin_text(self, ball_radius: int) -> str:
        # Round outwards to 0.01 mm for display. Decisions use exact squares.
        lower = isqrt(self.lower_sq * 10000)
        upper = isqrt(self.upper_sq * 10000)
        if upper * upper < self.upper_sq * 10000:
            upper += 1
        return f"[{lower / 100 - ball_radius:+.2f}, {upper / 100 - ball_radius:+.2f}]"


def sweep(plate: Plate, start: Position, end: Position, ball_radius: int) -> RadialBounds:
    """Core query. The axial segment spans the plate, so its XY projection suffices."""
    if ball_radius <= 0 or start[:2] != end[:2]:
        raise ValueError("Expected a positive-radius ball on a vertical segment")
    ox, oy, oz = plate.origin
    low, high = sorted((start[2], end[2]))
    if low > oz - ball_radius or high < oz + THICKNESS + ball_radius:
        raise ValueError("The full ball must start and finish outside the plate")
    nearest_possible = nearest_solid = None
    for (x, y, _), solid in plate.cells.items():
        near, _ = radial_bounds(x + ox - start[0], y + oy - start[1], plate.step)
        if nearest_possible is None or near < nearest_possible:
            nearest_possible = near
        if solid and (nearest_solid is None or near < nearest_solid):
            nearest_solid = near
    if nearest_possible is None or nearest_solid is None:
        raise ValueError("This experiment requires at least one certainly solid cell")
    return RadialBounds(nearest_possible, nearest_solid)


def translate(point: Position, delta: Position) -> Position:
    return point[0] + delta[0], point[1] + delta[1], point[2] + delta[2]


def run_case(step: int, hole_radius: int, ball_radius: int) -> str:
    plate = Plate.solid(step)
    start, end = (0, 0, -ball_radius - 1), (0, 0, THICKNESS + ball_radius + 1)
    before = sweep(plate, start, end, ball_radius)
    plate.drill(hole_radius)
    after = sweep(plate, start, end, ball_radius)
    delta = (13, -7, 19)
    plate.origin = translate(plate.origin, delta)
    moved = sweep(plate, translate(start, delta), translate(end, delta), ball_radius)

    # Independent oracle for this centred, straight, cylindrical passage.
    if before != RadialBounds(0, 0) or moved != after:
        raise RuntimeError("Unexpected initial occupancy or translation-dependent result")
    if not after.lower_sq <= hole_radius ** 2 <= after.upper_sq:
        raise RuntimeError("The voxel interval excludes the analytic hole radius")
    status = after.classify(ball_radius)
    print(f"{step:>4}  {hole_radius:>6}  {ball_radius:>6}  "
          f"{before.classify(ball_radius):>8}  {after.margin_text(ball_radius):>16}  "
          f"{status:>12}  {hole_radius - ball_radius:>+6}  pass")
    return status


def main() -> None:
    print("Lengths in mm. R = hole radius, r = ball radius.")
    print("   h       R       r    before    after interval        result   R-r   translated")
    for step in (4, 2, 1):
        results = [run_case(step, radius, 6) for radius in (9, 6, 3)]
        if step == 1 and results != ["clear", "undetermined", "blocked"]:
            raise RuntimeError("Unexpected fine-grid classifications")


if __name__ == "__main__":
    main()
