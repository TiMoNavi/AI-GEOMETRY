"""Repeat the two detailed packages with their outstanding review topics."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys

OUT = Path(__file__).resolve().parent
sys.path.insert(0, str(OUT.parent / "paired-workbench-20261129"))
from run_pair import LiveGroup, SOLVE, batch, read_package


TOPICS = {
    2: "上轮验收未能复核方体及各副本球的原始位姿、整椅与门和各墙的面接触判定，以及临界球位的间隙证据。请在本工程中逐项注明所用快照和原始测量回执。",
    6: "上轮验收未能复核两次调宽时后墙的跨度和它与两侧墙的位置关系。请在本工程中逐次注明支持该结论的快照和原始测量回执。",
}


def main():
    batch.START_MESSAGE = SOLVE
    packages = {n: read_package(n) for n in TOPICS}
    packets = {f"{n:02}": {"source": source, "statement": source["statement"], "guidance": TOPICS[n]}
               for n, (source, _) in packages.items()}
    group = LiveGroup(OUT, batch.Workbench("http://127.0.0.1:8579"), packets, len(packets))
    if {t["number"] for t in group.state["tasks"]} != TOPICS.keys():
        raise ValueError("Task selection differs from the existing batch")

    def prepare(task):
        group.prepare(task, packages[task["number"]][1])

    def run_task(task):
        if group.needs_work(task):
            group.retry_io(prepare, task)
            group.work(task)

    with ThreadPoolExecutor(max_workers=len(packets)) as pool:
        list(pool.map(run_task, group.state["tasks"]))
    done = all(task.get("archived") for task in group.state["tasks"])
    group.state.update(ended_utc=batch.stamp(), all_archived=done)
    batch.write_json(group.path, group.state)
    return 0 if done else 1


if __name__ == "__main__":
    with batch.exclusive_run(OUT / ".batch.lock"):
        sys.exit(main())
