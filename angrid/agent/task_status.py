"""Report solver execution and independent task acceptance separately."""


def task_outcome(state, archived=None):
    turns = state.get("turns") or []
    turn = turns[-1] if turns else {}
    trace = turn.get("trace_id")
    execution = turn.get("status", "not_started")
    record = state.get("verification") or {}
    rounds = record.get("rounds") or []
    last = rounds[-1] if rounds else {}
    stage = record.get("status")
    verification = "unverified"
    if state.get("status") == "running" and stage in {"solving", "revising", "exporting", "verifying"}:
        verification = "in_progress"
    elif (stage == "skipped" and record.get("skip_review") is True and execution == "completed"
          and trace and trace == record.get("active_trace_id") and not rounds):
        verification = "skipped"
    elif trace and last.get("trace_id") == trace and execution == "completed":
        if stage == "passed" and last.get("status") == "passed" and last.get("checks") and all(
            check.get("status") == "passed" and check.get("evidence") for check in last["checks"]
        ):
            verification = "passed"
        elif stage == "stopped" and last.get("status") == "needs_revision":
            verification = "needs_revision"
    if stage in {"failed", "cancelled", "interrupted"} and trace and (
        trace in (record.get("active_trace_id"), record.get("run_id"), last.get("trace_id"))
    ):
        verification = stage

    # A later audit of this exact archived turn can revoke or supply a verdict.
    if (archived and trace and archived.get("verification_trace_id") == trace
            and archived.get("verification_record") and archived.get("verification_status") in {"passed", "needs_revision"}
            and state.get("status") != "running" and execution == "completed"):
        verification = archived["verification_status"]

    if state.get("status") == "running" or execution == "running":
        status = "running"
    elif execution in {"failed", "cancelled", "interrupted", "not_started"}:
        status = execution
    else:
        status = verification
    return {"status": status, "execution_status": execution, "verification_status": verification}
