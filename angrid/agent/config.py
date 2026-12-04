"""Local Codex provider settings and per-project runtime configuration."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import sys

from ..protocol.tool_profiles import DEFAULT_TOOL_PROFILE, TOOL_PROFILES


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = PROJECT_ROOT / ".angrid" / "agent.json"
DOCUMENT_ID = re.compile(r"(?:default|[0-9a-f]{32})\Z")


@dataclass(frozen=True)
class AgentConfig:
    base_url: str
    model: str
    reasoning_effort: str
    api_key: str
    codex_command: str = "codex"
    tool_profile: str = DEFAULT_TOOL_PROFILE

    def __post_init__(self):
        if not isinstance(self.tool_profile, str) or self.tool_profile not in TOOL_PROFILES:
            raise ValueError("tool_profile 必须是 voxel 或 full")


def load_config(path: Path = DEFAULT_CONFIG_PATH) -> AgentConfig:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValueError(f"AI 配置文件不存在：{path}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"无法读取 AI 配置文件：{exc}") from exc

    provider = data.get("provider") if isinstance(data, dict) else None
    if not isinstance(provider, dict):
        raise ValueError("AI 配置缺少 provider 对象")

    base_url = provider.get("base_url")
    model = provider.get("model")
    reasoning_effort = provider.get("reasoning_effort", "high")
    api_key = provider.get("api_key")
    codex_command = data.get("codex_command", "codex")
    if not isinstance(base_url, str) or not base_url.startswith(("https://", "http://127.0.0.1", "http://localhost")):
        raise ValueError("provider.base_url 必须是 HTTPS 地址或本机回环地址")
    if not isinstance(model, str) or not model.strip():
        raise ValueError("provider.model 不能为空")
    if reasoning_effort not in {"low", "medium", "high", "xhigh"}:
        raise ValueError("provider.reasoning_effort 必须是 low、medium、high 或 xhigh")
    if not isinstance(api_key, str) or not api_key.strip():
        raise ValueError("provider.api_key 不能为空")
    if not isinstance(codex_command, str) or not codex_command.strip():
        raise ValueError("codex_command 不能为空")
    return AgentConfig(base_url.rstrip("/"), model.strip(), reasoning_effort, api_key.strip(), codex_command,
                       data.get("tool_profile", DEFAULT_TOOL_PROFILE))


def project_codex_home(document_id: str) -> Path:
    if not DOCUMENT_ID.fullmatch(document_id):
        raise ValueError("invalid document ID")
    return PROJECT_ROOT / ".angrid" / "agent-workspaces" / document_id


def write_codex_config(document_id: str, config: AgentConfig, port: int, trace_id: str | None = None,
                       task_brief: bool = False) -> Path:
    """Create isolated Codex state and pin its AnGrid MCP server to one project."""
    home = project_codex_home(document_id)
    home.mkdir(parents=True, exist_ok=True)
    mcp_url = f"http://127.0.0.1:{port}/project/{document_id}/"
    python_path = str(Path(sys.executable).resolve())
    adapter_args = ["-m", "angrid.transport.mcp", "--url", mcp_url, "--tool-profile", config.tool_profile]
    if task_brief:
        adapter_args.append("--task-brief")

    contents = "\n".join((
        f'model = {json.dumps(config.model)}',
        'model_provider = "angrid"',
        f'model_reasoning_effort = {json.dumps(config.reasoning_effort)}',
        'approval_policy = "never"',
        'sandbox_mode = "workspace-write"' if task_brief else 'sandbox_mode = "danger-full-access"',
        *(['project_doc_max_bytes = 0', 'features.plugins = false', 'features.apps = false',
           'features.skill_search = false'] if task_brief else []),
        '',
        '[model_providers.angrid]',
        'name = "AnGrid project provider"',
        f'base_url = {json.dumps(config.base_url)}',
        'wire_api = "responses"',
        'env_key = "ANGRID_CODEX_API_KEY"',
        'requires_openai_auth = false',
        '',
        '[mcp_servers.angrid]',
        f'command = {json.dumps(python_path)}',
        'args = ' + json.dumps(adapter_args),
        'cwd = ' + json.dumps(str(PROJECT_ROOT)),
        *(['required = true', 'tools.call_tool.approval_mode = "approve"'] if task_brief else []),
        *([f'env = {{ "ANGRID_TRACE_ID" = {json.dumps(trace_id)} }}'] if trace_id else []),
        'startup_timeout_sec = 30',
        'tool_timeout_sec = 360',
        '',
    ))
    path = home / "config.toml"
    if not path.is_file() or path.read_text(encoding="utf-8") != contents:
        path.write_text(contents, encoding="utf-8")
    return home


def subprocess_environment(document_id: str, config: AgentConfig, trace_id: str | None = None) -> dict[str, str]:
    environment = os.environ.copy()
    environment["CODEX_HOME"] = str(project_codex_home(document_id))
    environment["ANGRID_CODEX_API_KEY"] = config.api_key
    if trace_id:
        environment["ANGRID_TRACE_ID"] = trace_id
    environment["PYTHONPATH"] = str(PROJECT_ROOT) + os.pathsep + environment.get("PYTHONPATH", "")
    return environment
