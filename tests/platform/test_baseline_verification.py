"""Project checks may be unavailable before an edit. Platform syntax never is optional."""
import pytest

from bugfix_contracts.code_knowledge import VerifyCommand
from bugfix_platform.agents.analyst import verify
from bugfix_platform.agents.cartographer import verify as discovery
from tests.platform.test_platform_checks import GOOD, _delivery

TYPECHECK = VerifyCommand(id="compile", kind="compile", command="vue-tsc --noEmit")
CRASH = ("blocked", 1, 'Search string not found: "/supportedTSExtensions = .')
OK = ("passed", 0, "")


def test_original_tool_crash_is_recorded_but_does_not_stop_commit(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(verify, "run_command", lambda cmd, *a, **kw: calls.append(cmd) or CRASH)
    ticket = _delivery(tmp_path, monkeypatch, deps=False, commands=[TYPECHECK],
                       patched=GOOD + "export const c = 3;\n")
    assert calls == [TYPECHECK.command]
    assert ticket.repairShas and ticket.verifyStatus == "passed"
    syntax, compile_check = ticket.suggestedVerify.commands
    assert syntax["result"] == "passed" and syntax["blocking"]
    assert compile_check["result"] == "blocked" and not compile_check["blocking"]
    assert compile_check["reason"] == "baseline_unavailable"
    assert "supportedTSExtensions" in compile_check["note"]
    report = (tmp_path / "art/analysis-report.md").read_text(encoding="utf-8")
    assert "通过，部分项目检查不可用" in report and "修改前不可用，不阻止提交" in report


def test_tool_breaks_only_after_edit(tmp_path, monkeypatch):
    outcomes = iter([OK, CRASH])
    monkeypatch.setattr(verify, "run_command", lambda *a, **kw: next(outcomes))
    ticket = _delivery(tmp_path, monkeypatch, deps=False, commands=[TYPECHECK],
                       patched=GOOD + "export const c = 3;\n")
    assert not ticket.repairShas and ticket.verifyStatus == "blocked"
    assert ticket.suggestedVerify.commands[-1]["blocking"]


def test_excluded_checks_alone_cannot_commit(tmp_path, monkeypatch):
    monkeypatch.setattr(verify, "run_command", lambda *a, **kw: CRASH)
    monkeypatch.setattr(verify, "syntax_check", lambda *a, **kw: [])
    ticket = _delivery(tmp_path, monkeypatch, deps=False, commands=[TYPECHECK],
                       patched=GOOD + "export const c = 3;\n")
    assert not ticket.repairShas and ticket.verifyStatus == "skipped"


def test_preflight_reuse_requires_same_baseline(tmp_path, monkeypatch):
    (tmp_path / "package.json").write_text("{}")
    monkeypatch.setattr(discovery, "run_command", lambda *a, **kw: CRASH)
    command, = discovery.trial_run(tmp_path, [TYPECHECK])
    calls = []
    monkeypatch.setattr(verify, "run_command", lambda *a, **kw: calls.append(1) or OK)
    first = verify.command_check(command, tmp_path, tmp_path, tmp_path / "first")
    assert not first.blocking and not calls
    (tmp_path / "tsconfig.json").write_text("{}")
    assert verify.command_check(command, tmp_path, tmp_path, tmp_path / "second").result == "passed"
    assert len(calls) == 2


def test_probe_or_stale_trial_is_not_proof_of_unavailability(tmp_path, monkeypatch):
    command = TYPECHECK.model_copy(update={"trial": "blocked"})
    outcomes = iter([OK, CRASH])
    monkeypatch.setattr(verify, "run_command", lambda *a, **kw: next(outcomes))
    check = verify.command_check(command, tmp_path, tmp_path, tmp_path / "logs")
    assert check.result == "blocked" and check.blocking


def test_cannot_find_module_with_source_position_is_a_diagnostic():
    text = "src/a.ts(7,8): error TS2307: Cannot find module 'foo'."
    assert discovery.recognizable_diagnostics(text)
    assert not discovery.startup_failure(text, 1)


@pytest.mark.parametrize(("name", "text", "expected"), [
    ("labels.json", '{"text":"//example"}', "passed"),
    ("labels.json", '{"a":1,}', "failed"),
    ("labels.json", "[NaN]", "failed"),
    ("tsconfig.app.json", '{/* a */"include":["src",],}', "passed"),
    ("jsconfig.json", '{"x":1/*oops}', "failed"),
    ("a.jsonc", '{"x":1/*comment*/2}', "failed"),
    ("a.jsonc", '{"x":",}","url":"https://a",}', "passed"),
    ("a.mts", "const x: number = ;", "failed"),
    ("a.cts", "const n: number = 1", "passed"),
])
def test_required_formats(tmp_path, name, text, expected):
    (tmp_path / name).write_text(text, encoding="utf-8")
    run, = verify.syntax_check(tmp_path, tmp_path, [(".", name)], tmp_path / "log")
    assert run.result == expected and run.blocking


def test_syntax_parser_omitting_one_file_fails_closed(tmp_path, monkeypatch):
    for name in ("a.js", "b.js"):
        (tmp_path / name).write_text(GOOD)
    monkeypatch.setattr(verify, "_syntax_pass", lambda *args: (
        "passed", {"files": {"a.js": []}, "added": [], "uncheckedTemplates": []}))
    result, = verify.syntax_check(tmp_path, tmp_path, [(".", "a.js"), (".", "b.js")], tmp_path / "log")
    assert result.result == "blocked" and result.blocking


def test_historical_failure_does_not_hide_other_repo_regression(tmp_path, monkeypatch):
    from bugfix_contracts.code_knowledge import RepoRoot
    from tests.platform.test_platform_checks import _scope_knowledge

    base, checkout = tmp_path / "base", tmp_path / "checkout"
    for root in (base, checkout):
        for repo in ("electron", "web"):
            folder = root / repo
            folder.mkdir(parents=True)
            (folder / "app.js").write_text(GOOD)
    knowledge = _scope_knowledge(base, [
        TYPECHECK.model_copy(update={"repoPath": "electron"}),
        VerifyCommand(id="lint", kind="lint", command="eslint .", repoPath="web"),
    ])
    knowledge.repoRoots = [RepoRoot(path=name) for name in ("electron", "web")]

    def run(cmd, cwd, **kwargs):
        if cwd.name == "electron":
            assert cwd.parent == base
            return CRASH
        return OK if cwd.parent == base else ("failed", 1, "app.js:5:2 error new error")

    monkeypatch.setattr(verify, "run_command", run)
    runs = verify.platform_checks(knowledge, checkout, base, [("electron", "app.js"), ("web", "app.js")],
                                  tmp_path / "logs")
    assert [(r.result, r.blocking) for r in runs] == [
        ("passed", True), ("passed", True), ("blocked", False), ("failed", True),
    ]


def test_unavailable_unit_script_is_not_run_again(tmp_path, monkeypatch):
    (tmp_path / "package.json").write_text('{"scripts":{"test:unit":"vue-cli-service test:unit"}}')
    command = VerifyCommand(id="unit", kind="test", command="npm run test:unit")
    missing = ("blocked", 1, 'ERROR command "test:unit" does not exist.')
    monkeypatch.setattr(discovery, "run_command", lambda *a, **kw: missing)
    checked, = discovery.trial_run(tmp_path, [command])
    monkeypatch.setattr(verify, "run_command", lambda *a, **kw: pytest.fail("repeated broken command"))
    run = verify.command_check(checked, tmp_path, tmp_path, tmp_path / "log")
    assert not run.blocking and run.reason == "baseline_unavailable"


def test_skill_startup_failure_matching_unavailable_baseline_never_retries(tmp_path, monkeypatch):
    import anyio

    (tmp_path / "SKILL.md").write_text("Run type checking", encoding="utf-8")
    monkeypatch.setattr(verify, "run_command", lambda *a, **kw: CRASH)
    calls = []

    def check(req, n):
        hooks = req.shell_checks
        anyio.run(hooks.before, {"tool_input": {"command": TYPECHECK.command}}, "tsc", None)
        anyio.run(hooks.after, {"hook_event_name": "PostToolUseFailure",
                                "error": "Exit code 1\n" + CRASH[2]}, "tsc", None)

    ticket = _delivery(tmp_path, monkeypatch, deps=False, commands=[TYPECHECK], requests=calls,
                       patched=GOOD + "export const c = 3;\n", skill_check=check)
    assert len(calls) == 1 and ticket.verifyStatus == "passed" and ticket.repairShas
    skill = ticket.suggestedVerify.commands[0]
    assert not skill["finalCandidate"] and not skill["blocking"] and skill["reason"] is None
