"""Exercise four geometry tools with a placed, separately persisted voxel cut."""

from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.world import read_json


@contextmanager
def voxel_session(path):
    with closing(Session(read_json(EMPTY_WORLD), db_path=path)) as session:
        with patch.object(session._store, "surface_bytes", side_effect=AssertionError("source surface read")):
            yield session


class CellContestChainTests(unittest.TestCase):
    def call(self, session, name, **args):
        response = session.invoke(name, args, expected_revision=session.revision)
        self.assertEqual(response["status"], "ok", response.get("error"))
        return response["result"]

    def place(self, session, asset_ref, entity_id, translation):
        self.call(session, "instantiate_geometry_asset", base_version=session.world["version"],
                  asset_ref=asset_ref, entity_id=entity_id, translation_m=translation)

    def make_inner_cube(self, session):
        # The six inner layers of the eight-layer plate form [1/8, 7/8]^3.
        asset = self.call(session, "geometry-create-plate", width_m=1, depth_m=1, thickness_m=1,
                          voxel_size_m=.125)
        self.place(session, asset["asset_ref"], "cube", [0, 0, 0])
        root = {"entity_id": "cube", "part_id": "plate", "asset_ref": asset["asset_ref"]}
        inner = self.call(session, "geometry-select-cells", selection=root, depth=3, states=["solid"])
        self.assertTrue(inner["traversal"]["complete"])
        return inner["selection"]

    def test_clipped_selection_reopens_at_its_pose_with_exact_section_and_footprint(self):
        with TemporaryDirectory() as folder:
            db = Path(folder, "contests.sqlite")
            with voxel_session(db) as session:
                inner = self.make_inner_cube(session)
                before = (session.world["version"], session.head, session.revision)
                args = dict(selection=inner, plane_point_m=[0, 0, .5], plane_normal=[0, 0, 1])
                cut = self.call(session, "geometry-clip-cells", **args)
                self.assertEqual(cut["source_triangle_reads"], 0)
                self.assertEqual(cut["bounds_m"], {"min": [.125, .125, .5], "max": [.875] * 3})
                self.assertEqual((session.world["version"], session.head, session.revision),
                                 (before[0], before[1], before[2] + 1))
                repeated = self.call(session, "geometry-clip-cells", **args)
                self.assertEqual(repeated["asset_ref"], cut["asset_ref"])
                self.assertEqual(session.revision, before[2] + 1)

            with voxel_session(db) as session:
                self.place(session, cut["asset_ref"], "upper", [.5, 0, 10])
                shifted_step = session.head
                upper = {"entity_id": "upper", "part_id": "clip", "asset_ref": cut["asset_ref"]}
                self.call(session, "translate", base_version=session.world["version"], ids=["upper"],
                          delta=[-.5, 0, 0], unit="m")

            with voxel_session(db) as session:
                sections = self.call(session, "geometry-find-cell-sections", selection=upper, axis="z",
                                     target_area_m2=.75**2)
                self.assertEqual(sections["coordinate_space"], "asset_local")
                self.assertEqual(sections["status"], "certified")
                band, = sections["bands"]
                self.assertEqual(band["position_range_m"], [.5, .875])
                self.assertEqual((band["lower_inclusive"], band["upper_inclusive"]), (True, False))
                measured = self.call(session, "geometry-measure-cells", selection=upper,
                                     axis="z", slice_m=band["sample_position_m"])
                self.assertEqual(measured["section"]["area_interval_m2"], [.75**2] * 2)
                self.assertEqual(measured["volume_interval_m3"], [.75**2 * .375] * 2)

                pair = dict(subject=upper, container=inner, axis="z")
                shifted = self.call(session, "geometry-compare-cell-footprints", **pair,
                                    branch="main", step=shifted_step)
                self.assertEqual(shifted["coordinate_space"], "world")
                self.assertEqual(shifted["status"], "outside")
                self.assertEqual(shifted["intersection_area_interval_m2"], [.25 * .75] * 2)
                self.assertEqual(shifted["outside_area_interval_m2"], [.5 * .75] * 2)
                aligned = self.call(session, "geometry-compare-cell-footprints", **pair)
                self.assertEqual(aligned["status"], "contained")
                self.assertEqual(aligned["outside_area_interval_m2"], [0, 0])
                self.assertEqual(aligned["intersection_area_interval_m2"], [.75**2] * 2)

                # In the earlier pose the segment lies inside the footprint,
                # 1/4 m from its boundary. After translation it is 1/8 m outside.
                line = dict(selection=upper, axis="z", segment_uv_m=[[1, .375], [1, .625]],
                            threshold_m=.25)
                inside = self.call(session, "geometry-measure-cell-footprint-distance", **line,
                                   branch="main", step=shifted_step)
                outside = self.call(session, "geometry-measure-cell-footprint-distance", **line)
                self.assertEqual(inside["distance_interval_m"], [.25, .25])
                self.assertEqual(inside["threshold_status"], "pass")
                self.assertEqual(outside["distance_interval_m"], [.125, .125])
                self.assertEqual(outside["threshold_status"], "fail")
                for result in (sections, measured, shifted, aligned, inside, outside):
                    self.assertEqual(result["source_triangle_reads"], 0)

    def test_failed_cuts_do_not_publish_an_asset_or_change_the_world(self):
        with TemporaryDirectory() as folder:
            db = Path(folder, "failed-cut.sqlite")
            with voxel_session(db) as session:
                inner = self.make_inner_cube(session)
                before = (session.world["version"], session.head, session.revision)
                args = dict(selection=inner, plane_point_m=[0, 0, .5], plane_normal=[0, 0, 1])
                with patch.object(session._store, "put_asset", side_effect=AssertionError("published failed cut")):
                    for options, reason in (({"max_nodes": 1}, "complete selection"),
                                            ({"max_output_nodes": 1}, "max_output_nodes"),
                                            ({"plane_point_m": [0, 0, .875]}, "empty")):
                        with self.subTest(options=options):
                            failure = session.invoke("geometry-clip-cells", {**args, **options},
                                                     expected_revision=before[2])
                            self.assertEqual(failure["status"], "failed")
                            self.assertIn(reason, failure["error"])
                            self.assertEqual((session.world["version"], session.head, session.revision), before)
            with voxel_session(db) as session:
                self.assertEqual((session.world["version"], session.head, session.revision), before)
                source = self.call(session, "geometry-measure-cells", selection=inner)
                self.assertEqual(source["volume_interval_m3"], [.75**3] * 2)
