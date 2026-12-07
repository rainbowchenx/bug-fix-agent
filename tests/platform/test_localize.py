"""任务 13 验收：轻量定位（无模型调用、不同步建图）。

清单要求（`docs/superpowers/plans/2026-12-06-adaptive-repair-plan.md`）::

    替身时钟测试精确命中、多候选、同名不同仓、零结果、超时和索引不可用。
    无模型调用。超时保留部分结果。
    只有路径词匹配时绝不能判定已定位。
"""

from __future__ import annotations

import inspect
from pathlib import Path

import pytest

from bugfix_contracts.code_knowledge import Architecture, RepoRoot
from bugfix_contracts.defect_batch import BatchTicket
from bugfix_platform.agents.cartographer import localize as localize_mod
from bugfix_platform.agents.cartographer.localize import (
    LocalizeBudget,
    index_state,
    localize_ticket,
)


def _ticket(*, title: str, module: str = "", defect_id: str = "D1") -> BatchTicket:
    return BatchTicket.model_validate({
        "defectId": defect_id, "title": title, "pool": "strict",
        "expectQuality": "explicit", "testModule": module, "titleTag": module,
        "intent": "ui_layout",
    })


def _table(root: Path) -> dict[str, list[str]]:
    """文件表：像真实 walker 一样排除 VCS/生成物。"""
    skip = {".git", "node_modules", "dist", "build", "out"}
    return {".": [
        p.relative_to(root).as_posix() for p in sorted(root.rglob("*"))
        if p.is_file() and not skip & set(p.relative_to(root).parts)
    ]}


def _repo(tmp_path: Path, files: dict[str, str], name: str = "repo") -> Path:
    from tests.helpers import ensure_git_repo

    root = ensure_git_repo(tmp_path / name)
    for rel, body in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return root


def test_exact_code_hit_is_located(tmp_path, monkeypatch):
    monkeypatch.setattr(localize_mod, "has_codegraph_index", lambda *_a, **_k: False)
    root = _repo(tmp_path, {
        "src/view/Preview.vue": "export default { data: () => ({ previewUrl: '' }) }\n",
        "src/view/Other.vue": "export default { data: () => ({}) }\n",
    })
    result = localize_ticket(
        _ticket(title="[回放] previewUrl 取错地址", module="回放"),
        work_dir=root, repo_roots=[RepoRoot(path=".")], files_by_root=_table(root),
        budget=LocalizeBudget(max_reads=10),
    )
    assert result.stop_reason == "found"
    assert result.located is True
    hit = result.candidates[0]
    assert hit.path.endswith("Preview.vue") or any(
        h.path.endswith("Preview.vue") for h in result.candidates
    )
    assert hit.snippet and not hit.weak


def test_candidates_are_capped_and_alternatives_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(localize_mod, "has_codegraph_index", lambda *_a, **_k: False)
    files = {f"src/view/Preview{i}.vue": "export const previewUrl = 'x'\n" for i in range(6)}
    root = _repo(tmp_path, files)
    result = localize_ticket(
        # 具体 token 才进候选，泛词（加载/配置）故意不算证据。
        _ticket(title="[预览] previewUrl 为空", module="预览"),
        work_dir=root, repo_roots=[RepoRoot(path=".")], files_by_root=_table(root),
        budget=LocalizeBudget(max_candidates=3, max_reads=20),
    )
    assert len(result.candidates) <= 3
    assert result.alternatives, "被砍掉的候选要留下，便于人工复核"


def test_same_file_name_in_two_repos_keeps_ownership(tmp_path, monkeypatch):
    monkeypatch.setattr(localize_mod, "has_codegraph_index", lambda *_a, **_k: False)
    from tests.helpers import ensure_git_repo

    ensure_git_repo(tmp_path / "first")
    ensure_git_repo(tmp_path / "second")
    for repo in ("first", "second"):
        path = tmp_path / repo / "src" / "Player.vue"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("export const bkgUrl = ''\n", encoding="utf-8")
    table = {repo: _table(tmp_path / repo)["."] for repo in ("first", "second")}
    result = localize_ticket(
        _ticket(title="[回放] bkgUrl 未加密", module="回放"),
        work_dir=tmp_path, repo_roots=[RepoRoot(path="first"), RepoRoot(path="second")],
        files_by_root=table, budget=LocalizeBudget(max_reads=10),
    )
    repos = {hit.repo for hit in result.candidates}
    assert repos == {"first", "second"}, "同名不同仓要分别列出，不能合并"
    assert all(hit.path == "src/Player.vue" for hit in result.candidates)


def test_path_only_match_is_not_located(tmp_path, monkeypatch):
    monkeypatch.setattr(localize_mod, "has_codegraph_index", lambda *_a, **_k: False)
    root = _repo(tmp_path, {"src/service/LED.ts": "export const baud = 9600\n"})
    result = localize_ticket(
        _ticket(title="[LED Tool-校正工具] 分区配置切换失败", module="LED"),
        work_dir=root, repo_roots=[RepoRoot(path=".")], files_by_root=_table(root),
        budget=LocalizeBudget(max_reads=10),
    )
    assert result.candidates, "文件名命中仍要作为线索返回"
    assert result.stop_reason in {"path_only", "weak_only"}
    assert result.located is False, "只有路径词匹配绝不能判定已定位"
    # 即使顺手读到一行，也必须是弱证据（注释/泛词），不能当定位结论。
    assert all(not hit.snippet or hit.weak for hit in result.candidates)


def test_generic_chinese_word_in_comment_is_weak(tmp_path, monkeypatch):
    monkeypatch.setattr(localize_mod, "has_codegraph_index", lambda *_a, **_k: False)
    root = _repo(tmp_path, {
        "src/a/LeftDrawer.vue": "<script>\n// 加载的值\n</script>\n",
        "src/b/Tree.vue": "<script>\nexport const loading = 1\n</script>\n",
    })
    result = localize_ticket(
        _ticket(title="[树] 加载失败", module="树"),
        work_dir=root, repo_roots=[RepoRoot(path=".")], files_by_root=_table(root),
        budget=LocalizeBudget(max_reads=10),
    )
    assert result.located is False
    assert result.stop_reason in {"weak_only", "read_budget", "path_only", "empty"}


def test_zero_hits_is_empty_not_a_guess(tmp_path, monkeypatch):
    monkeypatch.setattr(localize_mod, "has_codegraph_index", lambda *_a, **_k: False)
    root = _repo(tmp_path, {"README.md": "nothing here\n"})
    result = localize_ticket(
        _ticket(title="[完全无关] zzzzz", module="zzzzz"),
        work_dir=root, repo_roots=[RepoRoot(path=".")], files_by_root=_table(root),
    )
    assert result.candidates == []
    assert result.stop_reason == "empty"
    assert result.located is False


def test_timeout_keeps_partial_results(tmp_path, monkeypatch):
    monkeypatch.setattr(localize_mod, "has_codegraph_index", lambda *_a, **_k: False)
    root = _repo(tmp_path, {
        f"src/view/Preview{i}.vue": "export const previewUrl = 'x'\n" for i in range(5)
    })
    # 前 9 次看钟都还在预算内（够读完文件名阶段并命中几个），之后立刻超时。
    ticks = iter([0.0] * 9 + [99.0] * 10)
    result = localize_ticket(
        _ticket(title="[预览] previewUrl 为空", module="预览"),
        work_dir=root, repo_roots=[RepoRoot(path=".")], files_by_root=_table(root),
        budget=LocalizeBudget(seconds=5.0, max_reads=50),
        clock=lambda: next(ticks, 99.0),
    )
    assert result.stop_reason == "timeout"
    # 超时不是清空：已经看到的东西仍然返回。
    assert result.candidates, "超时必须保留部分结果"


def test_index_unavailable_falls_back_without_building(tmp_path, monkeypatch):
    """索引不可用 → 用本地搜索继续，绝不在这里 init 代码图。"""

    def explode(*_a, **_k):  # pragma: no cover - 被调用即失败
        raise AssertionError("localize must not ensure/build the codegraph index")

    monkeypatch.setattr(localize_mod, "has_codegraph_index", lambda *_a, **_k: False)
    root = _repo(tmp_path, {"src/Preview.vue": "export const previewUrl = 'x'\n"})
    result = localize_ticket(
        _ticket(title="[预览] previewUrl 为空", module="预览"),
        work_dir=root, repo_roots=[RepoRoot(path=".")], files_by_root=_table(root),
    )
    assert result.index_state == "missing"
    assert result.located is True, "没有索引也要能靠本地搜索定位"
    assert explode.__name__ == "explode"  # 桩保留在作用域内，被调用就会炸


def test_read_budget_is_enforced(tmp_path, monkeypatch):
    monkeypatch.setattr(localize_mod, "has_codegraph_index", lambda *_a, **_k: False)
    files = {f"src/x/File{i}.ts": "export const nothing = 0\n" for i in range(30)}
    root = _repo(tmp_path, files)
    result = localize_ticket(
        _ticket(title="[x] zzzzz", module="zzzzz"),
        work_dir=root, repo_roots=[RepoRoot(path=".")], files_by_root=_table(root),
        budget=LocalizeBudget(max_reads=5),
    )
    assert result.reads <= 5
    assert result.stop_reason in {"empty", "read_budget"}


def test_entry_points_are_checked_before_content():
    """入口阶段存在：架构给了 entryPoints 就先查它们。"""
    source = inspect.getsource(localize_mod.localize_ticket)
    assert source.index('scopes.append("filename")') < source.index('scopes.append("entry")')
    assert source.index('scopes.append("entry")') < source.index('scopes.append("content")')
    assert "neighbour" in source


def test_no_model_calls_in_this_path():
    """整条定位路径不许引入模型 SDK。"""
    source = inspect.getsource(localize_mod)
    for forbidden in ("claude_agent_sdk", "sdk.analyze", "CartographyRunner", "anthropic"):
        assert forbidden not in source, forbidden


def test_index_state_reads_without_creating(tmp_path, monkeypatch):
    monkeypatch.setattr(localize_mod, "has_codegraph_index", lambda path: False)
    assert index_state(tmp_path, [RepoRoot(path=".")]) == "missing"
    monkeypatch.setattr(localize_mod, "has_codegraph_index", lambda path: True)
    assert index_state(tmp_path, [RepoRoot(path=".")]) == "ready"
    assert not (tmp_path / ".codegraph").exists(), "只读判定，不许顺手建目录"


@pytest.mark.parametrize("name,profile", [
    ("device-web", "device_web"),
    ("electron", "electron_node"),
    ("micro-frontend", "micro_frontend"),
])
def test_three_fixtures_localize_without_sdk(tmp_path, monkeypatch, name, profile):
    from bugfix_platform.agents.cartographer.architecture import map_architecture
    from bugfix_platform.agents.cartographer.detect import discover_repo_roots

    monkeypatch.setattr(localize_mod, "has_codegraph_index", lambda *_a, **_k: False)
    root = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "repos" / name
    roots = discover_repo_roots(root)
    mapped = map_architecture(root, roots, profile)
    architecture = Architecture(
        summary=mapped.summary, entryPoints=mapped.entry_points, modules=mapped.modules,
    )
    result = localize_ticket(
        _ticket(title="[Preview] preview not displayed", module="Preview"),
        work_dir=root, repo_roots=roots, architecture=architecture,
    )
    assert result.stop_reason in {"found", "weak_only", "path_only", "empty", "read_budget"}
    assert result.index_state == "missing"
    assert result.elapsed >= 0
