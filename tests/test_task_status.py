import pytest

from angrid.agent.task_status import task_outcome


def completed_session():
    return {"status": "idle", "turns": [{"trace_id": "latest", "status": "completed"}]}


def verdict(stage, decision, trace="latest", evidence=None):
    return {"run_id": "first", "status": stage, "rounds": [
        {"trace_id": trace, "status": decision,
         "checks": [{"status": decision, "evidence": evidence or []}]}
    ]}


@pytest.mark.parametrize("review,expected", [
    (None, "unverified"),
    (verdict("passed", "passed", trace="previous", evidence=["call:10"]), "unverified"),
    (verdict("passed", "passed"), "unverified"),
    (verdict("passed", "passed", evidence=["call:10"]), "passed"),
    (verdict("stopped", "needs_revision"), "needs_revision"),
    ({"status": "skipped", "skip_review": True, "rounds": [], "active_trace_id": "latest"}, "skipped"),
    ({"status": "skipped", "rounds": [], "active_trace_id": "latest"}, "unverified"),
    ({"status": "skipped", "skip_review": True, "rounds": [], "active_trace_id": "previous"}, "unverified"),
])
def test_solver_exit_does_not_decide_task_acceptance(review, expected):
    assert task_outcome({**completed_session(), "verification": review}) == {
        "execution_status": "completed", "verification_status": expected, "status": expected,
    }


def test_review_active_after_solver_exit():
    state = {**completed_session(), "status": "running",
             "verification": {"status": "verifying", "run_id": "latest", "rounds": []}}
    assert task_outcome(state) == {
        "execution_status": "completed", "verification_status": "in_progress", "status": "running",
    }


def test_review_failure_on_repair_does_not_inherit_prior_rejection():
    session = completed_session()
    session["verification"] = {**verdict("failed", "needs_revision", trace="first"), "active_trace_id": "latest"}
    assert task_outcome(session)["verification_status"] == "failed"


def test_archived_review_is_bound_to_record_and_turn():
    audit = {"verification_status": "needs_revision", "verification_record": "audit.json",
             "verification_trace_id": "latest"}
    state = {**completed_session(), "verification": verdict("passed", "passed", evidence=["call:10"])}
    assert task_outcome(state, audit)["status"] == "needs_revision"
    assert task_outcome(completed_session(), audit)["status"] == "needs_revision"
    assert task_outcome(completed_session(), {**audit, "verification_trace_id": "previous"})["status"] == "unverified"
    assert task_outcome(completed_session(), {**audit, "verification_record": None})["status"] == "unverified"
