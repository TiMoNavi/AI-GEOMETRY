from collections import Counter
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from angrid.application.session import Session, run_demo
from angrid.persistence.records import replay
from angrid.geometry.editing.operations import generate_stack, select_ids, select_top, translate
from angrid.core.errors import WorldError
from angrid.core.world import cell_corner_m, load_world, read_json, save_world, write_json


EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "m1"


class WorldAcceptance(unittest.TestCase):
    def setUp(self):
        self.empty = load_world(EXAMPLES / "empty.json")

    def test_read_write_twice(self):
        with TemporaryDirectory() as temp:
            for name in ("empty.json", "offset.json"):
                original = load_world(EXAMPLES / name)
                world = original
                for _ in range(2):
                    save_world(Path(temp) / name, world)
                    world = load_world(Path(temp) / name)
                    self.assertEqual(world, original)
                self.assertEqual(world["version"], 0)
                if name == "offset.json":
                    self.assertEqual(cell_corner_m(world, world["entities"][0]), (0.625, -0.75, 1.75))

    def test_generate_select_and_move(self):
        stack = generate_stack(self.empty, 0)
        corners = [cell_corner_m(stack, e) for e in stack["entities"]]
        self.assertEqual(len({e["id"] for e in stack["entities"]}), 27)
        self.assertEqual(len(set(corners)), 27)
        self.assertEqual(Counter(p[2] for p in corners), {0: 9, .25: 9, .5: 9})
        ids = select_top(stack)
        self.assertEqual(set(ids), {e["id"] for e in stack["entities"] if e["translation_m"][2] == .5})
        self.assertEqual(select_ids(stack, ids), ids)
        moved = translate(stack, 1, ids, [0, 0, .5], "m")
        for before, after in zip(stack["entities"], moved["entities"]):
            expected = deepcopy(before)
            if before["id"] in ids:
                expected["translation_m"][2] += .5
            self.assertEqual(after, expected)
        self.assertEqual(self.empty["entities"], [])
        self.assertEqual(stack, generate_stack(self.empty, 0))
        self.assertEqual((moved["version"], moved["parent_version"]), (2, 1))

    def test_top_uses_world_coordinates(self):
        world = load_world(EXAMPLES / "offset.json")
        second = deepcopy(world["entities"][0])
        second.update(id="other", local_cell=[0, 0, 0], translation_m=[0, 0, 1.25])
        world["entities"].append(second)
        self.assertEqual(select_top(world), ["offset-cube"])
        self.assertEqual(select_top(self.empty), [])
        self.assertEqual(select_ids(world, []), [])
        with self.assertRaises(WorldError):
            select_ids(world, ["missing"])

    def test_invalid_move_is_atomic_and_replayable(self):
        stack = generate_stack(self.empty, 0)
        ids = select_top(stack)
        session = Session(stack)
        session.call("select_ids", {"ids": ids}, "top by ID")
        for version, targets, delta, unit in (
                (0, ids, [0, 0, .5], "m"), (1, ids + ["missing"], [0, 0, .5], "m"),
                (1, ids, [0, 0, .5], "mm"), (1, ids, [0, 0, True], "m")):
            failed = session.call("translate", {"base_version": version, "ids": targets,
                                  "delta": delta, "unit": unit}, "move")
            self.assertEqual(failed["status"], "failed")
            self.assertTrue(failed["error"])
            self.assertEqual((session.world, session.selection), (stack, ids))
            self.assertEqual(replay(session.record), (stack, ids))

    def test_offline_replay_every_step(self):
        stack = generate_stack(self.empty, 0)
        ids = select_top(stack)
        moved = translate(stack, 1, ids, [0, 0, .5], "m")
        record = run_demo(self.empty)
        self.assertEqual(read_json(EXAMPLES / "three_steps.json"), record)
        with TemporaryDirectory() as temp:
            path = Path(temp) / "record.json"
            write_json(path, record)
            archive = read_json(path)
        with patch("angrid.application.session.Session._execute", side_effect=AssertionError("re-executed")):
            for index, state in enumerate([(self.empty, []), (stack, []), (stack, ids), (moved, ids)]):
                self.assertEqual(replay(archive, index), state)
        self.assertEqual([len(s["changes"]) for s in archive["steps"]], [27, 0, 9])
        self.assertTrue(all(s["status"] == "ok" and s["source_message"] for s in archive["steps"]))
        archive["steps"][2]["changes"][0]["before"]["id"] = "other"
        with self.assertRaisesRegex(WorldError, "step 3"):
            replay(archive)
