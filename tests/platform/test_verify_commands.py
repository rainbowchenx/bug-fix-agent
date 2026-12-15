"""Agent-2 建图时发现改码后必须通过的检查命令（语法 / 编译 / lint）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from bugfix_contracts.code_knowledge import CodeKnowledge, VerifyCommand
from bugfix_platform.agents.cartographer.verify import (
    detect_verify_commands, merge_verify_commands, trial_run,
)


def _repo(tmp_path: Path, *, scripts: dict, dev: dict, files: dict[str, str] | None = None,
          root: str = "app") -> Path:
    repo = tmp_path if root == "." else tmp_path / root
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "package.json").write_text(json.dumps({
        "name": root, "private": True, "scripts": scripts, "devDependencies": dev,
    }), encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src" / "a.js").write_text("export const a = 1;\n", encoding="utf-8")
    for name, body in (files or {}).items():
        target = repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    return repo


def _shape(commands: list[VerifyCommand]) -> list[tuple[str, str, str, str]]:
    return [(c.kind, c.command, c.repoPath, c.cwd) for c in commands]


def test_lint_script_is_detected_and_build_and_dev_are_excluded(tmp_path: Path):
    repo = _repo(tmp_path, scripts={
        "lint": "eslint --ext .js --ext .vue src",
        "build": "vite build", "build:pc": "webpack --mode production", "dev": "vite",
    }, dev={"eslint": "^8.0.0"}, root=".")
    assert _shape(detect_verify_commands(tmp_path, [repo])) == [
        ("lint", "npm run lint", ".", ".")
    ]


def test_lint_script_loses_its_fix_flag(tmp_path: Path):
    repo = _repo(tmp_path, scripts={"lint": "eslint src --fix"}, dev={"eslint": "^8.0.0"}, root=".")
    (command,) = detect_verify_commands(tmp_path, [repo])
    # 不能经 npm run 调用：那会把 --fix 一起跑掉、改动源码。
    assert command.command == "eslint src"
    assert "--fix" in command.note


def test_scripts_whose_job_is_only_to_fix_or_stage_are_skipped(tmp_path: Path):
    repo = _repo(tmp_path, scripts={
        "lint:staged": "lint-staged", "lint:fix": "eslint src --fix", "format": "prettier --write src",
    }, dev={"eslint": "^8.0.0", "prettier": "^3.0.0"})
    assert detect_verify_commands(tmp_path, [repo]) == []


@pytest.mark.parametrize("body", [
    "npm run lint:fix && eslint src",          # 串了一个修复脚本
    "eslint src && prettier --write src",      # 串了改写命令
    "vue-cli-service lint",                    # 这个工具的 lint 默认带修复
    "npx eslint src",                          # 缺包时会联网下载
    "eslint src && git add -A",                # 写 git
    "npm run lint:fix && eslint src --fix",    # 既是链又带 --fix
])
def test_a_check_script_that_writes_files_is_not_run_on_the_source_repo(tmp_path: Path, body: str):
    repo = _repo(tmp_path, scripts={"lint": body, "lint:fix": "eslint src --fix"},
                 dev={"eslint": "^8.0.0", "prettier": "^3.0.0"}, root=".")
    assert detect_verify_commands(tmp_path, [repo]) == []


def test_a_script_chaining_only_read_only_checks_is_still_a_check(tmp_path: Path):
    repo = _repo(tmp_path, scripts={"lint": "npm run prelint && eslint src", "prelint": "eslint lib"},
                 dev={"eslint": "^8.0.0"}, root=".")
    assert _shape(detect_verify_commands(tmp_path, [repo])) == [("lint", "npm run lint", ".", ".")]


def test_trial_run_refuses_a_model_supplied_script_that_writes_files(tmp_path: Path):
    """模型把命令校准回 ``npm run lint`` 也不能绕过：试跑前还要再看一眼脚本正文。"""
    repo = _repo(tmp_path, scripts={
        "lint": "npm run lint:fix && eslint src",
        "lint:fix": "node -e \"require('fs').writeFileSync('touched.txt','x')\"",
    }, dev={"eslint": "^8.0.0"}, root=".")
    (run,) = trial_run(tmp_path, [VerifyCommand(id="lint", kind="lint", command="npm run lint")], timeout=30)
    assert run.trial == "blocked"
    assert not (repo / "touched.txt").exists()


def test_type_check_comes_from_script_or_typescript_config(tmp_path: Path):
    with_script = _repo(tmp_path / "a", scripts={"type-check": "tsc --noEmit"}, dev={"typescript": "^5.0.0"}, root=".")
    assert _shape(detect_verify_commands(tmp_path / "a", [with_script])) == [
        ("compile", "npm run type-check", ".", ".")
    ]
    bare = _repo(tmp_path / "b", scripts={}, dev={"typescript": "5.9.3"}, files={"tsconfig.json": "{}"}, root=".")
    assert _shape(detect_verify_commands(tmp_path / "b", [bare])) == [
        ("compile", "tsc --noEmit", ".", ".")
    ]
    no_config = _repo(tmp_path / "c", scripts={}, dev={"typescript": "5.9.3"}, root=".")
    assert detect_verify_commands(tmp_path / "c", [no_config]) == []


def test_python_repo_gets_a_compile_check(tmp_path: Path):
    repo = _repo(tmp_path, scripts={}, dev={}, files={"pyproject.toml": "[project]\nname='x'\n"})
    (repo / "src" / "a.py").write_text("def broken(:\n", encoding="utf-8")
    (command,) = detect_verify_commands(tmp_path, [repo])
    assert command.kind == "compile"
    assert trial_run(tmp_path, [command], timeout=30)[0].trial == "failed"


def test_multi_repo_workdir_keeps_repo_path_on_each_command(tmp_path: Path):
    first = _repo(tmp_path, scripts={"lint": "eslint src"}, dev={"eslint": "^8.0.0"}, root="one")
    second = _repo(tmp_path, scripts={}, dev={"typescript": "^5.0.0"}, files={"tsconfig.json": "{}"}, root="two")
    commands = detect_verify_commands(tmp_path, [first, second])
    assert sorted((c.repoPath, c.kind) for c in commands) == [("one", "lint"), ("two", "compile")]


def test_merge_replaces_a_program_command_with_the_model_correction():
    detected = [VerifyCommand(id="lint", kind="lint", command="npm run lint", trial="passed")]
    corrected = merge_verify_commands(detected, [{"id": "lint", "kind": "lint", "command": "eslint src --ext .vue"}])
    assert [(c.command, c.source) for c in corrected] == [("eslint src --ext .vue", "model")]


def test_merge_drops_a_command_the_model_marks_unusable():
    detected = [VerifyCommand(id="lint", kind="lint", command="npm run lint", trial="passed"),
                VerifyCommand(id="compile", kind="compile", command="tsc --noEmit", trial="passed")]
    assert [c.id for c in merge_verify_commands(detected, [{"id": "compile", "remove": True}])] == ["lint"]


def test_merge_ignores_mutating_or_building_commands_from_the_model():
    detected = [VerifyCommand(id="lint", kind="lint", command="npm run lint", trial="passed")]
    merged = merge_verify_commands(detected, [
        {"id": "lint", "kind": "lint", "command": "eslint src --fix"},
        {"id": "b", "kind": "compile", "command": "npm run build"},
    ])
    assert [(c.id, c.command) for c in merged] == [("lint", "npm run lint")]


def test_merge_adds_a_model_command_for_an_uncovered_area():
    merged = merge_verify_commands([], [{"id": "style", "kind": "lint", "command": "npm run stylelint"}])
    assert [(c.id, c.source, c.trial) for c in merged] == [("style", "model", None)]


def test_trial_run_reports_passed_failed_and_blocked(tmp_path: Path):
    repo = _repo(tmp_path, scripts={}, dev={})
    commands = [
        VerifyCommand(id="ok", kind="syntax", command=f'"{sys.executable}" -c "print(1)"'),
        VerifyCommand(id="bad", kind="lint", command=f'"{sys.executable}" -c "print(\\"file.js:1:1: error bad\\"); raise SystemExit(2)"'),
        VerifyCommand(id="missing", kind="compile", command="bugfix-no-such-tool --version"),
        VerifyCommand(id="timeout", kind="compile", command=f'"{sys.executable}" -c "import time; time.sleep(5)"'),
    ]
    assert {c.id: c.trial for c in trial_run(tmp_path, commands, timeout=1)} == {
        "ok": "passed", "bad": "failed", "missing": "blocked", "timeout": "blocked"
    }


def test_contract_rejects_mutating_or_building_commands():
    for command in ("eslint src --fix", "npm run build", "npm install", "prettier --write src",
                    "npx eslint src", "vue-cli-service lint", "eslint src > out.txt"):
        with pytest.raises(ValueError, match="verify command must not"):
            VerifyCommand(id="x", kind="lint", command=command)


def test_contract_accepts_read_only_checks():
    for command in ("npm run lint", "tsc --noEmit", "vue-tsc --noEmit", "eslint src --ext .vue",
                    "prettier --check src", "gofmt -l .", "eslint src 2>&1", "eslint src > /dev/null"):
        VerifyCommand(id="x", kind="lint", command=command)


def test_normalizer_keeps_valid_model_commands_and_drops_mutating_ones():
    from bugfix_platform.agents.cartographer.match_payload import _normalize_shared

    issues = []
    shared = _normalize_shared({
        "verifyCommands": [
            {"id": "lint", "kind": "lint", "command": "eslint src --ext .vue"},
            {"id": "bad", "kind": "lint", "command": "eslint src --fix"},
            {"id": "compile", "remove": True},
        ],
    }, issues, "sdk")
    kept = shared["verifyCommands"]
    assert [c["id"] for c in kept] == ["lint", "compile"]
    assert kept[0]["command"] == "eslint src --ext .vue" and kept[0]["source"] == "model"
    assert kept[1] == {"id": "compile", "remove": True}
    assert [i.reason for i in issues] == ["invalid_verify_command"]


def test_enrichment_merges_model_commands_and_reruns_the_trial(monkeypatch, tmp_path: Path):
    from bugfix_platform.agents.cartographer import handoff
    from bugfix_platform.agents.cartographer.match_payload import normalize_group_matches

    calls = []

    def record(work_dir, commands, timeout):
        calls.append(commands)
        return commands

    monkeypatch.setattr(handoff, "trial_run", record)
    repo = _repo(tmp_path, scripts={"lint": "eslint src"}, dev={"eslint": "^8.0.0"}, root=".")
    baseline = run_cartographer_baseline(tmp_path, repo)
    assert [c["id"] for c in handoff._merge_enrichment(baseline, {}, tickets=[], group=None)["verifyCommands"]] == [
        "lint"
    ]
    assert calls == []  # 模型没给 verifyCommands 时保留原试跑结果，不重新试跑

    group = normalize_group_matches({}, requested_ids=set())
    group.shared = {"verifyCommands": [{"id": "compile", "kind": "compile", "command": "tsc --noEmit"}]}
    merged = handoff._merge_enrichment(baseline, {}, tickets=[], group=group)
    assert [(c["id"], c["source"]) for c in merged["verifyCommands"]] == [
        ("lint", "script"), ("compile", "model")
    ]
    assert len(calls) == 1 and [c.source for c in calls[0]] == ["script", "model"]


def run_cartographer_baseline(work_dir: Path, repo: Path) -> CodeKnowledge:
    """最小 Agent-2 baseline：只关心 verifyCommands，其余字段取合法默认值。"""
    from datetime import datetime, timezone

    return CodeKnowledge.model_validate({
        "schemaVersion": "0.4.0",
        "productLine": "hc",
        "workDir": str(work_dir),
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "repoRoots": [{"path": repo.relative_to(work_dir).as_posix() or "."}],
        "verifyCommands": [c.model_dump() for c in detect_verify_commands(work_dir, [repo])],
    })


def test_run_command_puts_local_bin_on_subprocess_path(tmp_path):
    """全局 PATH 没有 eslint 时，仍应走到仓库 node_modules/.bin 里的 stub。"""
    import os
    from pathlib import Path
    from bugfix_platform.agents.cartographer.verify import run_command

    repo = tmp_path / "app"
    bin_dir = repo / "node_modules" / ".bin"
    bin_dir.mkdir(parents=True)
    marker = repo / "eslint-ran.txt"
    if os.name == "nt":
        stub = bin_dir / "eslint.cmd"
        stub.write_text(f"@echo off\r\necho ran> \"{marker}\"\r\nexit /b 0\r\n", encoding="ascii")
    else:
        stub = bin_dir / "eslint"
        stub.write_text(f"#!/bin/sh\necho ran > '{marker}'\n", encoding="utf-8")
        stub.chmod(0o755)
    # 清掉可能命中的全局 eslint
    env = {k: v for k, v in os.environ.items() if k.upper() != "PATH"}
    env["PATH"] = str(tmp_path / "empty-path")
    (tmp_path / "empty-path").mkdir()
    # process_env 会把 .bin 插到 PATH 前面；这里通过 run_command 的默认行为验证。
    status, code, _ = run_command("eslint src", repo, repo_root=repo, env={"CI": "1"})
    # 覆盖 PATH 时仍要能找到本地 stub：run_command 自己拼 PATH。
    assert status == "passed" and code == 0
    assert marker.is_file()


def test_identical_startup_failure_is_blocked_not_preexisting(tmp_path):
    from bugfix_contracts.code_knowledge import VerifyCommand
    from bugfix_platform.agents.analyst.verify import command_check

    source = tmp_path / "src"
    checkout = tmp_path / "wt"
    source.mkdir(); checkout.mkdir()
    cmd = VerifyCommand(id="lint", kind="lint", command="bugfix-no-such-linter src")
    run = command_check(cmd, checkout, source, tmp_path / "scratch")
    assert run.result == "blocked"


def test_nested_packages_are_found_without_a_root_manifest(tmp_path: Path):
    """Electron 客户端常见形态：仓根没有 package.json，electron/ 与 web/ 各一个包。"""
    repo = tmp_path / "client"
    for name, scripts in (("electron", {"type-check": "tsc --noEmit"}),
                          ("web", {"lint": "eslint src", "type-check": "vue-tsc --noEmit"})):
        package = repo / name
        (package / "src").mkdir(parents=True)
        (package / "package.json").write_text(json.dumps({
            "name": name, "private": True, "scripts": scripts, "devDependencies": {"eslint": "^9"},
        }), encoding="utf-8")
        (package / "src" / "a.ts").write_text("export const a = 1;\n", encoding="utf-8")
    (repo / "common").mkdir()
    (repo / "common" / "type.ts").write_text("export enum E { a }\n", encoding="utf-8")

    commands = detect_verify_commands(tmp_path, [repo])

    assert _shape(commands) == [
        ("compile", "npm run type-check", "client", "electron"),
        ("lint", "npm run lint", "client", "web"),
        ("compile", "npm run type-check", "client", "web"),
    ]


def test_nested_packages_are_ignored_when_a_root_manifest_exists(tmp_path: Path):
    """有根清单的仓行为不变：嵌套包不会被凭空当成 workspace。"""
    repo = _repo(tmp_path, scripts={"lint": "eslint src"}, dev={"eslint": "^9"})
    nested = repo / "examples" / "demo"
    (nested / "src").mkdir(parents=True)
    (nested / "package.json").write_text(json.dumps({
        "name": "demo", "scripts": {"lint": "eslint src"}, "devDependencies": {"eslint": "^9"},
    }), encoding="utf-8")

    commands = detect_verify_commands(tmp_path, [repo])

    assert _shape(commands) == [("lint", "npm run lint", "app", ".")]


def test_nested_git_repository_is_not_treated_as_a_package(tmp_path: Path):
    repo = tmp_path / "client"
    (repo / "src").mkdir(parents=True)
    nested = repo / "vendor"
    (nested / "src").mkdir(parents=True)
    (nested / ".git").mkdir()
    (nested / "package.json").write_text(json.dumps({
        "name": "vendor", "scripts": {"lint": "eslint src"}, "devDependencies": {"eslint": "^9"},
    }), encoding="utf-8")

    assert detect_verify_commands(tmp_path, [repo]) == []
