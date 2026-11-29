"""Run the ten detailed contest packages once each through the live workbench."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import sys

OUT = Path(__file__).resolve().parent
sys.path.insert(0, str(OUT.parent / "paired-workbench-20261129"))
from run_pair import LiveGroup, SOLVE, batch, read_package


def main():
    batch.START_MESSAGE = SOLVE
    packages = {n: read_package(n) for n in range(1, 11)}
    packets = {f"{n:02}": {"source": source, "statement": source["statement"], "guidance": ""}
               for n, (source, _) in packages.items()}
    group = LiveGroup(OUT, batch.Workbench("http://127.0.0.1:8563"), packets, 4)

    def prepare(task):
        group.prepare(task, packages[task["number"]][1])

    with ThreadPoolExecutor(max_workers=3) as planners, ThreadPoolExecutor(max_workers=4) as solvers:
        pending = {planners.submit(group.retry_io, prepare, task): task for task in group.state["tasks"]
                   if group.needs_work(task)}
        jobs = []
        for request in as_completed(pending):
            task = pending[request]
            try:
                request.result()
            except batch.RunStateWriteError:
                raise
            except Exception as exc:
                group.update(task, status="planning_error", error=str(exc))
            else:
                jobs.append(solvers.submit(group.work, task))
        for job in as_completed(jobs):
            job.result()
    group.state.update(ended_utc=batch.stamp(), all_archived=all(t.get("archived") for t in group.state["tasks"]))
    batch.write_json(group.path, group.state)
    return 0 if group.state["all_archived"] else 1


if __name__ == "__main__":
    with batch.exclusive_run(OUT / ".batch.lock"):
        sys.exit(main())
