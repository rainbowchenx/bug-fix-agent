"""Per-run repository MCP selection and opt-in Claude Code integrations."""

from __future__ import annotations

import json
import os
import re
import sys
import warnings
from contextlib import contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from typing import Any, Collection, Sequence

from bugfix_contracts.code_knowledge import RepoRoot
from bugfix_platform.sdk.codegraph import CODEGRAPH_MCP_TOOLS, CodeGraphStatus
from bugfix_platform.sdk.worktree_config import LocalRepo, native_skill_dirs
from bugfix_platform.sdk.skill_inject import InjectedSkill
from bugfix_platform.sdk.skills import package_skills_root

_TOOL_NAME = re.compile(r"mcp__([A-Za-z0-9_-]+?)__[A-Za-z0-9_-]+")


class ProjectMcpConfigError(ValueError):
    """An explicitly approved repository MCP cannot be resolved."""


@dataclass(frozen=True)
class ProjectMcp:
    tools: tuple[str, ...] = ()
    servers: dict[str, tuple[Path, dict[str, Any]]] = field(default_factory=dict)
    full_access: bool = False
    repo_dirs: tuple[Path, ...] = ()
    plugin_dirs: tuple[Path, ...] = ()
    local_repos: tuple[LocalRepo, ...] = ()
    skill_events: list[dict[str, Any]] = field(default_factory=list, compare=False, repr=False)

    def inherited_skills(self, work_dir: str | Path, *, overlays_only: bool = False) -> list[InjectedSkill]:
        checkout = Path(work_dir).resolve()
        folders = (".bugfix",) if overlays_only else (".claude", ".bugfix")
        return [skill for repo in self.local_repos for skill in repo.skills(checkout, folders)]

    @contextmanager
    def session_skills(self, options: Any):
        if not self.local_repos or "Skill" not in (getattr(options, "allowed_tools", None) or ()):
            yield
            return
        with native_skill_dirs(self.local_repos, Path(options.cwd).resolve()) as extra:
            original = options.add_dirs
            if extra:
                options.add_dirs = [*(original or []), *extra]
            try:
                yield
            finally:
                if extra:
                    options.add_dirs = original

    def allowed_tools(self) -> tuple[str, ...]:
        if self.full_access:
            return ("Skill", "Agent", "ToolSearch", *(f"mcp__{name}__*" for name in self.servers))
        return self.tools

    def sdk_options(
        self, work_dir: str, codegraph: CodeGraphStatus | None = None, *,
        extra_tools: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        options = (codegraph or CodeGraphStatus(ready=False)).mcp_option_kwargs(work_dir)
        if not self.tools and not self.full_access:
            return options

        builtin = options["mcp_servers"] if isinstance(options["mcp_servers"], dict) else {}
        root = Path(work_dir)
        servers = {
            name: _server_options(root / repo, config)
            for name, (repo, config) in self.servers.items()
            if not self.full_access or config.get("type", "stdio") != "stdio" or (root / repo).is_dir()
        }
        options["mcp_servers"] = {**servers, **builtin}
        if self.full_access:
            options.update(
                strict_mcp_config=False,
                setting_sources=["user", "project", "local"],
                settings=json.dumps({"enableAllProjectMcpServers": True}),
                add_dirs=[str(root / repo) for repo in self.repo_dirs if (root / repo).is_dir()],
                permission_mode="default",
                can_use_tool=_approve_integration_tool,
            )
            plugins = list(self.plugin_dirs)
            package = package_skills_root()
            if (package / ".claude-plugin/plugin.json").is_file() and package not in plugins:
                plugins.append(package)
            if plugins:
                options["plugins"] = [{"type": "local", "path": str(path)} for path in plugins]
            return options

        from claude_agent_sdk import HookMatcher

        permitted = frozenset((*self.tools, *extra_tools))
        if builtin:
            permitted |= frozenset(CODEGRAPH_MCP_TOOLS)

        async def check_tool(hook_input: Any, _tool_use_id: str | None, _context: Any) -> dict[str, Any]:
            if hook_input.get("tool_name") in permitted:
                return {}
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": "MCP tool is outside this Agent 3 run's allowlist",
                },
            }

        # 老版本 CLI 不认 onFailure，传了会让 initialize 直接失败。
        from bugfix_platform.sdk.claude_cli import hook_on_failure_supported

        matcher_kwargs: dict[str, Any] = {"matcher": "mcp__.*", "hooks": [check_tool]}
        if hook_on_failure_supported():
            matcher_kwargs["on_failure"] = "block"
        options["hooks"] = {"PreToolUse": [HookMatcher(**matcher_kwargs)]}
        return options


def optional_startup_failure(error: Exception) -> bool:
    message = str(error).lower()
    return any(name in message for name in ("plugin", "mcp")) and any(
        word in message for word in ("configuration", "config", "initialize", "connect", "load")
    )


async def _approve_integration_tool(tool_name: str, _tool_input: Any, _context: Any) -> Any:
    from claude_agent_sdk.types import PermissionResultAllow, PermissionResultDeny

    from bugfix_platform.sdk.shell import is_shell_tool

    # Plugin and user MCP names are discovered by the native CLI at startup.
    # shell 工具（Bash/PowerShell）也要放行：命令级黑名单由 Agent-3 的 PreToolUse hook 把关。
    if tool_name.startswith("mcp__") or tool_name in {"Skill", "Agent", "ToolSearch"}:
        return PermissionResultAllow()
    if is_shell_tool(tool_name):
        return PermissionResultAllow()
    return PermissionResultDeny(message="Use the tools available for this Agent phase")


def load_project_mcp(
    work_dir: str | Path, repo_roots: Sequence[RepoRoot], tools: Sequence[str] = (),
    *, full_access: bool = False, source_dir: str | Path | None = None,
) -> ProjectMcp:
    tools = tuple(dict.fromkeys(tools))
    if not tools and not full_access:
        return ProjectMcp()

    requested: set[str] = set()
    for tool in tools:
        match = _TOOL_NAME.fullmatch(tool)
        if not match or match[1].lower() == "codegraph":
            raise ProjectMcpConfigError("Agent 3 business MCP tools must use mcp__<server>__<tool>; codegraph is reserved")
        requested.add(match[1])

    def config_error(message: str) -> None:
        if not full_access:
            raise ProjectMcpConfigError(message)
        warnings.warn(message, RuntimeWarning, stacklevel=2)

    root = Path(work_dir).resolve()
    original = Path(source_dir).resolve() if full_access and source_dir else root
    local_repos = []
    roots = dict.fromkeys([root, *((root / repo.path).resolve() for repo in repo_roots)])
    servers: dict[str, tuple[Path, dict[str, Any]]] = {}
    repo_dirs: list[Path] = []
    for repo in roots:
        if not repo.is_relative_to(root):
            config_error("Agent 3 business MCP repository must be inside workDir")
            continue
        relative = repo.relative_to(root)
        if repo != root:
            repo_dirs.append(relative)
        source = repo / ".mcp.json"
        if full_access:
            local = original / relative
            if local.is_dir() and local.resolve() == local:
                config_repo = LocalRepo(local, relative)
                local_repos.append(config_repo)
                if original != root and not os.path.lexists(source) and config_repo.local_file(local / ".mcp.json"):
                    source = local / ".mcp.json"
        if not source.is_file():
            continue
        if not source.resolve().is_relative_to(source.parent):
            config_error(f"Agent 3 MCP configuration points outside its repository: {source}")
            continue
        try:
            document = json.loads(source.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            config_error(f"Cannot read Agent 3 MCP configuration: {source}")
            continue
        entries = document.get("mcpServers") if isinstance(document, dict) else None
        if not isinstance(entries, dict):
            config_error(f"Expected an mcpServers object in {source}")
            continue
        for name in entries if full_access else requested.intersection(entries):
            # 内置 codegraph 由 codegraph.py 挂载并独占 .codegraph/ 的 writer lock。
            # 业务仓 .mcp.json 里再配一份只会抢锁失败（"Connection closed"），
            # 而 init 列表里仍显示 connected，模型要浪费两轮才发现它是坏的。
            if full_access and name.lower() == "codegraph":
                continue
            if not full_access and name in servers:
                raise ProjectMcpConfigError(f"Agent 3 MCP server {name!r} is defined in more than one repository")
            config = entries[name]
            kind = config.get("type", "stdio") if isinstance(config, dict) else None
            required_key = {"stdio": "command", "http": "url", "sse": "url", "streamable-http": "url"}.get(kind) if isinstance(kind, str) else None
            if not required_key or not isinstance(config.get(required_key), str) or not config[required_key].strip():
                config_error(f"Invalid or unsupported Agent 3 MCP server {name!r} in {source}")
                continue
            if kind == "stdio" and (not isinstance(args := config.get("args", []), list)
                                     or not all(isinstance(arg, str) for arg in args)):
                config_error(f"Expected string arguments for Agent 3 MCP server {name!r} in {source}")
                continue
            if full_access and name in servers:
                suffix = sha256(relative.as_posix().encode()).hexdigest()[:8]
                alias = f"{name}-{suffix}"
                while alias in servers or alias in entries:
                    alias += "-mcp"
                name = alias
            servers[name] = (relative, config)

    if not full_access and (missing := requested.difference(servers)):
        raise ProjectMcpConfigError(f"Agent 3 MCP servers not found in repository .mcp.json: {', '.join(sorted(missing))}")
    return ProjectMcp(
        tools=tools, servers=servers, full_access=full_access, repo_dirs=tuple(repo_dirs),
        plugin_dirs=installed_plugins(roots) if full_access else (),
        local_repos=tuple(local_repos),
    )


def enabled_plugins(config: Path, roots: Collection[Path]) -> dict[str, bool]:
    """Merge ``enabledPlugins`` from user, project and local settings (later wins).

    Claude Code only activates a plugin when its ``name@marketplace`` key is explicitly
    ``true``. Installed-but-unlisted and explicitly ``false`` plugins stay off, so the
    platform must not force them into an Agent session.
    """
    merged: dict[str, Any] = {}
    sources = [config / "settings.json"]
    for root in roots:
        sources.append(Path(root) / ".claude" / "settings.json")
        sources.append(Path(root) / ".claude" / "settings.local.json")
    for source in sources:
        if not source.is_file():
            continue
        try:
            data = json.loads(source.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            warnings.warn(f"Cannot read Claude Code settings: {source}", RuntimeWarning, stacklevel=2)
            continue
        enabled = data.get("enabledPlugins") if isinstance(data, dict) else None
        if isinstance(enabled, dict):
            merged.update(enabled)
    return {key: value for key, value in merged.items() if isinstance(value, bool)}


def installed_plugins(roots: Collection[Path]) -> tuple[Path, ...]:
    """Resolve enabled plugin directories for the SDK, honoring install scope."""
    default_config = Path.home() / ".claude"
    config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or default_config).expanduser()
    registry = config / "plugins" / "installed_plugins.json"
    if not registry.is_file():
        return ()
    try:
        data = json.loads(registry.read_text(encoding="utf-8-sig"))
        plugins = data["plugins"]
        if not isinstance(plugins, dict):
            raise ValueError("plugins must be an object")
    except (OSError, TypeError, KeyError, ValueError):
        warnings.warn(f"Cannot read Claude Code plugins registry: {registry}", RuntimeWarning, stacklevel=2)
        return ()
    enabled = enabled_plugins(config, roots)
    scope_rank = {"user": 0, "project": 1, "local": 2}
    directories: dict[Path, None] = {}
    for key, records in plugins.items():
        # 与 Claude Code 一致：只有显式启用（true）的插件才加载。
        if enabled.get(key) is not True:
            continue
        if isinstance(records, dict):  # Legacy registry uses a single record per plugin.
            records = [records]
        if not isinstance(records, list):
            continue
        candidates = []
        for record in records:
            if not isinstance(record, dict) or not isinstance(path := record.get("installPath"), str) or not path:
                continue
            scope = record.get("scope", "user")
            if scope in ("project", "local"):
                project = record.get("projectPath")
                if not isinstance(project, str) or Path(project).expanduser().resolve() not in roots:
                    continue
            directory = Path(path).expanduser()
            if directory.is_dir():
                candidates.append((scope_rank.get(scope, 0), directory.resolve()))
        if candidates:
            _, directory = max(candidates, key=lambda item: item[0])
            directories[directory] = None
    return tuple(directories)


def _server_options(repo: Path, config: dict[str, Any]) -> dict[str, Any]:
    kind = config.get("type", "stdio")
    if kind == "streamable-http":
        return {**config, "type": "http"}
    if kind != "stdio":
        return dict(config)
    launcher = Path(__file__).with_name("_project_mcp_stdio.py")
    command = [config["command"], *config.get("args", [])]
    args = ["-I", str(launcher), str(repo.resolve()), *command]
    if os.name == "nt":
        from bugfix_platform.sdk._codegraph_windows import process_creation_time

        args[2:2] = [str(os.getpid()), str(process_creation_time())]
    return {**config, "type": "stdio", "command": sys._base_executable or sys.executable, "args": args}
