"""Expose the command IDs declared by the user repair Skill to an SDK session."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable

from bugfix_contracts.repair import VerificationRun
from bugfix_platform.sdk.codegraph import CodeGraphStatus
from bugfix_platform.sdk.project_mcp import ProjectMcp
from bugfix_platform.sdk.skill_inject import InjectedSkill, repair_skill_commands


def repair_command_options(
    project: ProjectMcp,
    sdk_dir: str,
    skill: InjectedSkill | None,
    execute: Callable[[tuple[str, ...]], VerificationRun] | None,
    *,
    guidance: str,
    codegraph: CodeGraphStatus | None = None,
) -> tuple[dict[str, Any], tuple[str, ...], str]:
    commands = repair_skill_commands(skill) if execute is not None else ()
    if not commands:
        return project.sdk_options(sdk_dir, codegraph), (), ""

    server_name = "bugfix-repair-skill"
    while server_name in project.servers:
        server_name += "-internal"
    tool_name = f"mcp__{server_name}__run_command"
    extra_tools = (tool_name,)
    options = project.sdk_options(sdk_dir, codegraph, extra_tools=extra_tools)
    servers = options.get("mcp_servers")
    options["mcp_servers"] = {
        **(servers if isinstance(servers, dict) else {}),
        server_name: _repair_command_server(server_name, commands, execute),
    }
    command_list = "\n".join(
        f"{index}: {json.dumps(argv, ensure_ascii=False)}"
        for index, argv in enumerate(commands, 1)
    )
    prompt = (
        f"\n\nUse {tool_name} with a command_id from the list below. {guidance} "
        "Execution is optional. Call one command at a time and report only observed results.\n"
        + command_list
    )
    return options, extra_tools, prompt


def _repair_command_server(
    name: str, commands: tuple[tuple[str, ...], ...],
    execute: Callable[[tuple[str, ...]], VerificationRun],
) -> Any:
    import anyio
    from claude_agent_sdk import create_sdk_mcp_server, tool

    lock = anyio.Lock()

    schema = {
        "type": "object",
        "properties": {"command_id": {"type": "integer", "minimum": 1, "maximum": len(commands)}},
        "required": ["command_id"],
        "additionalProperties": False,
    }

    @tool("run_command", "Run one command explicitly declared in the user repair Skill by ID.", schema)
    async def run_command(args: dict[str, Any]) -> dict[str, Any]:
        command_id = args.get("command_id")
        if args.keys() != {"command_id"} or type(command_id) is not int or not 1 <= command_id <= len(commands):
            return {"content": [{"type": "text", "text": "Use a declared command_id only."}], "is_error": True}
        async with lock:
            run = await anyio.to_thread.run_sync(execute, commands[command_id - 1])
        output = ""
        if run.logRef:
            with Path(run.logRef).open("rb") as log:
                size = log.seek(0, os.SEEK_END)
                log.seek(max(0, size - 4096))
                output = log.read(4096).decode("utf-8", errors="replace")
        return {"content": [{"type": "text", "text": json.dumps({
            "command_id": command_id, "result": run.result, "exitCode": run.exitCode,
            "coverage": run.coverage, "logRef": run.logRef, "outputTail": output,
        }, ensure_ascii=False)}]}

    return create_sdk_mcp_server(name=name, tools=[run_command])
