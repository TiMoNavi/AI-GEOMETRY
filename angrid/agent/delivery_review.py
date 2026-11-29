"""Let a project reviewer commission exports, then judge their reopened contents."""

from uuid import uuid4


def _missing(message):
    return {"status": "needs_revision", "summary": message, "feedback": message,
            "checks": [{"requirement": "模型交付与工程证据", "status": "needs_revision",
                        "reason": message, "evidence": []}], "artifacts": []}


def review_delivery(documents, calls, document_id, traces, brief, answer, request, config, publish, cancelled,
                    job=None):
    from .verified_exports import export_verified_glbs
    from .verifier import build_review_requirements, collect_project_evidence, run_task_verifier

    def save_request(event):
        requests = job.setdefault("requests", [])
        if requests and requests[-1]["context"] == event["context"] and requests[-1]["attempt"] == event["attempt"]:
            requests[-1] = event
        else:
            requests.append(event)
        publish("verifying")

    progress = save_request if job is not None else None
    requirements = job.get("requirements") if job is not None else None
    if requirements is None:
        requirements = build_review_requirements(brief, request, config, cancelled=cancelled, progress=progress)
        if job is not None:
            job["requirements"] = requirements
            publish("verifying")
    evidence = collect_project_evidence(documents, calls, document_id, traces)
    settings = {"user_request": request, "cancelled": cancelled, "requirements": requirements, "progress": progress}
    verdict = run_task_verifier(brief, answer, evidence, config, allow_exports=True, **settings)
    artifacts = []
    export_run = None
    if verdict["status"] == "request_exports":
        if cancelled():
            raise InterruptedError("本轮运行已停止")
        publish("exporting")
        eligible = {(s["document_id"], s["branch"], s["step"]) for s in evidence["snapshots"]}
        targets = verdict["exports"]
        if not targets or any((t["document_id"], t["branch"], t["step"]) not in eligible for t in targets):
            return _missing("验证 AI 请求的交付快照缺少本次任务的工程记录，请注明已保存的工程、分支和步骤。")
        export_run = uuid4().hex
        try:
            artifacts = export_verified_glbs(documents, document_id, export_run, targets,
                                             allowed_document_ids={doc for doc, _, _ in eligible})
        except (ValueError, OSError) as exc:
            return _missing(f"交付快照导出或读回失败：{exc}")
        if cancelled():
            raise InterruptedError("本轮运行已停止")
        publish("verifying")
        for item in artifacts:
            evidence["records"]["export:" + item["filename"]] = {**item, "kind": "verified_export"}
        verdict = run_task_verifier(brief, answer, evidence, config, allow_exports=False, **settings)
    if verdict["status"] not in ("passed", "needs_revision"):
        raise ValueError("验证 AI 未给出最终验收结论")
    if verdict["status"] == "passed" and artifacts:
        refs = {ref for check in verdict["checks"] for ref in check["evidence"]}
        if any("export:" + a["filename"] not in refs for a in artifacts):
            return _missing("最终验收未逐一核对本轮导出的模型。")
    if verdict["status"] == "passed":
        for doc, before in evidence.get("project_heads", {}).items():
            with documents.use(doc) as session, session.locked_store() as store:
                if (session.branch != before["branch"] or store.head(session.branch) != before["head"]
                        or session.revision != before["revision"]):
                    return _missing("验收期间工程状态发生变化，请核对交付快照及当前几何。")
    return {key: verdict[key] for key in ("status", "summary", "checks", "feedback")} | {
        "artifacts": artifacts if verdict["status"] == "passed" else [], "export_run_id": export_run}
