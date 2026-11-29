from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from angrid.generators import (
    CHAIR_INPUT_SCHEMA,
    ChairParameters,
    connected_component_count,
    generate_chair,
    generate_chair_asset,
    iter_voxels,
    read_chair_asset,
    write_chair_asset,
)
from angrid.core.errors import WorldError
from angrid.core.world import load_world


EMPTY_WORLD = Path(__file__).resolve().parents[1] / "examples" / "m1" / "empty.json"


class ChairGeneratorTests(unittest.TestCase):
    def test_default_chair_has_six_parts_exact_bounds_and_expected_volume(self):
        asset = generate_chair()
        self.assertEqual(asset["asset_format"], 1)
        self.assertEqual(asset["generator"], {"name": "angrid.generators.chair", "version": 1})
        self.assertEqual(asset["object"]["bounds_m"],
                         {"min": [0.0, 0.0, 0.0], "max": [.4, .4, .8]})
        self.assertAlmostEqual(asset["object"]["volume_m3"], .019)
        self.assertEqual(asset["voxel_grid"]["cell_size_m"], .025)
        self.assertEqual(asset["voxel_grid"]["dimensions"], [16, 16, 32])
        self.assertEqual(asset["voxel_grid"]["voxel_count"], 1216)
        self.assertEqual([part["part_id"] for part in asset["parts"]], [
            "seat", "back", "leg_front_left", "leg_front_right", "leg_back_left", "leg_back_right",
        ])
        self.assertEqual(connected_component_count(asset), 1)

    def test_two_resolutions_cover_identical_physical_voxels(self):
        coarse = generate_chair(ChairParameters(voxel_size_m=.025))
        fine = generate_chair(ChairParameters(voxel_size_m=.0125))
        self.assertEqual(coarse["voxel_grid"]["voxel_count"], 1216)
        self.assertEqual(fine["voxel_grid"]["voxel_count"], 9728)
        self.assertEqual(coarse["object"]["bounds_m"], fine["object"]["bounds_m"])
        self.assertAlmostEqual(coarse["object"]["volume_m3"], fine["object"]["volume_m3"])
        coarse_cells = set(iter_voxels(coarse))
        fine_cells = set(iter_voxels(fine))
        expanded = {(2 * x + dx, 2 * y + dy, 2 * z + dz)
                    for x, y, z in coarse_cells for dx in (0, 1) for dy in (0, 1) for dz in (0, 1)}
        self.assertEqual(fine_cells, expanded)
        self.assertEqual(connected_component_count(fine), 1)

    def test_parts_have_stable_distinct_cells_and_expected_individual_counts(self):
        asset = generate_chair()
        expected = {"seat": 512, "back": 448, "leg_front_left": 64, "leg_front_right": 64,
                    "leg_back_left": 64, "leg_back_right": 64}
        cells = []
        for part_id, count in expected.items():
            part_cells = list(iter_voxels(asset, part_id))
            self.assertEqual(len(part_cells), count)
            self.assertEqual(asset["parts"][[p["part_id"] for p in asset["parts"]].index(part_id)]
                             ["geometry"]["voxel_count"], count)
            self.assertEqual(len(part_cells), len(set(part_cells)))
            cells.extend(part_cells)
        self.assertEqual(len(cells), len(set(cells)))
        self.assertEqual(len(cells), sum(expected.values()))

    def test_generation_is_deterministic_and_leaves_world_unchanged(self):
        world = load_world(EMPTY_WORLD)
        original = deepcopy(world)
        first = generate_chair_asset({"object_id": "chair-1", "voxel_size_m": .025})
        second = generate_chair_asset({"voxel_size_m": .025, "object_id": "chair-1"})
        self.assertEqual(first, second)
        self.assertTrue(first["asset_ref"].startswith("sha256:"))
        whole_metres = {"width_m": 1, "depth_m": 1, "height_m": 2, "seat_bottom_m": .5,
                        "seat_thickness_m": .5, "leg_width_m": .5, "back_thickness_m": .5,
                        "voxel_size_m": .5}
        float_metres = {key: float(value) for key, value in whole_metres.items()}
        self.assertEqual(generate_chair(ChairParameters(**whole_metres)),
                         generate_chair(ChairParameters(**float_metres)))
        self.assertEqual(world, original)

    def test_asset_manifest_round_trips_with_atomic_writer(self):
        asset = generate_chair()
        with TemporaryDirectory() as temp:
            path = Path(temp) / "chair.json"
            write_chair_asset(path, asset)
            self.assertEqual(read_chair_asset(path), asset)
            parsed = generate_chair_asset(output_path=path)
            self.assertEqual(read_chair_asset(path), parsed)

    def test_invalid_or_off_grid_dimensions_are_rejected_without_rounding(self):
        for parameters in (
            ChairParameters(width_m=.401),
            ChairParameters(seat_bottom_m=0.0),
            ChairParameters(leg_width_m=.425),
            ChairParameters(back_thickness_m=.45),
            ChairParameters(height_m=.45),
            ChairParameters(voxel_size_m=0.0),
            ChairParameters(width_m=True),
            ChairParameters(width_m=10, depth_m=10, height_m=10, voxel_size_m=.025),
            ChairParameters(width_m=1e308, voxel_size_m=1e-300),
        ):
            with self.subTest(parameters=parameters), self.assertRaises(WorldError):
                generate_chair(parameters)
        with self.assertRaises(WorldError):
            generate_chair_asset({"unknown_parameter": 1})
        with self.assertRaises(WorldError):
            generate_chair_asset(["not", "an", "object"])
        with self.assertRaises(WorldError):
            next(iter_voxels(generate_chair(), "unknown_part"))

    def test_schema_matches_the_flat_adapter_parameters(self):
        self.assertEqual(CHAIR_INPUT_SCHEMA["type"], "object")
        self.assertFalse(CHAIR_INPUT_SCHEMA["additionalProperties"])
        properties = CHAIR_INPUT_SCHEMA["properties"]
        self.assertEqual(set(properties), set(ChairParameters.__dataclass_fields__) | {"object_id"})
        self.assertTrue(all(properties[name]["exclusiveMinimum"] == 0 for name in ChairParameters.__dataclass_fields__))
        self.assertEqual(properties["voxel_size_m"]["default"], .025)

    def test_tiny_grids_reject_subcell_parts_and_an_oversized_axis_before_allocation(self):
        scale = 1e-12
        tiny = {key: value * scale for key, value in asdict(ChairParameters()).items()}
        # A genuinely aligned chair at this physical scale still has all six parts.
        asset = generate_chair_asset(tiny)
        self.assertEqual(asset["voxel_grid"]["voxel_count"], 1216)
        self.assertGreater(asset["object"]["volume_m3"], 0)
        for override in ({"leg_width_m": tiny["voxel_size_m"] / 10},
                         {"seat_thickness_m": tiny["voxel_size_m"] * 1.125},
                         {"width_m": 1.0, "depth_m": tiny["voxel_size_m"] / 4,
                          "leg_width_m": tiny["voxel_size_m"] / 8,
                          "back_thickness_m": tiny["voxel_size_m"] / 8}):
            with self.subTest(override=override), self.assertRaises(WorldError):
                generate_chair_asset({**tiny, **override})
        for scale in (1e-130, 1e120):
            with self.subTest(scale=scale), self.assertRaises(WorldError):
                generate_chair_asset({key: value * scale for key, value in asdict(ChairParameters()).items()})

    def test_integrity_checks_reject_corrupted_occupancy(self):
        asset = generate_chair()
        corrupted = deepcopy(asset)
        corrupted["parts"][0]["geometry"]["x_runs"][0][3] += 1
        with self.assertRaises(WorldError):
            from angrid.generators import validate_chair_asset
            validate_chair_asset(corrupted)


if __name__ == "__main__":
    unittest.main()
