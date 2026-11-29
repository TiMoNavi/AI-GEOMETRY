from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from angrid.persistence.records import apply_step, replay
from angrid.persistence.store import BranchStore, CHECKPOINT_INTERVAL
from angrid.core.errors import WorldError
from angrid.core.world import read_json


EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "m1"


class BranchStoreTests(unittest.TestCase):
    def test_shared_prefix_checkpoint_and_paginated_cross_branch_reads(self):
        archive = read_json(EXAMPLES / "three_steps.json")
        original = archive["steps"][-1]
        # A sequence of recorded no-op selections retains a known world and selection.
        for i in range(4, 71):
            archive["steps"].append({
                **original, "step": i, "parent_step": i - 1, "tool": "select_ids",
                "args": {"ids": original["selection_after"]}, "version_before": original["version_after"],
                "selection_before": original["selection_after"], "changes": [],
            })
        backend = BranchStore()
        self.addCleanup(backend.close)
        with backend.atomic():
            backend.import_record(archive)
            backend.fork("main", "fork", 65)
            for step in archive["steps"][65:69]:
                backend.append("fork", step, *replay(archive, step["step"]))
            backend.fork("fork", "child", 67)
            backend.fork("child", "earlier", 33)
        self.assertEqual(backend.db.execute("SELECT count(*) FROM steps").fetchone()[0], 74)
        self.assertEqual(backend.db.execute("SELECT count(*) FROM checkpoints").fetchone()[0], 3)
        for name, end in [("main", 70), ("fork", 69), ("child", 67), ("earlier", 33)]:
            self.assertEqual(backend.get_step(name, end), archive["steps"][end - 1])
            self.assertEqual([s["step"] for s in backend.page(name, end + 1, 5)], list(range(end - 4, end + 1)))
            self.assertEqual(backend.export_record(name)["steps"], archive["steps"][:end])
            expected = replay(archive, end)
            with patch("angrid.persistence.store.apply_step", wraps=apply_step) as apply:
                self.assertEqual(backend.snapshot(name, end), expected)
                self.assertEqual(apply.call_count, end % CHECKPOINT_INTERVAL)
            self.assertEqual(backend.next_change(name, end, True)["step"], 3)
            self.assertIsNone(backend.next_change(name, 3, False))

    def test_sole_writer_and_recovery_after_process_exit_inside_a_transaction(self):
        with TemporaryDirectory() as temp:
            db = Path(temp) / "workbench.sqlite3"
            owner = BranchStore(db)
            try:
                with owner.atomic():
                    owner.import_record(read_json(EXAMPLES / "three_steps.json"))
                    owner.set_state("main", 0)
                with self.assertRaisesRegex(WorldError, "locked"):
                    BranchStore(db)
            finally:
                owner.close()
            interrupted = """
import os
import sys
from angrid.persistence.store import BranchStore
store = BranchStore(sys.argv[1])
with store.atomic():
    store.fork("main", "partial", 2)
    store.set_state("partial", 1)
    store.put_receipt("call", "key", {"status": "ok"})
    os._exit(7)
"""
            child = subprocess.run([sys.executable, "-B", "-c", interrupted, db],
                                   cwd=EXAMPLES.parents[1], capture_output=True)
            self.assertEqual(child.returncode, 7, child.stderr)
            recovered = BranchStore(db)
            try:
                self.assertEqual(recovered.branches(), ["main"])
                self.assertEqual(recovered.load_state(), ("main", 0))
                self.assertIsNone(recovered.get_receipt("call"))
            finally:
                recovered.close()
