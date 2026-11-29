"""Save portable replay events and the solver's actual start message beside the result."""
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
RESULT = ROOT/"result"
LIVE_CALLS = ROOT/".angrid/geometry-workbench.sqlite3.documents/calls.sqlite3"


def read(path):
    return json.loads(path.read_bytes())


def save_conversation(folder, doc):
    home = ROOT/".angrid/agent-workspaces"/doc/"sessions"
    starts = []
    files = sorted(home.rglob("rollout-*.jsonl"))
    if not files:
        raise ValueError(f"No solver sessions for {doc}")
    with (folder/"AI会话与工具调用.jsonl").open("w",encoding="utf-8") as log:
        for f in files:
            with f.open(encoding="utf-8") as stream:
                for line in stream:
                    row = json.loads(line)
                    payload = row.get("payload") or {}
                    if row.get("type") != "response_item":
                        continue
                    kind = payload.get("type")
                    if kind == "message":
                        if payload.get("role") not in {"user","assistant"} or payload.get("channel")=="analysis":
                            continue
                        text="\n".join(c.get("text","") for c in payload.get("content",[]) if isinstance(c,dict))
                        if payload["role"]=="user" and text.startswith("你是 AnGrid 解题 AI") and doc in text:
                            starts.append(text)
                    elif kind not in {"function_call","function_call_output","custom_tool_call","custom_tool_call_output"}:
                        continue
                    log.write(json.dumps({"timestamp":row.get("timestamp"),"session":f.stem,**payload},
                                         ensure_ascii=False)+"\n")
    if not starts:
        raise ValueError(f"Initial solver message missing in {doc}")
    (folder/"首次求解输入.md").write_bytes(starts[0].encode("utf-8"))


def save_journal(folder, doc):
    archives = [folder/"calls.json", *folder.glob("children/*/calls.json")]
    call_ids = {r["id"] for path in archives for r in read(path)}
    journal=folder/"回放调用.sqlite3"
    stage=journal.with_suffix(".tmp")
    stage.unlink(missing_ok=True)
    with closing(sqlite3.connect(stage.resolve().as_uri(), uri=True)) as db:
        db.execute("ATTACH DATABASE ? AS live", (LIVE_CALLS.resolve().as_uri()+"?mode=ro",))
        db.execute("CREATE TEMP TABLE ids(id INTEGER PRIMARY KEY)")
        db.executemany("INSERT INTO ids VALUES(?)", ((i,) for i in call_ids))
        for table, key in (("calls","id"),("call_event_chunks","call_id")):
            ddl=db.execute("SELECT sql FROM live.sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()[0]
            db.execute(ddl)
            db.execute(f"INSERT INTO main.{table} SELECT * FROM live.{table} WHERE {key} IN (SELECT id FROM ids)")
        db.commit()
        assert db.execute("SELECT count(*) FROM main.calls").fetchone()[0] == len(call_ids)
        assert db.execute("PRAGMA quick_check").fetchone()==("ok",)
    stage.replace(journal)


if __name__=="__main__":
    done=set()
    while len(done)<10:
        for t in read(RESULT/"run.json")["tasks"]:
            n=t["number"]
            folder=RESULT/f"task{n:02}"
            if n in done or not (folder/"verification.json").is_file():
                continue
            save_conversation(folder,t["document_id"])
            save_journal(folder,t["document_id"])
            done.add(n)
            print(f"Q{n:02} archived solver transcript and replay events",flush=True)
        time.sleep(3)
