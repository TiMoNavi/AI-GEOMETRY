"""Run independent Codex sessions with one AnGrid MCP binding per document."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from threading import Lock, Thread
from time import monotonic
from uuid import uuid4

from ..protocol.tool_profiles import DEFAULT_TOOL_PROFILE
from ..persistence.project_data import read_project_settings, read_task, write_project_settings
from ..transport.call_log import visualization_receipt
from .config import DEFAULT_CONFIG_PATH, PROJECT_ROOT, load_config, project_codex_home, subprocess_environment, write_codex_config
from .store import AgentStore
from .task_status import task_outcome
from .token_usage import rollout_offset, rollout_usage, token_usage


MAX_MESSAGE_LENGTH = 20_000


class AgentRuntime:
    def __init__(self, state_directory: Path, port: int, *, config_path: Path = DEFAULT_CONFIG_PATH,
                 codex_command: str | None = None, documents=None, calls=None):
        self.state_directory = Path(state_directory) / "agent-workspaces"
        self.port = port
        self.config_path = config_path
        self.codex_command = codex_command
        self.documents = documents
        self.calls = calls
        self._lock = Lock()
        self._store_lock = Lock()
        self._stores: dict[str, AgentStore] = {}
        self._provisioned: set[str] = set()
        self._processes: dict[str, subprocess.Popen] = {}
        self._threads: dict[str, Thread] = {}
        self._cancelled: set[str] = set()

    def _store(self, document_id: str):
        project_codex_home(document_id)
        with self._store_lock:
            store = self._stores.get(document_id)
            if store is None:
                path = self.state_directory / document_id / "agent.sqlite3"
                store = AgentStore(path)
                store.mark_interrupted_sessions()
                self._stores[document_id] = store
            return store

    def provision(self, document_id: str):
        """Create the durable session and prepare its isolated Codex/MCP config."""
        self._store(document_id).ensure(document_id)
        with self._store_lock:
            if document_id in self._provisioned:
                return True
            try:
                config = load_config(self.config_path)
            except ValueError:
                return False
            write_codex_config(document_id, config, self.port)
            self._provisioned.add(document_id)
            return True

    def get_state(self, document_id: str):
        self.provision(document_id)
        store = self._store(document_id)
        state = store.session(document_id)
        try:
            config = load_config(self.config_path)
            state["configured"] = True
            state["model"] = config.model
            state["reasoning_effort"] = config.reasoning_effort
            state["tool_profile"] = config.tool_profile
            state["codex_available"] = self._find_command(config.codex_command) is not None
        except ValueError:
            state.update({"configured": False, "model": None, "reasoning_effort": None, "tool_profile": None,
                          "codex_available": self._find_command(self.codex_command or "codex") is not None})
        state["project_settings"] = self.project_settings(document_id)
        with self._lock:
            busy = document_id in self._threads
            state["status"] = "running" if busy else state["status"]
        job = state["verification"]
        if job:
            job["can_retry"] = not busy and store.verification_inputs(document_id, job) is not None
            if job["can_retry"] and self.documents is not None:
                with self.documents.use(document_id) as session, session.locked_store() as project_store:
                    task = read_task(project_store.db)
                job["can_retry"] = self._matching_brief(task, job)
        state["task_outcome"] = task_outcome(state)
        return state

    def replay_notes(self, document_id: str, trace_ids: tuple[str, ...], *, after: int = 0, limit: int = 200):
        return self._store(document_id).replay_notes(document_id, trace_ids, after=after, limit=limit)

    def prior_attempt_trace(self, document_id, trace_id):
        return self._store(document_id).prior_attempt_trace(document_id, trace_id)

    def project_settings(self, document_id: str):
        if self.documents is not None:
            with self.documents.use(document_id) as session, session.locked_store() as store:
                return read_project_settings(store.db)
        return self._store(document_id).project_settings(document_id)

    def published_export(self, document_id, run_id, filename):
        return self._store(document_id).published_export(document_id, run_id, filename)

    def update_project_settings(self, document_id: str, settings: dict):
        if self.documents is not None:
            with self.documents.use(document_id) as session, session.locked_store() as store:
                return write_project_settings(store.db, settings)
        return self._store(document_id).update_project_settings(document_id, settings)

    def send(self, document_id: str, message: str, *, task_brief: dict | None = None, skip_review=False):
        if type(skip_review) is not bool:
            raise ValueError("skip_review must be boolean")
        if not isinstance(message, str) or not message.strip() or len(message) > MAX_MESSAGE_LENGTH:
            raise ValueError(f"消息长度必须在 1–{MAX_MESSAGE_LENGTH} 个字符之间")
        if not task_brief or task_brief.get("status") != "ready":
            raise ValueError("请先完成本工程的独立拆题")
        if self.documents is None or self.calls is None:
            raise ValueError("工程证据服务尚未就绪")
        store = self._store(document_id)
        config = load_config(self.config_path)
        executable = self._find_command(self.codex_command or config.codex_command)
        if executable is None:
            raise ValueError("没有找到 Codex CLI。请先安装并确认 codex 命令可运行。")
        clean_message = message.strip()
        trace_id = uuid4().hex
        with self._lock:
            if document_id in self._threads:
                raise ValueError("该工程的 AI 正在处理上一条消息")
            store.add_event(document_id, "user", "message", clean_message, trace_id)
            store.set_status(document_id, "running")
            self._cancelled.discard(document_id)
            job = {"run_id": trace_id, "status": "solving", "rounds": [],
                   "brief_version": task_brief.get("brief_version", 1)}
            if skip_review:
                job["skip_review"] = True
            store.save_verification(document_id, job)
            worker = Thread(target=self._solve_and_verify,
                            args=(document_id, clean_message, job, config, executable, task_brief),
                            name=f"angrid-agent-{document_id[:8]}", daemon=True)
            self._threads[document_id] = worker
            worker.start()
        return self.get_state(document_id)

    @staticmethod
    def _matching_brief(task, job):
        return bool(task and task.get("status") == "ready"
                    and task.get("brief_version", 1) == job.get("brief_version", 1))

    def retry_verification(self, document_id, *, task_brief, expected_run_id=None, retry_id=None):
        store = self._store(document_id)
        if self.documents is None or self.calls is None:
            raise ValueError("工程证据服务尚未就绪")
        with self._lock:
            job = store.session(document_id)["verification"]
            if not job or (expected_run_id is not None and expected_run_id != job["run_id"]):
                raise ValueError("需要重试的验收运行已改变")
            with self.documents.use(document_id) as session, session.locked_store() as project_store:
                current_task = read_task(project_store.db)
            if not self._matching_brief(task_brief, job) or not self._matching_brief(current_task, job):
                raise ValueError("原运行的拆题版本与当前工程不一致")
            duplicate = retry_id is not None and retry_id in job.get("retry_ids", [])
            if not duplicate and document_id in self._threads:
                if retry_id is not None or not job.get("retry_ids"):
                    raise ValueError("该工程的 AI 正在运行")
                duplicate = True
            if not duplicate:
                inputs = store.verification_inputs(document_id, job)
                if inputs is None:
                    raise ValueError("当前运行没有可恢复验收的已完成求解答复")
                user_request, traces, reports = inputs
                config = load_config(self.config_path)
                job.setdefault("retry_ids", []).append(retry_id or uuid4().hex)
                job.pop("error", None)
                job["status"] = "verifying"
                store.save_verification(document_id, job)
                store.set_status(document_id, "running")
                self._cancelled.discard(document_id)
                worker = Thread(target=self._solve_and_verify,
                                args=(document_id, user_request, job, config, None, task_brief),
                                kwargs={"traces": traces, "reports": reports},
                                name=f"angrid-review-{document_id[:8]}", daemon=True)
                self._threads[document_id] = worker
                try:
                    worker.start()
                except RuntimeError as exc:
                    self._threads.pop(document_id, None)
                    job.update(status="failed", error=str(exc))
                    store.save_verification(document_id, job)
                    store.set_status(document_id, "failed", str(exc))
                    raise
        return self.get_state(document_id)

    def _solve_and_verify(self, document_id, user_request, job, config, executable, task_brief, *,
                          traces=None, reports=None):
        from .delivery_review import review_delivery

        store = self._store(document_id)
        traces = [] if traces is None else traces
        reports = [] if reports is None else reports

        def cancelled():
            with self._lock:
                return document_id in self._cancelled

        def publish(status):
            job["status"] = status
            store.save_verification(document_id, job)

        try:
            for attempt in range(len(job["rounds"]) + 1, 3):
                if cancelled():
                    raise InterruptedError("本轮运行已停止")
                if attempt <= len(reports):
                    trace, answer = traces[attempt - 1], reports[attempt - 1]
                else:
                    if executable is None:
                        executable = self._find_command(self.codex_command or config.codex_command)
                        if executable is None:
                            raise ValueError("验收要求返工，但没有找到 Codex CLI。")
                    trace = job["run_id"] if attempt == 1 else uuid4().hex
                    traces.append(trace)
                    job["active_trace_id"] = trace
                    message = user_request
                    if attempt == 2:
                        publish("revising")
                        store.add_event(document_id, "system", "progress", "按验收反馈进行唯一一次自动返工", trace)
                        result = job["rounds"][0]
                        missing = [check for check in result["checks"] if check["status"] != "passed"]
                        message = (f"原执行请求\n{user_request}\n\n独立验收反馈（仅此次返工）\n"
                                   f"{result['summary']}\n{result['feedback']}\n"
                                   f"{json.dumps(missing, ensure_ascii=False)}\n"
                                   "逐项处理未通过的要求，复用同一对象和快照已有的回执。若问题是答复夸大了"
                                   "测量范围或给出了题面未要求的精确读数，可据实修正表述或撤回该读数。"
                                   "仅在原题要求仍缺证或修改影响已验结果时补测，说明剩余缺项。")
                    store.start_turn(document_id, trace, model=config.model, reasoning_effort=config.reasoning_effort)
                    status, answer, error = self._run_turn(document_id, message, trace, config, executable,
                                                           task_brief=task_brief, managed=True)
                    if cancelled() or status == "cancelled":
                        raise InterruptedError("本轮运行已停止")
                    if status != "completed":
                        raise ValueError(error or "解题会话未正常结束")
                    reports.append(answer)
                if job.get("skip_review") is True:
                    if cancelled():
                        raise InterruptedError("本轮运行已停止")
                    store.add_event(document_id, "system", "progress", "按用户要求跳过独立验收", trace)
                    publish("skipped")
                    break
                review_answer = (answer if attempt == 1 else
                                 f"首次报告\n{reports[0]}\n\n返工报告（修正内容以本次报告及工程证据为准）\n{answer}")
                publish("verifying")
                result = review_delivery(self.documents, self.calls, document_id, traces, task_brief,
                                         review_answer, user_request, config, publish, cancelled, job)
                if cancelled():
                    raise InterruptedError("本轮运行已停止")
                result.update(attempt=attempt, trace_id=trace)
                job["rounds"].append(result)
                if result["status"] == "passed":
                    publish("passed")
                    break
                if attempt == 2:
                    publish("stopped")
                    break
                publish("revising")
            store.set_status(document_id, "idle")
        except InterruptedError as exc:
            job["error"] = str(exc)
            publish("cancelled")
            store.set_status(document_id, "idle")
        except Exception as exc:
            job["error"] = self._redact(str(exc) or "工程验收中断", config.api_key)
            publish("failed")
            store.set_status(document_id, "failed", job["error"])
        finally:
            with self._lock:
                self._threads.pop(document_id, None)
                self._cancelled.discard(document_id)

    def cancel(self, document_id: str):
        with self._lock:
            active = document_id in self._threads
            process = self._processes.get(document_id)
            if active:
                self._cancelled.add(document_id)
        if process is not None and process.poll() is None:
            process.terminate()
        return self.get_state(document_id)

    def _run_turn(self, document_id: str, message: str, trace_id: str, config, executable: str,
                  started_monotonic: float | None = None, task_brief: dict | None = None, *, managed=False):
        store = self._store(document_id)
        process = None
        failure = None
        stream_error = None
        last_answer = ""
        turn_status = "failed"
        turn_error = None
        exit_code = None
        usage_sample_index = 0
        completed_usage = None
        codex_home = None
        active_thread = None
        usage_offset = None
        started_monotonic = started_monotonic if started_monotonic is not None else monotonic()
        with tempfile.TemporaryFile(mode="w+t", encoding="utf-8", errors="replace") as stderr_capture:
            try:
                thread_id = store.session(document_id)["thread_id"]
                if task_brief and thread_id == task_brief.get("prior_thread_id"):
                    thread_id = None
                project_settings = self.project_settings(document_id)
                with self._store_lock:
                    write_codex_config(document_id, config, self.port, trace_id, task_brief is not None)
                    self._provisioned.add(document_id)
                work_directory = PROJECT_ROOT
                arguments = ["exec", "--json", "--model", config.model, "--config",
                             f'model_reasoning_effort="{config.reasoning_effort}"', "--skip-git-repo-check"]
                if task_brief is None:
                    arguments.append("--dangerously-bypass-approvals-and-sandbox")
                else:
                    # Outside the source tree so the CLI does not discover competition skills in its ancestors.
                    work_directory = Path.home() / ".angrid" / "solver-workspaces" / document_id
                    work_directory.mkdir(parents=True, exist_ok=True)
                if thread_id:
                    arguments.extend(["resume", thread_id])
                else:
                    arguments.extend(["--cd", str(work_directory)])
                if task_brief is not None and not thread_id:
                    for image_path in task_brief.get("solver_image_paths", []):
                        arguments.extend(["--image", str(image_path)])
                arguments.append("-")
                command, use_shell = self._process_command(executable, arguments)
                start_snapshot = None
                if task_brief and self.documents is not None:
                    from .planning_scene import solver_start_snapshot

                    with self.documents.use(document_id) as session, session.locked_store() as database:
                        start_snapshot = solver_start_snapshot(session, database, task_brief.get("planning_scene"))
                environment = subprocess_environment(document_id, config, trace_id)
                codex_home = environment.get("CODEX_HOME")
                active_thread = thread_id
                usage_offset = rollout_offset(codex_home, thread_id) if thread_id else 0
                process = subprocess.Popen(command, cwd=work_directory,
                                           env=environment,
                                           stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr_capture,
                                           text=True, encoding="utf-8", errors="replace", bufsize=1,
                                           shell=use_shell)
                with self._lock:
                    self._processes[document_id] = process
                    cancel_now = document_id in self._cancelled
                if cancel_now:
                    process.terminate()
                if process.stdin is not None:
                    process.stdin.write(self._prompt(message, document_id, project_settings, config.tool_profile,
                                                     task_brief=task_brief, start_snapshot=start_snapshot))
                    process.stdin.close()
                for line in process.stdout or ():
                    event = self._parse_event(line)
                    if event is None:
                        continue
                    if event[0] == "thread":
                        if thread_id and thread_id != event[1]:
                            usage_offset = None
                        active_thread = event[1]
                        store.set_thread_id(document_id, event[1])
                        store.set_turn_thread_id(document_id, trace_id, event[1])
                    elif event[0] == "assistant":
                        stream_error = None
                        last_answer = self._redact(event[1], config.api_key)
                    elif event[0] == "progress":
                        content = self._redact(event[1], config.api_key)
                        if len(event) > 2 and isinstance(event[2], str):
                            store.upsert_progress(document_id, content, trace_id, event[2])
                        else:
                            store.add_event(document_id, "assistant", "progress", content, trace_id)
                    elif event[0] == "activity":
                        content = self._redact(event[1], config.api_key)
                        if len(event) > 2 and isinstance(event[2], str):
                            store.upsert_activity(document_id, content, trace_id, event[2])
                        else:
                            store.add_event(document_id, "assistant", "activity", content, trace_id)
                    elif event[0] == "usage":
                        usage = event[1]
                        model = usage.get("model") or config.model
                        store.add_turn_usage_sample(
                            document_id, trace_id, usage_sample_index, model,
                            usage.get("request"), usage.get("cumulative"),
                        )
                        usage_sample_index += 1
                    elif event[0] == "error":
                        stream_error = event[1]
                    elif event[0] == "failed":
                        failure = event[1]
                    elif event[0] == "completed":
                        stream_error = None
                        completed_usage = event[2] or completed_usage
                        if event[1]:
                            last_answer = self._redact(event[1], config.api_key)
                return_code = process.wait()
                exit_code = return_code
                with self._lock:
                    cancelled = document_id in self._cancelled
                if cancelled:
                    store.add_event(document_id, "system", "cancelled", "本轮运行已停止")
                    if not managed:
                        store.set_status(document_id, "idle")
                    turn_status = "cancelled"
                    turn_error = "本轮运行已停止"
                elif failure or stream_error:
                    turn_error = self._redact(failure or stream_error, config.api_key)
                    store.set_status(document_id, "failed", turn_error)
                elif return_code == 0:
                    if last_answer:
                        store.add_event(document_id, "assistant", "message", last_answer, trace_id)
                    if not managed:
                        store.set_status(document_id, "idle")
                    turn_status = "completed"
                else:
                    stderr_capture.flush()
                    stderr_capture.seek(0, os.SEEK_END)
                    end = stderr_capture.tell()
                    stderr_capture.seek(max(0, end - 3000))
                    stderr_text = stderr_capture.read()
                    detail = self._redact(stderr_text.strip(), config.api_key)[-1500:]
                    error = detail or f"Codex 退出，状态码 {return_code}。请检查 API 服务和 Codex 配置。"
                    store.set_status(document_id, "failed", error)
                    turn_error = error
            except Exception as exc:
                turn_error = self._redact(f"无法运行 Codex 会话：{exc}", config.api_key)
                store.set_status(document_id, "failed", turn_error)
            finally:
                if process is not None and process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                try:
                    if process is not None and not usage_sample_index:
                        samples = rollout_usage(codex_home, active_thread, usage_offset)
                        for index, (model, request, cumulative) in enumerate(samples):
                            store.add_turn_usage_sample(document_id, trace_id, index, model or config.model,
                                                        request, cumulative, source="rollout_response_usage")
                        if not samples and completed_usage:
                            store.set_turn_reported_usage(document_id, trace_id, config.model, completed_usage)
                    store.finish_turn(document_id, trace_id, status=turn_status,
                                      duration_ms=round((monotonic() - started_monotonic) * 1000),
                                      error=turn_error, exit_code=exit_code)
                finally:
                    with self._lock:
                        self._processes.pop(document_id, None)
                        if not managed:
                            self._threads.pop(document_id, None)
                            self._cancelled.discard(document_id)
        return turn_status, last_answer, turn_error

    @staticmethod
    def _prompt(message: str, document_id: str, settings: dict, tool_profile: str = DEFAULT_TOOL_PROFILE,
                *, task_brief: dict | None = None, start_snapshot: dict | None = None) -> str:
        copy_guidance = (
            "需要独立工作副本时，在原工程调用 branch_project。接下来在同一 MCP 的 call_tool 外层传 "
            "working_copy_id=result.document.id，先用 history_read 取副本的 session_id、revision 和 world_version，"
            "再在每次副本读写中沿用 working_copy_id。报告引用副本 ID、分支、步骤和执行回执。"
        )
        geometry_checks = (
            "有摆放公差时，先在同一坐标系核实目标与参照的实际表面。每次移动后按原基准回读有符号偏差。"
            "偏差区间跨越公差边界时细查决定该边界的选区，确认超差后按偏差修正并复测。"
            "要求多个支撑部位分别接触时，先从几何中清点支撑部位，再按题目指定的每个状态逐个核对。"
            "例如平面支撑可在承托面截取共面三角形，按连通面片检查位置、法向、重叠面积和有符号间隙。"
            "报告每个部位的测量值、状态所在的工程快照及对应的实际工具回执。"
            "一条回执覆盖多个部位时可共用；用刚体变换推导另一状态时同时引用变换和参照面的证据。"
            "整件最低点只能定位最低的部位，其余部位缺证时逐项标为未核实。"
            "连续运动需核实当前位姿与题目零位的关系、运动轴和随动部件，"
            "报告实际覆盖的区间，区分边界接触与内部重叠。"
            "仅凭几何识别时，用中性编号记录对象或面区。候选解释涉及宿主时，在候选处和相邻对照处检验同一几何特征。"
        )
        voxel_guidance = (
            "voxel 模式按当前谓词先用占据格取证。复用已证空格、实格和整格界限，仅展开仍影响结果的混合或边界分支。"
            "筛选后返回零格只说明本次局部范围、深度和状态条件没有返回匹配格；核对 mixed 与未读分支，再决定是否细查。"
            "转用索引面前，在 source_message 指明已有格回执和仍跨越的阈值、误差或角域。"
            "题面要求保留原网格曲面、精确裁切或封口时，也先用已有体素树定位目标区域和边界；再写明交付要求，并只对必要的原网格执行精确编辑或回读。"
            "常规测量仍先用格证据。报告分别列出格已证明的量、索引面补证或执行的操作及未决项。"
            "只有本轮回执确认实际采用 Jev 才能归因给 Jev。"
            "Jev 只提出待检区域，不测量高度、距离或角度；数值结论必须来自几何回执。"
            "用户明确要求立方格操作时，不得用 linked_profiles、索引网格或参数化编辑替代后仍称为立方格完成。现有 geometry-extrude-cells 和 geometry-clip-cells 生成新的体素资产，不能原位拉伸导入的墙体网格；需要精确编辑时，分别说明体素观察和实际编辑方式。"
            "已有体素树时，先用覆盖目标区域的粗层实格判断范围，再只展开会改变结论的边界分支；沿原回执的 selection.regions 和同一快照递归细化，不得把新局部盒查询称为递归。"
            "选格返回零项时先读 state_filter.accepted_states 与 excluded_counts_by_state，再核对层级、范围和未读区域；空结果本身不能证明几何不存在。"
            "用 voxel 识别未定位的对象或局部特征时，从当前快照的浅层占据格观察形状与相邻关系。"
            "仍有多种解释时，从这次回执的 selection.regions 中选出能区分解释的格，"
            "将所选地址和原快照传给下一次局部查询。提高 depth 看子格，或检测该选区的几何关系。"
            "在 source_message 写明上次观察到了什么、为何选这支。局部结构尚未定位、粗查给出许多有结构的候选时，"
            "先安排本轮能精查的区域数 region_budget，调用 geometry-prioritize-cell-regions（strategy=auto）"
            "按当前要区分的形状排序，再用原快照和入选地址做局部观察；查完仍有歧义时换对照区或对候选作定向截面。"
            "用策略回执的 strategy_used 记录实际选择者，推迟的区域保持未决。若位置已有依据，可直接检验该处。"
            "整幅切片留下 unknown 或拓扑预览只给出分区时，继续做能区分解释的局部检验。"
            "已有独立对象就复用，整件内的候选可用原位选区或截面核验。若几何仍被遮挡、分组能区分剩余解释，可用 geometry-preview-split-components 查候选壳体。"
            "需要独立实例才能完成移动、编辑或观察且工作副本允许时，用 geometry-split-components 保位拆分，记录子件在原件中的位置。"
            "拆件读取源拓扑，识别依据仍须来自几何形状与原位关系。证据足够就停止，"
            "完成格定位后仍有未决范围，或题目要求精确保留原曲面并裁切、封口时，才用必要的索引面或截面补证或编辑；若已有体素树却没有格定位回执，记录为流程缺口。不能把索引面步骤说成格内探索。每项结论引用实际执行的测格回执，并列出尚未排除的范围或误差。"
        ) if tool_profile == "voxel" else ""
        if task_brief is not None:
            from .planner import planned_read_templates

            scene = task_brief.get("planning_scene")
            guidance = task_brief.get("solution_guidance")
            spatial = ("按部件查有序穿格或批量格状态时，可按子操作名检索 geometry-query-spatial，"
                       "搜索和执行诊断在外层传 include_diagnostics=true。同版部件合批，按实际覆盖范围解释。")
            if tool_profile == "full":
                spatial += "闭合源实体的有符号点距可批查；点排序只证明已复核候选，近似重建只验证重建件。"
            method = f"可选参考流程（按原题选用）\n{guidance}\n\n" if guidance else ""
            snapshot = ("拆题时的工程快照\n" + json.dumps(scene, ensure_ascii=False, separators=(",", ":")) + "\n"
                        if scene is not None else "")
            if start_snapshot:
                snapshot += ("本轮启动快照\n" + json.dumps(start_snapshot, ensure_ascii=False, separators=(",", ":"))
                             + "\n资产引用可直接用于只读调用。绑定姿态时使用该分支和步骤；字段缺失或版本变化时才补读状态。\n")
            templates = planned_read_templates(task_brief["brief"].get("steps", []), tool_profile)
            if templates:
                snapshot += ("计划提到的只读调用模板（使用当前快照和题面中的实际参数）\n"
                             + json.dumps(templates, ensure_ascii=False, separators=(",", ":")) + "\n")
            # The managed workspace cannot load the project skill. Keep its decision rules here.
            managed_voxel = (
                "voxel 以格取证。识别有歧义时从这次回执的 selection.regions 选择能区分解释的区域继续。"
                "在 source_message 写明上次观察到了什么、为何选这支。候选超出预算才用 "
                "geometry-prioritize-cell-regions（strategy=auto）。已有独立对象就复用；需独立变换时先用 "
                "geometry-preview-split-components 预览再用 geometry-split-components。"
                "完成格定位后仍有未决范围或题面明确要求保留原曲面时，按允许的来源补证，并标明实际依据。"
            ) if tool_profile == "voxel" else ""
            return (
                f"你是 AnGrid 解题 AI，当前工程 {document_id}，工具模式 {tool_profile}。"
                "根据原题、限制和当前用户要求独立解题。拆题单中的步骤是建议，采用前核对公式和适用条件，几何结论以本工程实际回执为依据。"
                "本工程 MCP 在工具运行器中的入口是 tools.mcp__angrid__call_tool({name,arguments})。"
                "已知名称和参数可直接调用。陌生操作用 tools.mcp__angrid__search_tools({query})；"
                "搜索成功时读取 structuredContent.tools，缺失时读取 content。查到 call_template 后将 <字段> 换为实际参数直接调用；查整组操作时按 operations_by_op "
                "填所选 op 的必填项。有未说明的条件或可选字段才用 tools.mcp__angrid__describe_tool({name})。"
                f"{spatial}"
                "复用当前快照中已就位的输入。最终答复可直接引用只读测量的 execution_id。"
                "跨步骤需要留存基准或用户要求保存时再写工程事实。"
                "多处支撑要求在每个状态逐个核对，报告每个部位的测量值、状态所在的工程快照及对应的实际工具回执，"
                "其余部位缺证时逐项标为未核实。运动须覆盖所求路径。"
                "按已确认的口径取证；用户允许自选时记录实际选择。口径改变时复测受影响的量。"
                "对投影中心与投影并集面积、边界接触与内部重叠、网格实测与理想几何分别说明依据。"
                f"{copy_guidance}"
                f"{managed_voxel}"
                "需要交付模型时，把每种成品保存在工程快照中，报告交付对象、分支、步骤及实际几何证据。"
                "最终 GLB 的导出、文件回读和发布统一交给验证 AI。"
                "任务资料仅使用用户提供的题面、附件和本工程记录。题目另行要求的脚本、表格等文件保存在当前目录。"
                "答复给出已验证的结果、关键回执和未决项。\n"
                f"默认导入格宽 {settings['import_voxel_size_m']} m，最小格宽 {settings['minimum_cell_size_m']} m。\n"
                f"当前清单版本 {task_brief.get('brief_version', 1)}。按最新澄清理解原题。\n"
                f"原题\n{task_brief['task_statement']}\n\n用户给定限制与补充口径\n{task_brief['task_constraints']}\n\n"
                f"{method}"
                f"{snapshot}"
                f"随题附件\n{json.dumps(task_brief.get('attachment_names', []), ensure_ascii=False)}\n"
                f"模型文件与导入 source_path 对照\n{json.dumps(task_brief.get('model_sources', {}), ensure_ascii=False)}\n"
                f"拆题单\n{json.dumps(task_brief['brief'], ensure_ascii=False)}\n\n当前用户要求\n{message}"
            )
        if tool_profile == "voxel":
            two_round_guidance = (
                "装配配合按两轮组织。第一轮根据部件、视图和局部观察提出配合对象、区域、基准面、轴线、孔或销等候选；这些语义名称先当作假设。"
                "用 geometry-fit-cell-datum、geometry-match-section-contours 或 geometry-match-cell-features 核验坐标、配对、拟合误差和不确定区域。"
                "任务要求把一个部件拆成独立实体时，用 geometry-preview-split-components 核对备选壳体，确认后用 geometry-split-components 拆分，再用 geometry-create-assembly、geometry-reparent-entity 保留父子关系及世界位姿。连在主体上的面区从选定边界叶核验，记录已核验边界与待办编辑。"
                "第二轮按已核实的特征对应求相对位姿，检查终态间隙、接触或穿入及完整连续运动。先用 geometry-select-cells 的 local_box_m 和浅层级生成候选 selection.regions，再提高 depth 细查。"
                "未决边界仍影响结论时，复查该区域已存叶格与索引截面，并报告剩余误差。复核通过后才显式提交 geometry-rotate 或 translate。缓存命中、对象拆分和八叉树访问量分别记录。"
            )
            workflow = "`.agents/skills/angrid-geometry/references/voxel-workflows.md`"
            evidence_guidance = (
                "本轮工具模式为 voxel。几何计算、观测和编辑只使用绑定本工程的 MCP 所开放的操作，"
                "以当前目录为准，包括恢复旧对话时。不能通过 HTTP、Python、shell、数据库或直接解析模型文件绕过工具模式。"
                f"{voxel_guidance}"
                "区间跨阈值时依据回执在局部续查。证据或操作能力不足就报告未决范围和缺少的证据。"
                "最细格仍跨阈值时，geometry-measure-section 可按叶格面索引测闭合轮廓，"
                "geometry-match-section-contours 可对准多个插脚与槽口。先用格运动查询验证角域或位移路径，"
                "仅对仍未决的部件对用 motion-check-rotation 或 motion-check-translation 补证，核对 complete、预算及未决区间。"
                "找范围时复用已有包围盒或调用 geometry-locate-bounds 获取当前位姿下的保守包围盒。批量摆放前核算基准点在同一坐标系的相对位置，"
                "测实际尺寸、接触或间隙时再用相关选区核验并报告误差。"
                "用 geometry_reads 核对本次读取，区分导入建树与查询阶段的证据。"
            )
            diagnostics = (
                "需要复查时，沿用回执中的选区。读取指定格的占据可用 geometry-observe-cells，读边界叶的面片可用 geometry-read-cell-surface，按目录要求在外层传 include_diagnostics=true。"
                "旧工程缺少面坐标索引时用 model-prepare-surface-index 显式补建。导出当前刚体表面用 "
                "model-export-geometry 的 surface=indexed、mode=parts，交付占据外壳时用 surface=voxel。"
            )
        else:
            two_round_guidance = (
                "装配配合按两轮组织。第一轮提出候选对象、局部区域和基准特征，把语义识别保留为待验证假设，再用几何观察或拟合核验坐标、误差和未决区域。"
                "第二轮按已核实的对应特征求相对位姿，检查终态接触、间隙或穿入及完整连续运动；证据不足时只细查会影响结论的局部区域，复算通过后再显式提交变换。"
                "对象层与数据层分别处理。任务需要具名且可独立操作的子部件时，依据几何证据拆分对象并组织父子装配，记录源面归属、接口证据和变换；不要仅凭拓扑连通分量推断部件语义。"
                "数据层先用 geometry-select-cells 的局部盒和较浅层级定位候选，复用回执中的 selection.regions 提高层级；证据不足时先复查该选区。只有任务授权保存几何细化状态，且未决边界仍影响结论时，才在对应区域调用 geometry-refine-region。"
                "缓存命中、对象拆分和八叉树节点访问是不同的量，分别记录，不能把某一项的减少归因给另一项。"
            )
            workflow = "`.agents/skills/angrid-geometry/references/geometry-workflows.md`"
            evidence_guidance = (
                "本轮工具模式为 full。明确要求原始表面、保真切口或网格交付时可直接用源几何。"
                "格区间仍跨阈值或达不到精度时，按停止原因复查局部或转用能区分结果的源几何工具。"
                "用 geometry_reads 读回本次树节点、源数据和格对开销；source_fallbacks 说明实际回退。缓存命中时沿用原计算的几何依据。"
                "把最终数值和精度对应到给出该结论的格区间、源面或解析假设。"
                "需要用源证据复核实体关系时可调用 query_entity_relation，其接口默认使用 query_options.source_policy=adaptive_cells。"
                "adaptive_cells 用格包围得到保守下界，并用源三角或经几何证据确认处于实体内部的格给出上界；证据无法区分接触与重叠时关系可保持未决。"
                "体积未认证的模型在源面覆盖完整时返回源面距离并保留未决体积关系；源面覆盖不足时报告未决。"
                "source_surface 和 source_topology 用于回答具体诊断问题，不作为常规查询的默认策略。"
                "显式提供 triangle_budget 时必须同时提供 source_policy；adaptive_cells 支持 epsilon_m 与 threshold_m，source_topology 不支持这两个参数。"
            )
            diagnostics = (
                "若组合查询留下具体未决项，再用 search_tools 和 describe_tool 的 include_diagnostics=true 查阅诊断操作，并只检查未决区域。"
                "执行诊断操作时在 call_tool 外层传 include_diagnostics=true。geometry-refine-region 会写入新几何版本，"
                "仅在用户要求改变保存的细化状态时使用，纯测量查询优先由组合查询处理。"
            )
        return ("你在 AnGrid 几何工作台中处理当前工程。先阅读 `.agents/skills/angrid-geometry/SKILL.md`"
                f" 和本模式的工作流 {workflow}，使用已绑定本工程的 AnGrid MCP。"
                f"{copy_guidance}"
                "在 Windows PowerShell 中读取文本文件时必须显式指定 `Get-Content -Encoding UTF8`；"
                "避免默认系统代码页破坏中文。"
                "立方格层级是共同的空间模型。先把任务整理为目标对象、坐标系、几何谓词或测量量，以及题目容差。"
                "多步任务列出子问题、前置事实和验收条件，先验证后续步骤共用的基准或假设。"
                f"{geometry_checks}"
                "将后续要用的事实和关键未决项用 project-save-finding 存入工程，关联实际回执编号。"
                "续办时用 project-list-findings 找到本任务的记录，核对快照、选区与容差再复用。"
                "有已建索引的部件时，普通几何判断先用与目标对应的体素组合工具。"
                "对象未定位时用 geometry-select-cells 粗查，geometry-group-cells 返回按面相连的区域。"
                "geometry-measure-cells 可求投影并集、截面、体积和支撑区间。让内核遍历相关格子，不要为普通查询逐格、逐面或逐页发起工具调用。"
                "复用返回的 selection，可用 geometry-align-cells 求居中或端部对齐位移，geometry-measure-cell-clearance 求材料集合间距，"
                "geometry-extrude-cells 沿局部轴挤出轮廓。按目标面积查高度用 geometry-find-cell-sections，按回报区分已证高度带和候选带。Jev 只提出待检区域，不测量高度、距离或角度；数值结论必须来自几何回执。"
                "用 geometry-compare-cell-footprints 判断占地越界。用 geometry-measure-cell-footprint-distance 测占地边缘到世界平面线段的距离。"
                "实际特征的身份要由宿主几何核验。查找落地开口时，对所有可能的宿主墙在地板顶高检查材料是否中断；区分开口、高处有框的洞和连续墙。"
                "题目要求距洞口的净距且墙、地面和被测物各有独立部件时，用 geometry-measure-cell-opening-distance。可指定导入 projection_grids 或按需传 indexed_grid_pitch_m。自填线段只支持该线段的距离。"
                "在单一合并网格上识别宿主关系时，先比较候选处与旁侧对照区的格占据。若路径经过未知格，记录未决范围，再查该处的宿主截面。"
                "检验轴对齐支撑面接触时，为两件导入对应的下支撑格或上支撑格，再用 geometry-measure-cell-support-contact 检验等高及正面积交叠。"
                "先用 geometry-bound-cell-volume 得到体积区间；题面明确要求原网格积分或当前区间跨越所需精度时，用 geometry-measure-volume。体积、格对距离、连续转动回执带 continuation_ref 时，用原工具和最新引用续查；"
                "转动可用 focus_angle_deg 优先检查未决角窗。叶格读尽后按回执的资产局部盒，在测量副本以 import_model.local_refinement 补建所需区域。"
                "保留网格曲面并封口用 geometry-split-part(keep_side)，按格裁切用 geometry-clip-cells。"
                "局部空域贯通用 geometry-check-cell-passage，跨切层形态用 geometry-track-cell-layers，"
                "粗定位后仅框住待辨特征及所需的邻近对照。detail=summary 只精简输出；接近部件全范围的盒子仍可能产生整件开销。"
                "只判断穿入或接触时用 geometry-compare-cell-material 的 measure=intersection。"
                "同一位姿和选区已有可靠的严格分离证据时，直接引用它结束该对检查。geometry-fit-cell-datum 和 "
                "geometry-measure-cell-datum-angle 给出拟合假设、精度及局部复查选区；分别记录候选和已证结论。"
                "体素组连续转动或直线滑动分别用 motion-check-cell-rotation、motion-check-cell-translation。"
                "当前快照为相对转角零度。配合可用 geometry-match-cell-features 从多个实格和局部空格特征求一个刚体位姿，再验全程干涉和终态承托。"
                "格证据已确定阈值或达到所需精度时，直接回答该子问。若格运动回执不能区分末端承托和穿入，"
                "用 motion-check-translation(displacement_m) 检查相应部件对的运动，按回执记录它实际使用的依据。"
                f"{evidence_guidance}"
                "识别与定位可先用 geometry-locate-bounds 和 depth<=3 的选格提出候选，再细查命中的局部。"
                "只要单层格截面就用 geometry-measure-cells 的 measure=section 和 slice_m。传递选区时复用回执的 selection 对象；批量检查先用一个候选验证实参和返回证据。"
                "选格、分组和综合测量默认 scan_scope=local。若回执指出将遍历整个部件，按当前子问缩小选区或改用截面。"
                "题意确需整件统计时，从该工具的 scan_scope 枚举选择对应目标，在 source_message 写清需要哪项整件结果。"
                "同一快照、选区和参数已有成功回执时，复用该回执。切换对象或快照、读取未查地址、收紧容差、"
                "续加已耗尽的预算都可能产生新证据，再调用时说明变化。仅修改说明文字不会改变几何证据。"
                f"{two_round_guidance}"
                f"对象身份或查询区域仍有歧义时，选择能区分候选的有界观察。{diagnostics}"
                "complete 只说明请求的遍历范围已完成，不能单独证明目标几何结论。按距离区间、阈值判定、覆盖状态和停止原因判断证据是否充分。"
                "用户要求实际测量或编辑时，执行对应操作并报告实测回执，不以通用公式或方案说明替代结果。"
                "独立运动的对象各自导入拆件文件或用 part_ids 筛选。每个实例包含 asset_ref 的所有部件，实体命名不筛选部件。"
                "批量摆放已知位姿的资产用 model-instantiate-geometry-assets。连续写入沿用回执中的 state。"
                "缺少当前状态或发生版本冲突时再读历史，在完成一组编辑的快照上复测目标。"
                "题意指定部件的枢点时，先用 geometry-locate-cell-anchor 对相应部件的格支撑定位，"
                "写入后核对枢点和一个离轴点的世界坐标。缺少精度时保留可证区间。"
                "执行 call_tool 时在 arguments 中填写 source_message，用一句话说明目标对象和本次要核验的事实。"
                "识别物体时，用稳定编号绑定当前快照上的部件或局部选区。题设给定的身份标注出处。"
                "同一外形有多种解释时，选择它们会给出不同结果的局部观察。按该编号和实际回执核对最终名称及归属。"
                "若现有几何仍兼容多种用途，报告已证的几何关系并将用途标为未决。"
                "若查询内核自动访问多个格子，只在工具结果中总结访问量、细化量和关键格子见证，不把它们拆成单独 MCP 调用。"
                "面向用户报告可复核的步骤摘要，不输出隐藏逐字推理。最终答案使用结构清晰的 Markdown，先给结论，再列证据和必要细节。"
                "增加‘问题回答情况’小节，把用户明确提出的每个问题和关键点分别列成 Markdown 任务项。"
                "每项使用 [x] 表示证据充分且已回答、[~] 表示部分回答或有未决限制、[ ] 表示未回答，并用一句话写出答案或未决原因。"
                "不要仅凭执行过工具就标记已回答。每次场景写操作的 source_message 写成简短、可读的一句话，说明操作对象和目的，便于操作历史展示。"
                f"\n当前工程 ID：{document_id}。导入格宽默认值为 {settings['import_voxel_size_m']} m，"
                f"最小计算格宽为 {settings['minimum_cell_size_m']} m。低于最小格宽的导入或细化会被工作台拒绝。"
                f"\n\n用户任务：\n{message}")

    @staticmethod
    def _redact(value: str, api_key: str):
        return value.replace(api_key, "[已隐藏]") if api_key else value

    @staticmethod
    def _parse_event(line: str):
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            return None
        if not isinstance(data, dict):
            return None
        if data.get("type") == "event_msg" and isinstance(data.get("payload"), dict):
            data = data["payload"]
        kind = data.get("type")
        if kind == "token_count":
            info = data.get("info")
            if not isinstance(info, dict):
                return None
            request_usage = token_usage(info.get("last_token_usage"))
            cumulative_usage = token_usage(info.get("total_token_usage"))
            if request_usage is None and cumulative_usage is None:
                return None
            usage_model = data.get("model") or info.get("model")
            return "usage", {
                "request": request_usage,
                "cumulative": cumulative_usage,
                "model": usage_model if isinstance(usage_model, str) else None,
            }
        if kind == "thread.started" and isinstance(data.get("thread_id"), str):
            return "thread", data["thread_id"]
        if kind in {"turn.completed", "task_complete"}:
            final = data.get("last_agent_message")
            return "completed", final.strip() if isinstance(final, str) else None, token_usage(data.get("usage"))
        if kind in {"turn.failed", "error"}:
            detail = data.get("message")
            if not isinstance(detail, str):
                error = data.get("error")
                detail = error.get("message") if isinstance(error, dict) else error
            return ("failed" if kind == "turn.failed" else "error"), str(detail or "AI 请求失败")[:1000]
        item = data.get("item")
        if not isinstance(item, dict):
            return None
        item_type = item.get("type")
        if kind in {"item.completed", "item.updated"} and item_type in {"agent_message", "assistant_message"}:
            text = item.get("text")
            if isinstance(text, str) and text.strip():
                phase = item.get("phase") or data.get("phase")
                if phase in {"commentary", "analysis", "justify", "confidence", "summary", "notification"}:
                    item_id = item.get("id")
                    return ("progress", text.strip(), item_id) if isinstance(item_id, str) else ("progress", text.strip())
                if kind == "item.completed":
                    return "assistant", text.strip()
        if kind in {"item.started", "item.completed"} and item_type in {"command_execution", "mcp_tool_call"}:
            phase = "开始" if kind == "item.started" else "完成"
            if item_type == "mcp_tool_call":
                activity = AgentRuntime._mcp_activity(item, phase)
                item_id = item.get("id")
                return ("activity", activity, item_id) if isinstance(item_id, str) else ("activity", activity)
            label = item.get("command") or item.get("tool") or item.get("name") or item_type
            activity = f"{phase}：{str(label)[:240]}"
            item_id = item.get("id")
            return ("activity", activity, item_id) if isinstance(item_id, str) else ("activity", activity)
        return None

    @staticmethod
    def _mcp_activity(item: dict, phase: str) -> str:
        titles = {
            "state_read": "读取世界状态", "history_read": "读取操作历史",
            "search_tools": "搜索几何工具", "describe_tool": "查看工具参数",
            "read_mcp_resource": "阅读几何工作流",
            "list_geometry_parts": "列出几何部件", "import_model": "导入模型",
            "instantiate_geometry_asset": "实例化几何资产",
            "query_entity_bounds": "测量实体边界",
            "geometry-observe-cells": "观察立方格",
            "geometry-read-cell-surface": "读取叶格表面",
            "geometry-refine-region": "递归细化区域",
            "geometry-measure-section": "测量截面",
            "geometry-match-section-contours": "配准截面轮廓",
            "model-prepare-surface-index": "补建表面坐标索引",
            "geometry-measure-projection": "测量投影",
            "geometry-measure-projection-distance": "测量投影距离",
            "query_entity_relation": "测量部件间几何关系",
            "motion-check-rotation": "检查连续旋转",
            "motion-check-translation": "检查连续平移",
            "model-export-geometry": "导出几何模型",
        }

        def object_value(value):
            if isinstance(value, dict):
                return value
            if isinstance(value, str):
                try:
                    parsed = json.loads(value)
                except json.JSONDecodeError:
                    return {}
                return parsed if isinstance(parsed, dict) else {}
            return {}

        envelope = object_value(item.get("arguments"))
        operation = envelope.get("name") if isinstance(envelope.get("name"), str) else None
        args = object_value(envelope.get("arguments"))
        if operation in {"call_tool", "angrid.call_tool"} and isinstance(args.get("name"), str):
            operation = args["name"]
            args = object_value(args.get("arguments"))
        operation = operation or item.get("tool") or item.get("name") or "MCP 工具"
        label = titles.get(operation, str(operation))

        source_message = args.get("source_message")
        if not isinstance(source_message, str):
            source_message = envelope.get("source_message")
        if isinstance(source_message, str):
            source_message = " ".join(source_message.split())[:280]

        targets = []
        entity_id = args.get("entity_id")
        part_id = args.get("part_id")
        if isinstance(entity_id, str):
            targets.append(entity_id + (f" / {part_id}" if isinstance(part_id, str) else ""))
        else:
            for entity_key, part_key in (("entity_a_id", "part_a_id"), ("entity_b_id", "part_b_id")):
                target_entity = args.get(entity_key)
                if isinstance(target_entity, str):
                    target_part = args.get(part_key)
                    targets.append(target_entity + (f" / {target_part}" if isinstance(target_part, str) else ""))
        if not targets and isinstance(args.get("entity_ids"), list):
            targets.extend(item_id for item_id in args["entity_ids"] if isinstance(item_id, str))
        if not targets and isinstance(args.get("part_ids"), list):
            targets.extend(str(item_id) for item_id in args["part_ids"] if isinstance(item_id, str))

        context = []
        if targets:
            context.extend(targets)
        depth, morton = args.get("depth"), args.get("morton")
        if isinstance(depth, int) and not isinstance(depth, bool):
            address = f"D{depth}"
            if isinstance(morton, int) and not isinstance(morton, bool):
                address += f" · Morton {morton}"
            context.append(address)
        target_size = args.get("target_cell_size_m")
        if isinstance(target_size, (int, float)) and not isinstance(target_size, bool):
            context.append(f"目标格宽 {target_size:g} m")
        source_path = args.get("source_path")
        if isinstance(source_path, str):
            context.append(source_path[:120])
        query = args.get("query")
        if isinstance(query, str):
            context.append(query[:120])

        result = object_value(item.get("result"))
        payload = result.get("structuredContent")
        if isinstance(payload, dict) and isinstance(payload.get("result"), dict):
            payload = payload["result"]
        if not isinstance(payload, dict):
            payload = object_value(result.get("result"))
        if not payload:
            blocks = result.get("content")
            if isinstance(blocks, list):
                payload = next((object_value(block.get("text")) for block in blocks
                                if isinstance(block, dict) and isinstance(block.get("text"), str)), {})
        if isinstance(payload.get("result"), dict):
            payload = payload["result"]
        if phase == "完成" and (result.get("isError") is True or payload.get("status") == "failed"):
            phase = "失败"

        description = source_message or " · ".join([label, *context])
        summary = f"{phase}：{description}"
        if phase in {"完成", "失败"}:
            receipt = visualization_receipt(operation, args, payload, {}, failed=phase == "失败")
            for key in ("result_summary", "evidence_summary"):
                fact = receipt.get(key)
                if fact and fact not in summary:
                    summary += " · " + fact
            if phase == "失败":
                error = payload.get("error") or payload.get("message") or result.get("error")
                if isinstance(error, str) and error:
                    summary += " · 错误 " + " ".join(error.split())[:160]
        return summary[:480]

    @staticmethod
    def _find_command(command: str | None):
        if not command:
            return None
        if os.name == "nt" and command.lower() == "codex":
            native = shutil.which("codex.exe")
            if native:
                return native
        candidate = shutil.which(command)
        if candidate:
            return candidate
        path = Path(command)
        return str(path.resolve()) if path.is_file() else None

    @staticmethod
    def _process_command(executable: str, arguments: list[str]):
        if os.name == "nt" and executable.lower().endswith((".cmd", ".bat")):
            return [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", "call", executable, *arguments], False
        return [executable, *arguments], False

    def close(self):
        with self._lock:
            processes = list(self._processes.values())
            workers = list(self._threads.values())
            self._cancelled.update(self._threads)
        for process in processes:
            if process.poll() is None:
                process.terminate()
        for thread in workers:
            thread.join()
        with self._store_lock:
            stores = list(self._stores.values())
            self._stores.clear()
        for store in stores:
            store.close()
