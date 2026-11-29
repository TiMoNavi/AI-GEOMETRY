"""Rigid registration and insertion of an analytic three-dowel woodworking fixture."""

from contextlib import closing
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.world import read_json
from angrid.geometry.assets.voxel_assets import _decode_morton, _morton_path
from angrid.geometry.editing.cell_asset import CellAssetBuilder


HOLES = [(1, 1), (4, 1), (1, 3)]


def asset(name, origin, depth, pitch, cells):
    builder = CellAssetBuilder({"origin_m": origin, "max_depth": depth, "root_size_m": pitch * 2**depth}, 4096)
    for xyz in cells:
        builder.add_leaf(depth, _morton_path(xyz, depth), "solid")
    return builder.asset(name, {"format": "analytic_fixture_cells"})


def perforated_plate(holes):
    return asset("plate", [0, 0, 0], 3, .125,
                 [(x, y, 1) for x, y in product(range(6), range(5)) if (x, y) not in holes])


def dowel_board():
    pins = [(2*x, 2*y, 0) for x, y in HOLES]
    board = [(x, y, 1) for x, y in product(range(2, 9), range(2, 7))]
    # Each .0625 m square dowel is centered in its .125 m opening.
    return asset("board", [.03125, .03125, 0], 4, .0625, [*pins, *board])


def reaches_xy_boundary(region):
    depth = region["depth"]
    x, y, _ = _decode_morton(region["morton"], depth)
    return x in (0, 2**depth - 1) or y in (0, 2**depth - 1)


class CellFixtureChainTests(unittest.TestCase):
    def call(self, session, name, **args):
        reply = session.invoke(name, args, expected_revision=session.revision)
        self.assertEqual(reply["status"], "ok", reply.get("error"))
        return reply["result"]

    def place(self, session, entity, manifest, translation):
        session._store.put_asset(manifest["asset_ref"], manifest)
        self.call(session, "instantiate_geometry_asset", entity_id=entity, asset_ref=manifest["asset_ref"],
                  translation_m=translation, base_version=session.world["version"])
        return {"entity_id": entity, "part_id": manifest["parts"][0]["part_id"]}

    def slice_features(self, session, part, height, occupancy):
        grouped = self.call(session, "geometry-group-cells", selection=part, state=occupancy, slice_m=height)
        self.assertTrue(grouped["complete"])
        features = []
        for component in grouped["components"]:
            selection = component["selection"]
            if occupancy == "empty" and any(reaches_xy_boundary(r) for r in selection["regions"]):
                continue
            features.append({"selection": selection, "occupancy": occupancy})
        self.assertEqual(len(features), 3)
        return features

    def test_match_transform_insert_seat_and_reopen(self):
        with TemporaryDirectory() as folder:
            path = Path(folder, "fixture.sqlite")
            with closing(Session(read_json(EMPTY_WORLD), db_path=path)) as session, patch.object(
                    session._store, "surface_bytes", side_effect=AssertionError("surface read")):
                board = self.place(session, "three-dowels", dowel_board(), [0, 0, .5625])
                plate = self.place(session, "drilled-plate", perforated_plate(HOLES), [0, 0, 0])
                wrong = [*HOLES[:2], (2, 3)]
                wrong_plate = self.place(session, "wrong-pitch", perforated_plate(wrong), [0, 0, 2])
                fixed_ids = [plate["entity_id"], wrong_plate["entity_id"]]
                self.call(session, "geometry-rotate", ids=fixed_ids, axis="z", angle_deg=90,
                          pivot_m=[0, 0, 0], base_version=session.world["version"])
                self.call(session, "translate", ids=fixed_ids, delta=[1, 0, 0], unit="m",
                          base_version=session.world["version"])
                # Only the two local section heights and the world insertion axis
                # are supplied. Infer the feature addresses from connected cells.
                pins = self.slice_features(session, board, .03125, "solid")
                found_holes = self.slice_features(session, plate, .1875, "empty")
                holes = [found_holes[i] for i in (2, 0, 1)]
                bad_holes = self.slice_features(session, wrong_plate, .1875, "empty")
                rejected = self.call(session, "geometry-match-cell-features", moving=pins, fixed=bad_holes,
                                     tolerance_m=.001)
                self.assertEqual(rejected["status"], "excluded")
                fit = self.call(session, "geometry-match-cell-features", moving=pins, fixed=holes, tolerance_m=0)
                candidate, = fit["candidates"]
                self.assertEqual(candidate["target_indices"], [1, 2, 0])
                self.assertEqual(candidate["residual_intervals_m"], [[0, 0]] * 3)
                self.assertEqual((candidate["rotation_deg"], candidate["translation_m"]), (90, [1, 0, 0]))
                self.call(session, "geometry-rotate", ids=[board["entity_id"]], axis=candidate["axis"],
                          angle_deg=candidate["rotation_deg"], pivot_m=candidate["pivot_m"],
                          base_version=session.world["version"])
                self.call(session, "translate", ids=[board["entity_id"]], delta=candidate["translation_m"],
                          unit="m", base_version=session.world["version"])
                fitted = self.call(session, "geometry-match-cell-features", moving=pins, fixed=holes, tolerance_m=0)
                aligned, = fitted["candidates"]
                self.assertEqual(aligned["rotation_deg"], 0)
                self.assertEqual(aligned["translation_m"], [0, 0, 0])
                self.assertEqual(aligned["residual_intervals_m"], [[0, 0]] * 3)
                sweep_args = {"moving": [board], "obstacles": [plate], "delta_m": [0, 0, -.375], "max_pairs": 65536}
                before = session.world["version"]
                sweep = self.call(session, "motion-check-cell-translation", **sweep_args)
                self.assertEqual(session.world["version"], before)
                self.assertEqual(sweep["source_triangle_reads"], 0)
                self.assertEqual(sweep["status"], "clear")
                pair, = sweep["pairs"]
                self.assertEqual(pair["definite_overlap_intervals"], [])
                self.assertEqual(pair["possible_overlap_intervals"], [])
                self.assertEqual(pair["definite_contact_intervals"][0]["range_t"], [1, 1])
                witness = pair["end_face_contact_witness"]
                self.assertEqual(witness["fixed_to_moving_normal"], [0, 0, 1])
                self.assertEqual(witness["area_m2"], 1/512)

                # A chip suspended across the middle of the path clears both endpoints.
                # It is queried as a separate stationary obstacle in this counterexample.
                chip_asset = asset("chip", [0, 0, 0], 0, .0625, [(0, 0, 0)])
                chip = self.place(session, "chip", chip_asset, [.78125, .15625, .375])
                blocked = self.call(session, "motion-check-cell-translation", **{**sweep_args, "obstacles": [plate, chip]})
                self.assertEqual(blocked["status"], "blocked")
                chip_pair = blocked["pairs"][1]
                self.assertEqual(chip_pair["end_status"], "clear")
                impact, = chip_pair["definite_overlap_intervals"]
                self.assertEqual(impact["exact_range_t"], ["1/3", "5/6"])
                self.assertFalse(impact["lower_inclusive"] or impact["upper_inclusive"])
                self.call(session, "history_undo")
                self.assertFalse(any(e["id"] == "chip" for e in session.world["entities"]))
                self.call(session, "translate", ids=[board["entity_id"]], delta=sweep_args["delta_m"], unit="m",
                          base_version=session.world["version"])
            with closing(Session(read_json(EMPTY_WORLD), db_path=path)) as reopened, patch.object(
                    reopened._store, "surface_bytes", side_effect=AssertionError("surface read after reopen")):
                seated = self.call(reopened, "motion-check-cell-translation",
                                   **{**sweep_args, "delta_m": [0, 0, 0]})
                self.assertEqual(seated["status"], "clear")
                self.assertEqual(seated["pairs"][0]["end_face_contact_witness"]["area_m2"], witness["area_m2"])
                def local_cell(feature):
                    selection = feature["selection"]
                    return self.call(reopened, "resolve_region", entity_id=selection["entity_id"],
                                     part_id=selection["part_id"], **selection["regions"][0])

                for pin, index in zip(pins, candidate["target_indices"]):
                    material, void = local_cell(pin), local_cell(holes[index])
                    self.assertEqual(material["node"]["state"], "solid")
                    self.assertEqual(void["node"]["state"], "empty")
                    dowel, hole = material["world_bounds_m"], void["world_bounds_m"]
                    for i in (0, 1):
                        self.assertEqual(dowel["min"][i] - hole["min"][i], .03125)
                        self.assertEqual(hole["max"][i] - dowel["max"][i], .03125)
                    self.assertEqual(hole["max"][2] - dowel["min"][2], .0625)
