"""Regression cases for a Git superproject with one shared npm installation."""

import json
import shutil
from pathlib import Path

import pytest

from bugfix_contracts.code_knowledge import VerifyCommand
from bugfix_platform.agents.analyst.verify import platform_checks
from bugfix_platform.agents.cartographer.verify import trial_run
from bugfix_platform.sdk.shell import shell_command_allowed
from tests.platform.test_repair_entry import _knowledge

LINT = VerifyCommand(id="lint", command="eslint --ext .js --ext .vue src/", kind="lint")
CHILD = "src/Video"


def write(root, name, content):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


@pytest.fixture
def project(tmp_path):
    source, checkout = tmp_path / "source", tmp_path / "checkout"
    write(source, "package.json", '{"dependencies":{"vue":"^3.5.0"}}')
    write(source, ".gitmodules", '[submodule "video"]\n path = src/Video\n[submodule "portal"]\n path = src/Portal\n')
    write(source, "eslint.config.mjs", "import './build/eslint-plugins/env.js';\nexport default [];")
    write(source, "src/Video/x.vue", "<template><div/></template>")
    write(source, "src/Portal/y.vue", "<template><div/></template>")
    write(source, "src/Common/test file.js", "const x = 0")
    shutil.copytree(source, checkout)
    write(source, "build/eslint-plugins/env.js", "require('./shared.js')")
    write(source, "build/eslint-plugins/shared.js", "module.exports = {}")
    write(source, "build/.env", "secret")
    deps = source / "node_modules"
    write(deps, "@vue/compiler-sfc/package.json", '{"main":"index.js"}')
    write(deps, "@vue/compiler-sfc/index.js", """
exports.parse = text => ({descriptor:{}, errors:text.includes("BAD") ? [{message:"bad template"}] : []})
""")
    write(deps, "eslint/package.json", '{"version":"9.30.1"}')
    write(deps, "eslint/bin/eslint.js", """
const fs = require('fs'), path = require('path');
(async () => {
  await import(require('url').pathToFileURL(path.resolve('eslint.config.mjs')));
  if(path.basename(process.cwd()) !== 'source' && fs.existsSync('build/.env')) throw Error("copied unrelated files");
  const args = process.argv.slice(2);
  if(args.includes('--print-config')) return console.log('{}');
  if(!args.includes('json')) throw Error('use machine readable diagnostics');
  const files = args.slice(args.indexOf('--')+1);
  const rows = files.map(f => {
    const text = fs.readFileSync(f, 'utf8');
    const messages = text.includes('IGNORE') ? [{message:'File ignored because of a matching ignore pattern.'}] :
      text.includes('BAD') ? [{severity:2,ruleId:'demo',message:'bad marker',line:3,column:4}] : [];
    return {filePath:path.resolve(f),messages}
  });
  console.log(JSON.stringify(rows));
  if(rows.some(r => r.messages.some(m => m.severity === 2))) process.exitCode = 1;
})().catch(e => {console.error(e); process.exitCode=2})
""")
    knowledge = _knowledge(source).model_copy(update={
        "cartographyProfile": "micro_frontend", "verifyCommands": [LINT],
    })
    return knowledge, checkout, source


def check(project, changed, **kwargs):
    knowledge, checkout, source = project
    return platform_checks(knowledge, checkout, source, changed, checkout.parent / "logs", **kwargs)


def test_junction_failure_blocks_ticket_instead_of_aborting_batch(project, monkeypatch):
    from subprocess import CalledProcessError
    from types import SimpleNamespace

    from bugfix_platform.agents.analyst import attempt, verify

    def fail(*args):
        raise CalledProcessError(1, ["mklink", "/J"])

    monkeypatch.setattr(verify, "_make_link", fail)
    knowledge, checkout, source = project
    batch = SimpleNamespace(root=checkout, changes=lambda: {"file": (Path(CHILD), "x.vue")})
    runs = attempt._platform_checks(knowledge, batch, str(source), SimpleNamespace(patchSetId="test"))
    assert runs[0].result == "blocked"
    assert "mklink" in Path(runs[0].logRef).read_text(encoding="utf-8")


def test_submodules_share_compiler_and_one_scoped_lint(project):
    _, checkout, source = project
    runs = check(project, [(CHILD, "x.vue"), ("src/Portal", "y.vue")])
    assert [(r.coverage, r.result) for r in runs] == [("syntax", "passed"), ("lint", "passed")]
    assert "src/Video/x.vue" in runs[-1].command and "src/Portal/y.vue" in runs[-1].command
    assert not (checkout / "node_modules").exists()
    assert not (checkout / "build").exists()
    assert (source / "build/eslint-plugins/env.js").exists()


def test_broken_vue_is_failed_not_unavailable(project):
    write(project[1], "src/Video/x.vue", "<template>BAD</template>")
    runs = check(project, [(CHILD, "x.vue")])
    assert runs[0].result == "failed"


def test_submodule_cannot_use_unrelated_compiler(project):
    write(project[2], "src/Video/package.json", '{"dependencies":{"vue":"^2.6.0"}}')
    runs = check(project, [(CHILD, "x.vue")])
    assert runs[0].result == "blocked"
    assert not any(r.coverage == "lint" and r.result == "passed" for r in runs)


@pytest.mark.parametrize("profile", ["unknown", "device_web", "electron_node"])
def test_other_profiles_do_not_inherit(project, profile):
    project[0].cartographyProfile = profile
    assert check(project, [(CHILD, "x.vue")])[0].result == "blocked"


def test_probe_avoids_whole_tree_scan(project):
    command, = trial_run(project[2], [LINT], micro_frontend=True)
    assert command.trial == "passed" and "probe" in command.note


@pytest.mark.parametrize("text,expected", [("// IGNORE", "not_applicable"), ("// BAD", "failed"), ("// OK", "passed")])
def test_ignored_file_and_lint_errors(project, text, expected):
    write(project[1], "src/Common/test file.js", text)
    runs = check(project, [(".", "src/Common/test file.js")])
    assert runs[-1].coverage == "lint" and runs[-1].result == expected
    assert "src/Common/test file.js" in runs[-1].command
    if text == "// IGNORE":
        assert "ignored" in Path(runs[-1].logRef).read_text(encoding="utf8").lower()


def test_ignored_file_does_not_hide_real_problems(project):
    _, checkout, source = project
    write(source, "src/Common/other.js", "// OK")
    write(checkout, "src/Common/test file.js", "// IGNORE")
    write(checkout, "src/Common/other.js", "// BAD")
    runs = check(project, [(".", "src/Common/test file.js"), (".", "src/Common/other.js")])
    assert runs[-1].coverage == "lint" and runs[-1].result == "failed"


def test_before_is_ticket_snapshot(project):
    _, checkout, source = project
    base = checkout.parent / "frozen"
    shutil.copytree(checkout, base)
    write(source, "src/Common/test file.js", "// BAD")
    write(checkout, "src/Common/test file.js", "// BAD")
    runs = check(project, [(".", "src/Common/test file.js")], baseline=base)
    assert runs[-1].result == "failed"
    assert not (base / "build").exists()


def test_cannot_download_linter_from_repair_shell():
    assert not shell_command_allowed("cd app && npx eslint src/", phase="repair")[0]
    assert not shell_command_allowed("npm exec eslint", phase="analysis")[0]
    assert shell_command_allowed("node scripts/check.js", phase="repair")[0]


def test_review_must_quote_observed_defect_not_legacy_test_step():
    from bugfix_agent1.defect_batch.source_quality import build_source_document
    from bugfix_contracts.defect_batch import RawDefect
    from bugfix_contracts.repair import InputRevision
    from bugfix_platform.agents.analyst.attempt import _ticket_with_revision
    from bugfix_platform.agents.analyst.context import build_task_context
    from bugfix_platform.sdk.analyze import _build_prompt
    from bugfix_platform.sdk.fix import _ticket_goal, target_review_gap
    from tests.platform.test_analyze_prompt_upstream import _req, _ticket

    observed = "删除追加目标后地图仍然保留对应的监控点"
    historical = "勾选成功并将片段追加到轨迹当中"
    doc = build_source_document(RawDefect(
        defectId="D1", title="删除残留", description=f"实际结果：{observed}\n预期结果：{historical}",
    ))
    ticket = _ticket()
    ticket = ticket.model_copy(update={
        "sourceDocument": doc, "expected": historical, "observed": observed,
        "inputQuality": ticket.inputQuality.model_copy(update={"expectedOrigin": "explicit"}),
    })
    prompt = _build_prompt(_req(ticket=ticket))
    assert f"CURRENT ACCEPTANCE TARGET: {observed}" in prompt and historical in prompt
    assert build_task_context(ticket).currentTarget == observed
    inherited = InputRevision(revisionId="1", defectId="D1", expected=historical,
                              feedbackText="附加复现条件", source="feedback")
    updated = _ticket_with_revision(ticket, inherited)
    assert build_task_context(updated, revision=inherited).currentTarget == observed
    assert f"acceptance target: {observed}" in _ticket_goal(ticket)
    diff = "@@ -1 +1 @@\n+clearMarkers();"
    review = {"targetQuote": historical, "changedLine": "clearMarkers();"}
    assert target_review_gap(ticket, review, diff)
    assert not target_review_gap(ticket, dict(review, targetQuote=observed), diff)
    revised = _ticket_with_revision(ticket, InputRevision(
        revisionId="2", defectId="D1", expected="删除后清理独占点位",
    ))
    assert build_task_context(revised).currentTarget == "删除后清理独占点位"


def test_independent_child_package_has_own_checks(project):
    from bugfix_platform.agents.cartographer.verify import detect_verify_commands

    knowledge, checkout, source = project
    for root in (source, checkout):
        write(root, "src/Video/package.json", '{"scripts":{"typecheck":"tsc --noEmit"}}')
    commands = detect_verify_commands(source, [source], micro_frontend=True)
    assert [(cmd.repoPath, cmd.command) for cmd in commands if cmd.kind == "compile"] == [
        (CHILD, "npm run typecheck")
    ]


def test_preflight_in_checkout_does_not_leave_dependencies(project):
    from bugfix_platform.agents.analyst import verify

    knowledge, checkout, source = project
    checks = verify.preview_checks(knowledge, checkout, source, (Path("src/Video/x.vue"),),
                                   (Path("."), Path(CHILD)))
    assert checks[0]["probe"] == "passed"
    assert checks[0]["repoPath"] == "."
    assert not (checkout / "build").exists()
    assert not (checkout / "node_modules").exists()
    (source / "build/eslint-plugins/env.js").unlink()
    checks = verify.preview_checks(knowledge, checkout, source, (Path("src/Video/x.vue"),),
                                   (Path("."), Path(CHILD)))
    assert checks[0]["probe"] == "blocked"
    assert "env.js" in checks[0]["detail"]


def test_real_submodules_share_checks_but_commit_and_roll_back_by_git_owner(project, tmp_path):
    from bugfix_platform.agents.analyst.batch_worktree import BatchWorktree
    from bugfix_platform.agents.analyst.workspace import collect_patch, workspace_snapshot
    from tests.platform.test_batch_worktree import git, init_repo

    _, _, deps = project
    repo = tmp_path / "repo"
    init_repo(repo, "package.json", '{"name":"root","dependencies":{"vue":"3.5.0"}}')
    write(repo, ".gitignore", "build/\nnode_modules/\n")
    write(repo, "src/common.js", "const x = 1")
    shutil.copyfile(deps / "eslint.config.mjs", repo / "eslint.config.mjs")
    shutil.copytree(deps / "node_modules", repo / "node_modules")
    shutil.copytree(deps / "build/eslint-plugins", repo / "build/eslint-plugins")
    children = [CHILD, "src/Portal"]
    for child in children:
        remote = tmp_path / Path(child).name
        init_repo(remote, "x.vue", "<template><div/></template>")
        git(repo, "-c", "protocol.file.allow=always", "submodule", "add", str(remote), child)
    git(repo, "add", "--all")
    git(repo, "commit", "-m", "include children")
    knowledge = _knowledge(repo).model_copy(update={"cartographyProfile": "micro_frontend"})
    targets = [Path(child) / "x.vue" for child in children] + [Path("src/common.js")]
    batch = BatchWorktree.open(repo, tmp_path / "out", knowledge.repoRoots,
                               create=True, resume=False, targets=tuple(targets))
    bases = batch.heads()
    with workspace_snapshot(batch.root, freeze=True) as snapshot:
        baseline = Path(snapshot.freezeRoot)
        for target in targets[:2]:
            write(batch.root, target, "<template><span/></template>")
        write(batch.root, targets[2], "const x = 2")
        changed = [(owner.as_posix(), name) for owner, name in batch.changes().values()]
        assert set(changed) == {(CHILD, "x.vue"), ("src/Portal", "x.vue"), (".", "src/common.js")}
        patch = collect_patch(snapshot, batch.root, tmp_path / "patch", baseline=baseline, paths=set(batch.changes()))
        runs = platform_checks(knowledge, batch.root, repo, changed, tmp_path / "logs", baseline=baseline)
        assert [(r.coverage, r.result) for r in runs] == [("syntax", "passed"), ("lint", "passed")]
        assert all(t.as_posix() in runs[1].command for t in targets)
        commits = batch.commit(bases, patch, "repair both modules")
    for child in children:
        assert git(batch.root, "rev-parse", f"HEAD:{child}") == commits[child]
    write(batch.root, targets[0], "BAD")
    batch.reset(commits)
    assert batch.heads() == commits and batch.changes() == {}
    assert git(repo, "status", "--porcelain") == ""
    assert (repo / "build/eslint-plugins/env.js").is_file()


def test_simple_script_uses_project_eslint_without_skipping_lifecycle_hooks(project):
    from bugfix_platform.agents.cartographer.verify import detect_verify_commands
    _, _, source = project
    scripts = {"lint": "eslint src/"}
    write(source, "package.json", json.dumps({"scripts": scripts}))
    lint, = detect_verify_commands(source, [source], micro_frontend=True)
    assert lint.command == "eslint src/"
    scripts["prelint"] = "node check.js"
    write(source, "package.json", json.dumps({"scripts": scripts}))
    lint, = detect_verify_commands(source, [source], micro_frontend=True)
    assert lint.command == "npm run lint"


def test_module_without_confirmed_owner_is_not_silently_checked(project):
    (project[2] / ".gitmodules").unlink()
    with pytest.raises(ValueError, match="undetermined"):
        check(project, [(CHILD, "x.vue")])


def test_no_global_eslint_fallback_or_disappearing_coverage(project):
    knowledge, checkout, source = project
    (source / "node_modules/eslint/bin/eslint.js").unlink()
    runs = check(project, [(CHILD, "x.vue")])
    assert runs[-1].result == "blocked"
    assert "project-local" in Path(runs[-1].logRef).read_text(encoding="utf8")
    assert not (checkout / "build").exists()
    knowledge.verifyCommands = []
    runs = check(project, [(CHILD, "x.vue")])
    assert any(r.coverage == "lint" and r.result == "blocked" for r in runs)


def test_scoped_check_records_tool_origin_and_version(project):
    runs = check(project, [(CHILD, "x.vue")])
    detail = Path(runs[-1].logRef).read_text(encoding="utf8")
    assert "9.30.1" in detail and "node_modules" in detail


def test_checkout_probe_reuses_failure_until_environment_changes(project, monkeypatch):
    from bugfix_platform.agents.analyst import verify
    knowledge, checkout, source = project
    references = []
    real = verify.run_eslint

    def record(*args, **kwargs):
        references.append(args[0])
        return real(*args, **kwargs)

    monkeypatch.setattr(verify, "run_eslint", record)
    cache = {}
    args = (knowledge, checkout, source, (Path("src/Video/x.vue"),), (Path("."), Path(CHILD)))
    (source / "build/eslint-plugins/shared.js").unlink()
    for _ in range(2):
        assert verify.preview_checks(*args, cache=cache)[0]["probe"] == "blocked"
    assert len(references) == 1
    write(source, "build/eslint-plugins/shared.js", "module.exports = {};")
    assert verify.preview_checks(*args, cache=cache)[0]["probe"] == "passed"
    assert len(references) == 2


def test_syntax_error_survives_earlier_fixed_lint_diagnostics(project):
    _, checkout, source = project
    write(source, "src/Common/test file.js", "// BAD")
    write(checkout, "src/Common/test file.js", "// BAD moved")
    runs = check(project, [(".", "src/Common/test file.js")])
    assert runs[-1].result == "passed"
    write(checkout, "src/Common/test file.js", "const = ;")
    runs = check(project, [(".", "src/Common/test file.js")])
    assert runs[0].result == "failed"


def test_helper_cleanup_does_not_overwrite_tracked_files(project):
    _, checkout, _ = project
    write(checkout, "build/eslint-plugins/env.js", "throw Error('existing file');")
    runs = check(project, [(CHILD, "x.vue")])
    assert runs[-1].result == "blocked"
    assert "existing file" in (checkout / "build/eslint-plugins/env.js").read_text()
    assert not (checkout / "node_modules").exists()


def test_resume_rediscovers_checks_for_independent_child(project):
    from bugfix_platform.agents.analyst.verify import check_scope

    knowledge, checkout, source = project
    for root in (source, checkout):
        write(root, "src/Video/package.json", '{"scripts":{"typecheck":"tsc --noEmit","test:unit":"vitest run"}}')
    knowledge.verifyCommands = []
    _, selected = check_scope(knowledge, source, [(CHILD, "x.vue")])
    assert {(cmd.repoPath, cmd.kind) for cmd, _ in selected} == {(CHILD, "compile"), (CHILD, "test")}


def test_no_ambient_linter_for_script_with_unrecognized_options(project, monkeypatch):
    from bugfix_platform.agents.analyst import verify

    knowledge, checkout, source = project
    for root in (source, checkout):
        write(root, "package.json", '{"scripts":{"lint":"eslint --cache src"}}')
    (source / "node_modules/eslint/bin/eslint.js").unlink()
    knowledge.verifyCommands = [LINT.model_copy(update={"command": "npm run lint"})]
    monkeypatch.setattr(verify, "run_command", lambda *a, **kw: pytest.fail("ambient PATH lookup"))
    runs = check(project, [(CHILD, "x.vue")])
    assert runs[-1].result == "blocked" and runs[-1].coverage == "lint"


def test_candidate_cannot_request_additional_local_helpers(project):
    from bugfix_platform.agents.analyst.check_environment import eslint_helpers

    _, checkout, source = project
    write(source, "build/eslint-plugins/extra.js", "module.exports = {}")
    write(checkout, "eslint.config.mjs", "import './build/eslint-plugins/extra.js';")
    with eslint_helpers(source, checkout):
        assert not (checkout / "build/eslint-plugins/extra.js").exists()


def test_frozen_baseline_keeps_workspace_vue2_compiler(project):
    knowledge, checkout, source = project
    for root in (source, checkout):
        write(root, "package.json", '{"workspaces":["src/*"],"dependencies":{"vue":"3.5.0"}}')
        write(root, "src/Video/package.json", '{"dependencies":{"vue":"2.6.0"}}')
    base = checkout.parent / "frozen"
    shutil.copytree(checkout, base)
    write(source, "src/Video/node_modules/vue/package.json", '{"version":"2.6.0"}')
    write(source, "src/Video/node_modules/vue-template-compiler/package.json", '{"main":"index.js"}')
    write(source, "src/Video/node_modules/vue-template-compiler/index.js", """
exports.parseComponent = text => ({template:{content:text,start:0}});
exports.compile = text => ({errors:text.includes('Vue2Error') ? ['vue2 error'] : []});
""")
    write(checkout, "src/Video/x.vue", "<template>Vue2Error</template>")
    runs = check(project, [(CHILD, "x.vue")], baseline=base)
    assert runs[0].result == "failed"
    assert "vue2 error" in Path(runs[0].logRef).read_text(encoding="utf8")


def test_config_field_reference_is_staged(project):
    """``babelOptions.configFile`` 这类配置字段引用的本地文件也要补进 worktree。"""
    from bugfix_platform.agents.analyst.check_environment import eslint_helpers

    _, checkout, source = project
    write(source, "eslint.config.mjs",
          "export default {parserOptions:{babelOptions:{configFile:'./babel.config.js'}}};")
    write(source, "babel.config.js", "module.exports = {};")

    with eslint_helpers(source, checkout):
        assert (checkout / "babel.config.js").is_file()
    assert not (checkout / "babel.config.js").exists()


def test_untracked_config_itself_is_staged(project):
    """配置本身不在版本库里时，worktree 里连 ESLint 都起不来，必须连配置一起补。"""
    from bugfix_platform.agents.analyst.check_environment import eslint_helpers

    _, checkout, source = project
    (checkout / "eslint.config.mjs").unlink()

    with eslint_helpers(source, checkout):
        assert (checkout / "eslint.config.mjs").is_file()
        assert (checkout / "build/eslint-plugins/env.js").is_file()
    assert not (checkout / "eslint.config.mjs").exists()
    assert not (checkout / "build").exists()


def test_dependency_reference_is_never_staged(project):
    """依赖走目录联接；往联接里写等于改源仓，引用到 node_modules 一律不搬。"""
    from bugfix_platform.agents.analyst.check_environment import eslint_helpers

    _, checkout, source = project
    write(source, "eslint.config.mjs", "import './node_modules/evil.js';\nexport default [];")
    write(source, "node_modules/evil.js", "module.exports = {};")

    with eslint_helpers(source, checkout):
        assert not (checkout / "node_modules/evil.js").exists()


def test_command_whose_file_glob_misses_the_change_is_not_selected(project):
    """只对 .py 生效的编译命令不该被一次 .vue 改动选中（实测两侧都会 blocked）。"""
    from bugfix_platform.agents.analyst.verify import check_scope

    knowledge, _, source = project
    knowledge.verifyCommands = [VerifyCommand(
        id="compile", kind="compile", command="python -B -m compileall -q", files="**/*.py",
    )]

    _, selected = check_scope(knowledge, source, [(CHILD, "x.vue")])

    assert not any(command.kind == "compile" for command, _ in selected)


def test_python_compile_command_is_machine_independent(tmp_path):
    """命令会被持久化进 code-knowledge.json，不能写死某台机器的解释器路径。"""
    import sys

    from bugfix_platform.agents.cartographer.verify import _python_command

    command = _python_command(tmp_path, tmp_path, [tmp_path / "a.py"])

    assert command is not None
    assert sys.executable not in command.command
    assert command.command.startswith("python ")
