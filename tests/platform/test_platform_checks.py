"""Agent-3 交付门禁的平台检查：语法 / 编译 / lint，改动前后对比。"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from bugfix_contracts.code_knowledge import VerifyCommand
from bugfix_platform.agents.analyst.verify import command_check, syntax_check
from tests.platform.test_batch_worktree import init_repo

GOOD = "export const a = 1;\nexport function f(x) { return x + 1; }\n"
BROKEN = "export const b = (1, 2;\n"


def _parser_deps() -> Path:
    """语法检查测试用的一份真实 TypeScript 解析器。

    平台不内置解析器（用户仓自带依赖），测试也不联网装包：只用
    ``BUGFIX_TEST_NODE_MODULES`` 指向的本机已有依赖，没指定就跳过，
    不假装验证过。
    """
    base = os.environ.get("BUGFIX_TEST_NODE_MODULES", "").strip()
    if not base:
        pytest.skip("set BUGFIX_TEST_NODE_MODULES to a node_modules directory holding typescript")
    deps = Path(base)
    if not (deps / "typescript" / "package.json").is_file():
        pytest.skip(f"typescript is not installed under {deps}")
    return deps


def _with_deps(repo: Path, deps: Path) -> None:
    (repo / "node_modules").mkdir(exist_ok=True)
    shutil.copytree(deps / "typescript", repo / "node_modules" / "typescript")


def _syntax(tmp_path: Path, *, deps: bool, after: str) -> object:
    source, checkout = tmp_path / "source", tmp_path / "checkout"
    for root in (source, checkout):
        (root / "src").mkdir(parents=True)
    if deps:
        _with_deps(source, _parser_deps())
    (source / "src" / "a.js").write_text(GOOD, encoding="utf-8")
    (source / "src" / "old.js").write_text(BROKEN, encoding="utf-8")
    (checkout / "src" / "a.js").write_text(after, encoding="utf-8")
    (checkout / "src" / "old.js").write_text(BROKEN, encoding="utf-8")
    files = [(".", "src/a.js"), (".", "src/old.js")]
    return syntax_check(checkout, source, files, tmp_path / "scratch")


def test_syntax_check_reports_every_broken_candidate_file(tmp_path: Path):
    (broken,) = _syntax(tmp_path, deps=True, after=BROKEN)
    assert broken.result == "failed" and broken.exitCode == 1
    log = Path(broken.logRef).read_text(encoding="utf-8")
    assert "src/a.js" in log
    assert "old.js" in log


def test_syntax_check_rejects_an_unparseable_second_target(tmp_path: Path):
    (fixed,) = _syntax(tmp_path, deps=True, after=GOOD + "export const c = 3;\n")
    assert fixed.result == "failed" and fixed.exitCode == 1


def test_syntax_check_does_not_allow_a_new_file_to_mask_a_broken_target(tmp_path: Path):
    source, checkout = tmp_path / "source", tmp_path / "checkout"
    for root in (source, checkout):
        (root / "src").mkdir(parents=True)
    _with_deps(source, _parser_deps())
    (source / "src" / "old.js").write_text(BROKEN, encoding="utf-8")
    (checkout / "src" / "old.js").write_text(BROKEN, encoding="utf-8")
    (checkout / "src" / "new.js").write_text(GOOD, encoding="utf-8")
    files = [(".", "src/old.js"), (".", "src/new.js")]
    (run,) = syntax_check(checkout, source, files, tmp_path / "scratch")
    assert run.result == "failed" and "old.js" in Path(run.logRef).read_text(encoding="utf-8")


def test_syntax_check_requires_a_moved_error_to_be_fixed(tmp_path: Path):
    source, checkout = tmp_path / "source", tmp_path / "checkout"
    for root in (source, checkout):
        (root / "src").mkdir(parents=True)
    _with_deps(source, _parser_deps())
    (source / "src" / "old.js").write_text(BROKEN, encoding="utf-8")
    (checkout / "src" / "old.js").write_text("// one\n// two\n" + BROKEN, encoding="utf-8")
    (run,) = syntax_check(checkout, source, [(".", "src/old.js")], tmp_path / "scratch")
    assert run.result == "failed"


def test_syntax_check_still_fails_on_a_second_copy_of_an_existing_error(tmp_path: Path):
    source, checkout = tmp_path / "source", tmp_path / "checkout"
    for root in (source, checkout):
        (root / "src").mkdir(parents=True)
    _with_deps(source, _parser_deps())
    (source / "src" / "old.js").write_text(BROKEN, encoding="utf-8")
    (checkout / "src" / "old.js").write_text(BROKEN + BROKEN, encoding="utf-8")
    (run,) = syntax_check(checkout, source, [(".", "src/old.js")], tmp_path / "scratch")
    assert run.result == "failed"


def test_syntax_check_is_blocked_without_a_parser(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("bugfix_platform.agents.analyst.verify._node", lambda: None)
    (run,) = _syntax(tmp_path, deps=False, after=BROKEN)
    assert run.result == "blocked" and run.exitCode is None


def _lint(tmp_path: Path, *, absolute: bool = False) -> VerifyCommand:
    """一条行为可控的「lint」：参数文件里含 BAD 的行报 ``file:line:1  error  BAD marker``。

    ``absolute`` 模仿 eslint 默认格式：文件绝对路径单独一行，问题缩进列在下面。
    """
    script = tmp_path / "lint.py"
    report = (
        "            print(os.path.abspath(name))\n"
        "            print(f'  {number}:1  error  BAD marker  rule/x')\n"
        if absolute else
        "            print(f'{name}:{number}:1  error  BAD marker  rule/x')\n"
    )
    script.write_text(
        "import os, sys\n"
        "bad = False\n"
        "for name in sys.argv[1:]:\n"
        "    for number, line in enumerate(open(name, encoding='utf-8'), 1):\n"
        "        if 'BAD' in line:\n"
        + report +
        "            bad = True\n"
        "sys.exit(1 if bad else 0)\n",
        encoding="utf-8",
    )
    import sys

    return VerifyCommand(id="lint", kind="lint", command=f'"{sys.executable}" "{script}"', files="src/*.js")


def _command(tmp_path: Path, before: str, after: str, *, absolute: bool = False) -> object:
    source, checkout = tmp_path / "source", tmp_path / "checkout"
    for root, body in ((source, before), (checkout, after)):
        (root / "src").mkdir(parents=True, exist_ok=True)
        (root / "src" / "a.js").write_text(body, encoding="utf-8")
    return command_check(_lint(tmp_path, absolute=absolute), checkout, source, tmp_path / "scratch")


def test_command_check_ignores_where_the_checkout_lives(tmp_path: Path):
    # eslint 打印绝对路径：源仓与 worktree 路径不同，存量问题不能因此算成新增。
    run = _command(tmp_path, "BAD here\nok\n", "BAD here\nchanged\n", absolute=True)
    assert run.result == "passed"


def test_command_check_with_absolute_paths_still_fails_on_a_new_problem(tmp_path: Path):
    run = _command(tmp_path, "ok\n", "BAD new\n", absolute=True)
    assert run.result == "failed"
    assert "BAD marker" in Path(run.logRef).read_text(encoding="utf-8").splitlines()[0]


def test_command_check_fails_on_a_new_problem(tmp_path: Path):
    run = _command(tmp_path, "ok\n", "BAD one\n")
    assert run.result == "failed" and run.exitCode == 1


def test_command_check_passes_when_a_shifted_existing_problem_keeps_its_line_number_change(tmp_path: Path):
    # 改动让存量问题从第 2 行挪到第 3 行：行号变了，但不是新增问题。
    run = _command(tmp_path, "ok\nBAD here\n", "new line\nok\nBAD here\n")
    assert run.result == "passed"
    # 退出码如实记录：命令确实以非 0 结束，不伪造成 0。
    assert run.exitCode == 1


def test_command_check_is_blocked_when_the_tool_is_missing(tmp_path: Path):
    source, checkout = tmp_path / "source", tmp_path / "checkout"
    for root in (source, checkout):
        (root / "src").mkdir(parents=True)
    missing = VerifyCommand(id="lint", kind="lint", command="bugfix-no-such-tool src")
    run = command_check(missing, checkout, source, tmp_path / "scratch")
    assert run.result == "blocked" and run.exitCode is None


def test_command_check_refuses_a_script_that_writes_files(tmp_path: Path):
    """「改动前」那一遍跑在源仓上：脚本正文会写文件就一次都不跑。"""
    import json

    source, checkout = tmp_path / "source", tmp_path / "checkout"
    for root in (source, checkout):
        (root / "src").mkdir(parents=True)
        (root / "src" / "a.js").write_text("ok\n", encoding="utf-8")
        (root / "package.json").write_text(json.dumps({"scripts": {
            "lint": "npm run lint:fix && eslint src",
            "lint:fix": "node -e \"require('fs').writeFileSync('touched.txt','x')\"",
        }}), encoding="utf-8")
    command = VerifyCommand(id="lint", kind="lint", command="npm run lint")
    run = command_check(command, checkout, source, tmp_path / "scratch")
    assert run.result == "blocked"
    assert not (source / "touched.txt").exists() and not (checkout / "touched.txt").exists()


def _delivery(
    tmp_path: Path, monkeypatch, *, patched: str | list[str], deps: bool = True,
    requests: list | None = None, commands=(), skill_check=None,
) -> object:
    """走完整的 run_analyst：补丁把 src/a.js 改成 ``patched``，其余不变。

    ``patched`` 为列表时按改码轮次依次取值（最后一个值重复使用）。
    """
    from bugfix_contracts import CodeKnowledge
    from bugfix_platform.agents.analyst import run_analyst
    from bugfix_platform.sdk.analyze import AnalyzeResult
    from bugfix_platform.sdk.fix import FixResult
    from tests.platform.test_batch_worktree import git
    from tests.platform.test_repair_entry import _batch, _knowledge

    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    source = tmp_path / "source"
    init_repo(source, "src/a.js", GOOD)
    if deps:
        _with_deps(source, _parser_deps())
    # node_modules 不进版本库，和真实业务仓一致。
    (source / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
    git(source, "add", ".gitignore")
    git(source, "commit", "-m", "ignore dependencies")
    knowledge = CodeKnowledge.model_validate({
        **_knowledge(source).model_dump(),
        "defectCodeMatches": [], "verifyCommands": list(commands),
    })

    def analyze(req):
        return AnalyzeResult(ok=True, source="sdk", payload={
            **req.routed,
            "outcome": "plan_only",
            "rootCause": {"summary": "a is computed wrongly"},
            "proposedFix": {"summary": "fix a", "targetFiles": ["src/a.js"]},
            "localization": {"candidates": [{"path": "src/a.js", "snippet": GOOD.strip()}]},
        })

    bodies = patched if isinstance(patched, list) else [patched]
    calls: list = [] if requests is None else requests

    def fix(req):
        calls.append(req)
        body = bodies[min(len(calls), len(bodies)) - 1]
        (Path(req.worktree_path) / "src" / "a.js").write_text(body, encoding="utf-8")
        if skill_check:
            skill_check(req, len(calls))
        return FixResult(ok=True, source="sdk", payload={
            "commitMessage": "fix: correct a",
            "targetQuote": req.ticket.expected or req.ticket.observed or req.ticket.title,
            "changedLine": body.splitlines()[-1],
            "semanticReviewStatus": "passed", "semanticReviewExecuted": True,
            "semanticReview": "a is now correct",
        })

    report = run_analyst(
        work_dir=source, defect_batch=_batch(), code_knowledge=knowledge,
        analyze_fn=analyze, fix_fn=fix, apply_fix=True, artifact_dir=tmp_path / "art",
        repair_skill_path=tmp_path / "SKILL.md" if skill_check else None,
    )
    return report.tickets[0]


def test_delivery_is_blocked_by_a_new_syntax_error(tmp_path: Path, monkeypatch):
    ticket = _delivery(tmp_path, monkeypatch, patched=BROKEN)
    assert ticket.outcome == "plan_only" and ticket.patch is None
    assert ticket.verifyStatus == "failed"
    assert any(c["result"] == "failed" and c["coverage"] == "syntax" for c in ticket.suggestedVerify.commands)


def test_failed_check_is_fed_back_and_the_corrected_edit_is_delivered(tmp_path: Path, monkeypatch):
    requests: list = []
    ticket = _delivery(
        tmp_path, monkeypatch, patched=[BROKEN, GOOD + "export const c = 3;\n"], requests=requests,
    )
    assert len(requests) == 2
    feedback = " ".join(requests[1].analysis.get("retryFeedback") or [])
    assert "syntax" in feedback and "src/a.js" in feedback, feedback
    assert requests[1].analysis["engineeringRetry"]["failedChecks"] == ["syntax"]
    assert ticket.outcome == "patch_ready" and ticket.repairShas
    assert ticket.verifyStatus == "passed"


def test_edit_that_never_passes_stops_after_three_tries(tmp_path: Path, monkeypatch):
    requests: list = []
    ticket = _delivery(tmp_path, monkeypatch, patched=BROKEN, requests=requests)
    assert len(requests) == 3
    assert ticket.outcome == "plan_only" and ticket.patch is None
    assert ticket.verifyStatus == "failed"


def test_unexecutable_check_does_not_trigger_a_retry(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("bugfix_platform.agents.analyst.verify._node", lambda: None)
    requests: list = []
    ticket = _delivery(
        tmp_path, monkeypatch, patched=GOOD + "export const c = 3;\n", deps=False, requests=requests,
    )
    assert len(requests) == 1
    # 环境阻塞不触发改码重试，也不自动提交。
    assert ticket.outcome == "plan_only"
    assert ticket.repairShas is None
    assert ticket.verifyStatus == "blocked"


def test_delivery_goes_through_when_the_edit_parses(tmp_path: Path, monkeypatch):
    ticket = _delivery(tmp_path, monkeypatch, patched=GOOD + "export const c = 3;\n")
    assert ticket.outcome == "patch_ready" and ticket.repairShas
    assert ticket.verifyStatus == "passed"


def test_unexecutable_check_is_recorded_and_blocks_delivery(tmp_path: Path, monkeypatch):
    """平台解析器无法执行时，即使项目检查可以降级也不能放行。"""
    monkeypatch.setattr("bugfix_platform.agents.analyst.verify._syntax_pass", lambda *a: ("blocked", None))
    ticket = _delivery(tmp_path, monkeypatch, patched=GOOD + "export const c = 3;\n", deps=False)
    assert ticket.outcome == "plan_only" and ticket.repairShas is None
    assert ticket.diagnosticPatch is not None
    blocked = [c for c in ticket.suggestedVerify.commands if c["result"] == "blocked"]
    assert blocked and blocked[0]["coverage"] == "syntax"
    assert any("not executed" in step and "parser not found" in step for step in ticket.suggestedVerify.steps)


def _scope_knowledge(source: Path, commands: list[VerifyCommand]) -> object:
    from bugfix_contracts.code_knowledge import CodeKnowledge, RepoRoot

    return CodeKnowledge(
        schemaVersion="0.4.0", productLine="x", workDir=str(source), partial=False,
        generatedAt="2026-01-01T00:00:00Z", repoRoots=[RepoRoot(path=".")],
        cartographyProfile="electron_node", verifyCommands=commands,
    )


def test_shared_directory_outside_the_package_is_covered_by_tsconfig_include(tmp_path: Path):
    """仓根的共享目录被包的 tsconfig include 时，类型检查仍要选中（cwd 包含判断会漏）。"""
    from bugfix_platform.agents.analyst.verify import check_scope

    source = tmp_path / "source"
    (source / "web" / "src").mkdir(parents=True)
    (source / "common").mkdir()
    (source / "web" / "src" / "a.ts").write_text(GOOD, encoding="utf-8")
    (source / "common" / "type.ts").write_text(GOOD, encoding="utf-8")
    (source / "web" / "tsconfig.app.json").write_text(json.dumps({
        "include": ["src/**/*", "../common/*"],
    }), encoding="utf-8")
    command = VerifyCommand(id="compile@web", kind="compile", command="npm run type-check",
                            repoPath=".", cwd="web", source="script")
    knowledge = _scope_knowledge(source, [command])

    _, selected = check_scope(knowledge, source, [(".", "common/type.ts")])

    assert [(cmd.kind, cmd.cwd, paths) for cmd, paths in selected] == [("compile", "web", [])]


def test_file_outside_every_package_stays_uncovered_without_tsconfig_proof(tmp_path: Path):
    from bugfix_platform.agents.analyst.verify import check_scope

    source = tmp_path / "source"
    (source / "web" / "src").mkdir(parents=True)
    (source / "common").mkdir()
    (source / "common" / "type.ts").write_text(GOOD, encoding="utf-8")
    (source / "web" / "tsconfig.json").write_text(json.dumps({"include": ["src"]}), encoding="utf-8")
    command = VerifyCommand(id="compile@web", kind="compile", command="npm run type-check",
                            repoPath=".", cwd="web", source="script")
    knowledge = _scope_knowledge(source, [command])

    _, selected = check_scope(knowledge, source, [(".", "common/type.ts")])

    assert selected == []


def test_lint_is_not_selected_for_a_file_outside_its_directory(tmp_path: Path):
    """只有类型检查按 tsconfig 扩覆盖；逐文件 lint 不能越出命令目录。"""
    from bugfix_platform.agents.analyst.verify import check_scope

    source = tmp_path / "source"
    (source / "web" / "src").mkdir(parents=True)
    (source / "common").mkdir()
    (source / "common" / "type.ts").write_text(GOOD, encoding="utf-8")
    (source / "web" / "tsconfig.json").write_text(json.dumps({"include": ["src", "../common/*"]}),
                                                  encoding="utf-8")
    lint = VerifyCommand(id="lint@web", kind="lint", command="eslint src", repoPath=".", cwd="web")
    knowledge = _scope_knowledge(source, [lint])

    _, selected = check_scope(knowledge, source, [(".", "common/type.ts")])

    assert selected == []


def test_frozen_baseline_is_the_before_side_for_every_profile(tmp_path: Path):
    """非微前端也用冻结输入副本做「改动前」，多仓联动时源仓被改动不会带偏基准。"""
    import sys

    from bugfix_contracts.code_knowledge import CodeKnowledge, RepoRoot
    from bugfix_platform.agents.analyst.verify import platform_checks

    probe = tmp_path / "probe.py"
    probe.write_text("import os\nprint(os.getcwd())\n", encoding="utf-8")
    source, base, checkout = (tmp_path / name for name in ("source", "base", "checkout"))
    for root in (source, base, checkout):
        (root / "src").mkdir(parents=True)
        (root / "package.json").write_text('{"name":"x"}', encoding="utf-8")
        (root / "src" / "a.js").write_text("export const a = 1;\n", encoding="utf-8")
    (checkout / "src" / "a.js").write_text("export const a = 2;\n", encoding="utf-8")
    knowledge = CodeKnowledge(
        schemaVersion="0.4.0", productLine="x", workDir=str(source), partial=False,
        generatedAt="2026-01-01T00:00:00Z", repoRoots=[RepoRoot(path=".")],
        cartographyProfile="device_web",
        verifyCommands=[VerifyCommand(id="lint", kind="lint",
                                      command=f'"{sys.executable}" "{probe}"', repoPath=".", cwd=".")],
    )

    runs = platform_checks(knowledge, checkout, source, [(".", "src/a.js")],
                           tmp_path / "scratch", baseline=base)

    log = Path(runs[-1].logRef).read_text(encoding="utf-8")
    assert str(base) in log.split("== after")[0]
    assert str(source) not in log.split("== after")[0].split("== before")[1]


@pytest.mark.parametrize("mode", ["failure", "environment", "success", "no_platform", "syntax_failure"])
def test_skill_receipts_neither_gate_nor_replace_platform_checks(tmp_path, monkeypatch, mode):
    import anyio

    calls = []
    (tmp_path / "SKILL.md").write_text("Read the test environment", encoding="utf-8")
    if mode == "no_platform":
        monkeypatch.setattr("bugfix_platform.agents.analyst.attempt.platform_checks", lambda *a, **kw: [])

    def check(req, n):
        hooks = req.shell_checks
        identifier = f"check-{n}"
        command = "lookup --password=example-secret"
        anyio.run(hooks.before, {"tool_input": {"command": command}}, identifier, None)
        error = {"environment": "Exit code 127\nsh: lookup: not found",
                 "failure": "Exit code 1\nno matching records"}.get(mode)
        event = {"hook_event_name": "PostToolUseFailure", "error": error} if error else {
            "hook_event_name": "PostToolUse", "tool_response": "token=example-secret",
        }
        anyio.run(hooks.after, event, identifier, None)

    patched = BROKEN if mode == "syntax_failure" else GOOD + "export const b = 9;\n"
    ticket = _delivery(tmp_path, monkeypatch, requests=calls, skill_check=check, patched=patched)
    assert len(calls) == (3 if mode == "syntax_failure" else 1)
    expected = {"syntax_failure": "failed", "no_platform": "skipped"}.get(mode, "passed")
    assert ticket.verifyStatus == expected and bool(ticket.repairShas) == (expected == "passed")
    receipt = ticket.suggestedVerify.commands[0]
    assert receipt["backend"] == "claude_bash" and not receipt["blocking"] and not receipt["finalCandidate"]
    assert receipt["result"] == {"failure": "failed", "environment": "blocked"}.get(mode, "passed")
    assert "example-secret" not in str(receipt) + Path(receipt["logRef"]).read_text(encoding="utf-8")


def test_retry_diagnostics_include_after_locations_without_baseline(tmp_path):
    from bugfix_contracts.repair import VerificationRun
    from bugfix_platform.agents.analyst.loop import retry_diagnostics

    log = tmp_path / "lint.log"
    log.write_text("new errors\n== before (failed) ==\nold.ts:4:6 error baseline\n"
                   "== after (failed) ==\n" + "loading\n" * 200 +
                   "foo.ts(51,2): error TS1234\nbar.ts(3,4): error TS2222\ntoken=secret\n", encoding="utf-8")
    run = VerificationRun(command=["tsc"], coverage="compile", logRef=str(log), result="failed")
    feedback = retry_diagnostics([run])
    assert "foo.ts(51,2)" in feedback and "bar.ts(3,4)" in feedback
    assert "old.ts" not in feedback and "secret" not in feedback
