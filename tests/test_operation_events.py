import unittest

from angrid.core.operation_events import operation_event_buffer, with_operation_progress


class OperationEventTests(unittest.TestCase):
    def test_bounded_event_buffer_publishes_progress_and_preserves_final_sequence(self):
        published = []

        @with_operation_progress
        def run(*, progress):
            events = operation_event_buffer({"operation": "search", "targets": []})
            events.minimum_interval = 0
            events.append({"action": "visit", "depth": 1, "morton": 0})
            events.append({"action": "select", "depth": 2, "morton": 4})
            events.flush()
            return events

        events = run(progress=published.append)

        self.assertEqual(list(events), [
            {"action": "visit", "depth": 1, "morton": 0},
            {"action": "select", "depth": 2, "morton": 4},
        ])
        self.assertEqual([item["event_count"] for item in published], [1, 2])
        self.assertEqual(published[-1]["event"], events[-1])


if __name__ == "__main__":
    unittest.main()
