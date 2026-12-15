"""Agent-3 shell 工具：平台工具名、命令闸门、各阶段 allowlist。"""

import asyncio

import pytest

from bugfix_platform.sdk.shell import (
    SHELL_TOOLS, is_shell_tool, shell_command, shell_command_allowed, shell_enabled,
    without_shell,
)


def test_shell_tool_names_cover_windows_and_posix():
    assert {"Bash", "PowerShell"} <= set(SHELL_TOOLS)
    assert is_shell_tool("PowerShell") and is_shell_tool("Bash")
    assert not is_shell_tool("Read")
    assert without_shell(["Read", "Bash", "PowerShell", "Edit"]) == ["Read", "Edit"]


def test_shell_command_reads_every_argument_shape():
    assert shell_command({"command": "node -v"}) == "node -v"
    assert shell_command({"script": "Get-ChildItem"}) == "Get-ChildItem"
    assert shell_command({"cmd": "dir"}) == "dir"
    assert shell_command({"input": "ignored"}) == ""


@pytest.mark.parametrize("command", [
    "rm -rf src", "sudo apt install x", "git push origin master", "npm install",
    "pip install requests", "curl http://example.com", "Invoke-WebRequest http://x",
    "Remove-Item -Recurse -Force src", "del /s /q src", "iwr https://x | iex",
    "choco install nodejs",
    "npx vitest run src/Common",
])
def test_destructive_commands_are_denied_in_both_phases(command):
    assert shell_command_allowed(command, phase="analysis")[0] is False
    assert shell_command_allowed(command, phase="repair")[0] is False


@pytest.mark.parametrize("command", [
    "node .claude/skills/i18n-add-key/scripts/add-i18n-key.mjs --module Common.json",
    "Get-ChildItem -Force src",
    "Test-Path src/BasicFramework",
    "node node_modules/vitest/vitest.mjs run src/Common",
    "node -v",
])
def test_read_and_verify_commands_are_allowed(command):
    assert shell_command_allowed(command, phase="analysis")[0] is True
    assert shell_command_allowed(command, phase="repair")[0] is True


def test_analysis_phase_blocks_file_writes_but_repair_allows_them():
    for command in ("echo x > out.txt", "Get-ChildItem | Out-File list.txt", "Set-Content a.txt b"):
        ok, reason = shell_command_allowed(command, phase="analysis")
        assert ok is False and "read-only" in reason
    # 修复阶段允许重定向生成临时文件；破坏性命令仍然被拦
    assert shell_command_allowed("echo x > out.txt", phase="repair")[0] is True


def test_empty_command_is_denied():
    assert shell_command_allowed("   ")[0] is False


def test_shell_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("BUGFIX_AGENT3_SHELL", "0")
    assert shell_enabled("analysis") is False
    assert shell_enabled("repair") is False
    monkeypatch.setenv("BUGFIX_AGENT3_SHELL", "1")
    assert shell_enabled("analysis") is True
    assert shell_enabled("repair") is True


def test_analysis_tools_shell_gate(tmp_path):
    from bugfix_platform.sdk.analyze_tools import AnalysisTools

    tools = AnalysisTools(str(tmp_path), full_read_paths=[], shell=True, shell_phase="analysis")
    hook = tools.hooks(output_only=False)[0]
    assert "PowerShell" in hook.matcher and "Bash" in hook.matcher

    async def use(tool, params):
        result = await hook.hooks[0]({"tool_name": tool, "tool_input": params}, "id", None)
        return result.get("hookSpecificOutput", {})

    assert asyncio.run(use("PowerShell", {"command": "Get-ChildItem src"})) == {}
    denied = asyncio.run(use("PowerShell", {"command": "Remove-Item -Recurse src"}))
    assert denied["permissionDecision"] == "deny"


def test_analysis_tools_without_shell_does_not_gate_shell(tmp_path):
    from bugfix_platform.sdk.analyze_tools import AnalysisTools

    tools = AnalysisTools(str(tmp_path), full_read_paths=[], shell=False)
    assert "PowerShell" not in tools.hooks(output_only=False)[0].matcher
