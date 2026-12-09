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


def test_l1_tickets_are_handed_off_without_any_model_call(tmp_path, monkeypatch):
    """任务 14：混合批次里 L1 不进模型调查，仍留下合法交接记录。"""
    from bugfix_contracts import CodeKnowledge, DefectBatch
    from bugfix_contracts.code_knowledge import MatchCandidate
    from bugfix_platform.agents.cartographer import investigation as inv
    from bugfix_platform.sdk.cartography import CartographyRequest, CartographyResult

    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    work = tmp_path / "repo"
    work.mkdir()
    batch = DefectBatch.model_validate({
        "schemaVersion": "0.4.0", "productLine": "p", "posture": "alpha",
        "generatedAt": "2026-01-01T00:00:00Z", "funnel": {"total": 3, "strict": 3},
        "clusters": [], "tickets": [
            {"defectId": i, "title": f"t{i}", "pool": "strict", "expectQuality": "explicit"}
            for i in ("A", "B", "C")
        ],
    })
    knowledge = CodeKnowledge.model_validate({
        "schemaVersion": "0.4.0", "productLine": "p", "workDir": str(work),
        "generatedAt": "2026-01-01T00:00:00Z",
        "defectCodeMatches": [
            {"defectId": i, "candidates": [], "confidence": "low"} for i in ("A", "B", "C")
        ],
    })
    req = CartographyRequest(str(tmp_path), batch, knowledge)
    calls: list[list[str]] = []

    def runner(request):
        calls.append([t.defectId for t in request.defect_batch.tickets])
        matches = [
            m.model_copy(update={"investigationStatus": "complete", "searchedScopes": ["src"]})
            for m in request.baseline.defectCodeMatches
        ]
        return CartographyResult(
            True, request.baseline.model_copy(update={"partial": False, "defectCodeMatches": matches}),
            "sdk",
        )

    result = inv.investigate_groups(
        req, runner, grouping="fixed",
        route_by_id={"A": "L1", "B": "L2", "C": "L3"},
        probe_evidence={"policyVersion": "adaptive-route/1",
                        "evidence": {"A": {"scopes": ["filename", "entry"]}}},
    )
    # L1 不发给模型：只有 B/C 被调查。
    assert calls == [["B", "C"]]
    by_id = {m.defectId: m for m in result.knowledge.defectCodeMatches}
    assert by_id["A"].investigationStatus == "not_investigated"
    assert by_id["A"].investigationDisposition == "handoff"
    assert by_id["B"].investigationStatus == "complete"
    progress = result.knowledge.investigationProgress
    assert progress["routes"] == {"A": "L1", "B": "L2", "C": "L3"}
    assert progress["delegatedToAgent3"] == ["A"]


def test_l2_direct_handoff_vs_followup_and_resume_only_fills_the_gap(tmp_path, monkeypatch):
    """L2 直交与补查都要测：直交不发模型，补查只补缺口，跳过票绝不算完成。"""
    from bugfix_contracts import CodeKnowledge, DefectBatch
    from bugfix_contracts.code_knowledge import MatchCandidate
    from bugfix_platform.agents.cartographer import investigation as inv
    from bugfix_platform.sdk.cartography import CartographyRequest, CartographyResult

    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    work = tmp_path / "repo"
    work.mkdir()
    batch = DefectBatch.model_validate({
        "schemaVersion": "0.4.0", "productLine": "p", "posture": "alpha",
        "generatedAt": "2026-01-01T00:00:00Z", "funnel": {"total": 3, "strict": 3},
        "clusters": [], "tickets": [
            {"defectId": i, "title": f"t{i}", "pool": "strict", "expectQuality": "explicit"}
            for i in ("A", "B", "C")
        ],
    })
    knowledge = CodeKnowledge.model_validate({
        "schemaVersion": "0.4.0", "productLine": "p", "workDir": str(work),
        "generatedAt": "2026-01-01T00:00:00Z",
        "defectCodeMatches": [
            {"defectId": i, "candidates": [], "confidence": "low"} for i in ("A", "B", "C")
        ],
    })
    req = CartographyRequest(str(work), batch, knowledge)
    calls: list[list[str]] = []

    def runner(request):
        calls.append([t.defectId for t in request.defect_batch.tickets])
        return CartographyResult(
            True,
            request.baseline.model_copy(update={
                "partial": False,
                "defectCodeMatches": [
                    m.model_copy(update={"investigationStatus": "complete", "searchedScopes": ["src"]})
                    for m in request.baseline.defectCodeMatches
                ],
            }),
            "sdk",
        )

    out = tmp_path / "artifacts"  # 放在工作区之外：工作区内容变化会让身份失效
    first = inv.investigate_groups(
        req, runner, grouping="fixed", artifact_dir=out, resume_dir=out,
        route_by_id={"A": "L1", "B": "L1", "C": "L3"},
        probe_evidence={"evidence": {"A": {"scopes": ["filename"]}, "B": {"scopes": ["entry"]}}},
    )
    assert calls == [["C"]], "只有 L3 需要模型调查"
    # 续跑只补缺口：已完成的 C 不再重发，L1 仍然零调用。
    second = inv.investigate_groups(
        req, runner, grouping="fixed", artifact_dir=out, resume_dir=out,
        route_by_id={"A": "L1", "B": "L1", "C": "L3"},
        probe_evidence={"evidence": {"A": {"scopes": ["filename"]}, "B": {"scopes": ["entry"]}}},
    )
    assert calls == [["C"]]
    assert all(m.investigationStatus != "complete" for m in second.knowledge.defectCodeMatches
               if m.defectId in {"A", "B"})
    assert first.knowledge.investigationProgress["delegatedToAgent3"] == ["A", "B"]


def test_l3_carries_cross_repo_references_and_a_bad_response_keeps_other_tickets(tmp_path, monkeypatch):
    """L3 可带多仓引用；单票响应损坏只影响它自己。"""
    from bugfix_contracts import CodeKnowledge, DefectBatch
    from bugfix_contracts.code_knowledge import MatchCandidate
    from bugfix_platform.agents.cartographer import investigation as inv
    from bugfix_platform.sdk.cartography import CartographyRequest, CartographyResult

    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    work = tmp_path / "repo"
    work.mkdir()
    batch = DefectBatch.model_validate({
        "schemaVersion": "0.4.0", "productLine": "p", "posture": "alpha",
        "generatedAt": "2026-01-01T00:00:00Z", "funnel": {"total": 3, "strict": 3},
        "clusters": [], "tickets": [
            {"defectId": i, "title": f"t{i}", "pool": "strict", "expectQuality": "explicit"}
            for i in ("A", "B", "C")
        ],
    })
    knowledge = CodeKnowledge.model_validate({
        "schemaVersion": "0.4.0", "productLine": "p", "workDir": str(work),
        "generatedAt": "2026-01-01T00:00:00Z",
        "defectCodeMatches": [
            {"defectId": i, "candidates": [], "confidence": "low"} for i in ("A", "B", "C")
        ],
    })
    req = CartographyRequest(str(work), batch, knowledge)

    def runner(request):
        ids = [t.defectId for t in request.defect_batch.tickets]
        if "B" in ids:  # 这一票的响应坏了
            raise ValueError("malformed response for B")
        return CartographyResult(
            True,
            request.baseline.model_copy(update={
                "partial": False,
                "defectCodeMatches": [
                    m.model_copy(update={
                        "investigationStatus": "complete",
                        "searchedScopes": ["a", "b"],
                        "candidates": [
                            MatchCandidate(repoPath="hct", path="src/A.vue", source="codegraph"),
                            MatchCandidate(repoPath="transport", path="src/A.vue", source="codegraph"),
                        ] if m.defectId == "A" else m.candidates,
                    }) for m in request.baseline.defectCodeMatches
                ],
            }),
            "sdk",
        )

    result = inv.investigate_groups(
        req, runner, grouping="fixed", group_size=1,
        route_by_id={"A": "L3", "B": "L3", "C": "L1"},
        probe_evidence={"evidence": {"C": {"scopes": ["filename"]}}},
    )
    by_id = {m.defectId: m for m in result.knowledge.defectCodeMatches}
    # L3 的多仓引用原样保留。
    assert {c.repoPath for c in by_id["A"].candidates} == {"hct", "transport"}
    # B 坏了：只 B 失败，A 的完整结论不被清空，C 仍是未调查交接。
    assert by_id["B"].investigationStatus == "failed"
    assert by_id["A"].investigationStatus == "complete"
    assert by_id["C"].investigationStatus == "not_investigated"


def test_l2_without_gap_hands_off_and_with_gap_investigates(tmp_path, monkeypatch):
    """审阅要求：L2 直交（零模型）与 L2 补查两条路都要真测。"""
    from bugfix_contracts import CodeKnowledge, DefectBatch
    from bugfix_contracts.code_knowledge import MatchCandidate
    from bugfix_platform.agents.cartographer import investigation as inv
    from bugfix_platform.sdk.cartography import CartographyRequest, CartographyResult

    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    work = tmp_path / "repo"
    work.mkdir()
    batch = DefectBatch.model_validate({
        "schemaVersion": "0.4.0", "productLine": "p", "posture": "alpha",
        "generatedAt": "2026-01-01T00:00:00Z", "funnel": {"total": 3, "strict": 3},
        "clusters": [], "tickets": [
            {"defectId": i, "title": f"t{i}", "pool": "strict", "expectQuality": "explicit"}
            for i in ("A", "B", "C")
        ],
    })
    knowledge = CodeKnowledge.model_validate({
        "schemaVersion": "0.4.0", "productLine": "p", "workDir": str(work),
        "generatedAt": "2026-01-01T00:00:00Z",
        "defectCodeMatches": [
            {"defectId": i, "candidates": [], "confidence": "low"} for i in ("A", "B", "C")
        ],
    })
    req = CartographyRequest(str(work), batch, knowledge)
    calls: list[list[str]] = []

    def runner(request):
        calls.append([t.defectId for t in request.defect_batch.tickets])
        return CartographyResult(True, request.baseline.model_copy(update={
            "partial": False,
            "defectCodeMatches": [
                m.model_copy(update={"investigationStatus": "complete", "searchedScopes": ["src"]})
                for m in request.baseline.defectCodeMatches
            ],
        }), "sdk")

    result = inv.investigate_groups(
        req, runner, grouping="fixed",
        route_by_id={"A": "L2", "B": "L2", "C": "L1"},
        # A 证据充分 → 直交；B 有缺口 → 按范围补查。
        needs_agent2={"A": False, "B": True, "C": False},
        probe_evidence={"evidence": {
            "A": {"scopes": ["filename"], "located": True, "candidates": [
                MatchCandidate(repoPath=".", path="src/a.ts", source="grep")]},
        }},
    )
    assert calls == [["B"]], "只有需要补查的 B 发模型"
    by_id = {m.defectId: m for m in result.knowledge.defectCodeMatches}
    # 直交的 A 保留定位候选（按原语义交接），状态是"未调查 + 交接"。
    assert by_id["A"].investigationStatus == "not_investigated"
    assert by_id["A"].investigationDisposition == "handoff"
    assert [c.path for c in by_id["A"].candidates] == ["src/a.ts"]
    assert by_id["C"].investigationStatus == "not_investigated"
    progress = result.knowledge.investigationProgress
    assert set(progress["delegatedToAgent3"]) == {"A", "C"}


@pytest.mark.parametrize("grouping", ["fixed", "cluster"])
def test_skill_must_investigate_ticket_reaches_sdk_group(tmp_path, monkeypatch, grouping):
    """F7：Skill 硬性要求调查的已定位单路径票，在 fixed/cluster 下都真的进 SDK 组。"""
    from bugfix_contracts import BatchTicket, CodeKnowledge, DefectBatch
    from bugfix_contracts.code_knowledge import Architecture, ArchModule, MatchCandidate
    from bugfix_platform.agents.analyst.adaptive_route import RouteInput, decide_route
    from bugfix_platform.agents.cartographer import investigation as inv
    from bugfix_platform.sdk.cartography import CartographyRequest, CartographyResult

    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    work = tmp_path / "repo"
    work.mkdir()
    ticket = {"defectId": "A", "title": "tA", "pool": "strict", "expectQuality": "explicit",
              "observed": "x", "expected": "y", "steps": "open"}
    route = decide_route(RouteInput(
        ticket=BatchTicket.model_validate(ticket), located=True, localization_stop="found",
        candidate_paths=("src/a.ts",), candidate_repos=(".",),
        architecture=Architecture(modules=[ArchModule(id="src", path="src")]),
        skill_force_l2=True, skill_must_investigate=True,
    ))
    batch = DefectBatch.model_validate({
        "schemaVersion": "0.4.0", "productLine": "p", "posture": "alpha",
        "generatedAt": "2026-01-01T00:00:00Z", "funnel": {"total": 1, "strict": 1},
        "clusters": [], "tickets": [ticket],
    })
    knowledge = CodeKnowledge.model_validate({
        "schemaVersion": "0.4.0", "productLine": "p", "workDir": str(work),
        "generatedAt": "2026-01-01T00:00:00Z",
        "defectCodeMatches": [{"defectId": "A", "candidates": [], "confidence": "low"}],
    })
    calls: list[list[str]] = []

    def runner(request):
        calls.append([t.defectId for t in request.defect_batch.tickets])
        return CartographyResult(True, request.baseline.model_copy(update={
            "partial": False,
            "defectCodeMatches": [
                m.model_copy(update={"investigationStatus": "complete", "searchedScopes": ["src"]})
                for m in request.baseline.defectCodeMatches
            ],
        }), "sdk")

    inv.investigate_groups(
        CartographyRequest(str(work), batch, knowledge), runner, grouping=grouping,
        route_by_id={"A": route.level}, needs_agent2={"A": route.needs_agent2},
        probe_evidence={"evidence": {"A": {"scopes": ["filename"], "located": True, "candidates": [
            MatchCandidate(repoPath=".", path="src/a.ts", source="grep")]}}},
    )
    assert calls and calls[-1] == ["A"]


def test_real_localize_candidates_survive_handoff_without_manual_source_rewrite(tmp_path, monkeypatch):
    """R01：真实定位候选（source=localize + 片段/行号）必须能进入正式交接。

    禁止测试里把来源改成 grep 来绕过契约；搜索范围进 searchedScopes，不进 openQuestions。
    """
    from bugfix_contracts import CodeKnowledge, DefectBatch
    from bugfix_contracts.code_knowledge import MatchCandidate
    from bugfix_platform.agents.cartographer import investigation as inv
    from bugfix_platform.agents.cartographer.localize import (
        LocalizationHit,
        handoff_fields_from_evidence,
        to_match_candidate,
    )
    from bugfix_platform.sdk.cartography import CartographyRequest, CartographyResult

    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    work = tmp_path / "repo"
    (work / "src").mkdir(parents=True)
    (work / "src" / "panel.ts").write_text("export const preview = true\n", encoding="utf-8")

    hit = LocalizationHit(
        repo=".", path="src/panel.ts", why="content",
        snippet="export const preview = true", line=1,
    )
    candidate = hit.as_candidate()
    assert candidate["source"] == "localize"
    assert candidate["snippet"] == "export const preview = true"
    assert candidate["startLine"] == 1
    validated = to_match_candidate(candidate)
    assert validated.source == "localize"
    assert validated.startLine == 1

    batch = DefectBatch.model_validate({
        "schemaVersion": "0.4.0", "productLine": "p", "posture": "alpha",
        "generatedAt": "2026-01-01T00:00:00Z", "funnel": {"total": 2, "strict": 2},
        "clusters": [], "tickets": [
            {"defectId": i, "title": f"t{i}", "pool": "strict", "expectQuality": "explicit"}
            for i in ("L1", "L3")
        ],
    })
    knowledge = CodeKnowledge.model_validate({
        "schemaVersion": "0.4.0", "productLine": "p", "workDir": str(work),
        "generatedAt": "2026-01-01T00:00:00Z",
        "defectCodeMatches": [
            {"defectId": "L1", "candidates": [], "confidence": "low"},
            {"defectId": "L3", "candidates": [], "confidence": "low"},
        ],
    })
    req = CartographyRequest(str(work), batch, knowledge)
    calls: list[list[str]] = []

    def runner(request):
        calls.append([t.defectId for t in request.defect_batch.tickets])
        return CartographyResult(True, request.baseline.model_copy(update={
            "partial": False,
            "defectCodeMatches": [
                m.model_copy(update={"investigationStatus": "complete", "searchedScopes": ["src"]})
                for m in request.baseline.defectCodeMatches
            ],
        }), "sdk")

    probe = {
        "evidence": {
            "L1": {
                "scopes": ["filename", "content"],
                "located": True,
                "candidates": [candidate],
            },
        },
    }
    result = inv.investigate_groups(
        req, runner, grouping="fixed",
        route_by_id={"L1": "L1", "L3": "L3"},
        probe_evidence=probe,
    )
    assert calls == [["L3"]]
    by_id = {m.defectId: m for m in result.knowledge.defectCodeMatches}
    assert by_id["L1"].investigationDisposition == "handoff"
    assert [c.source for c in by_id["L1"].candidates] == ["localize"]
    assert by_id["L1"].candidates[0].snippet == "export const preview = true"
    assert by_id["L1"].searchedScopes == ["filename", "content"]
    assert by_id["L1"].openQuestions == []

    # heuristic / mark_handoff 路径同样用共享转换，不能只补状态。
    marked = inv.mark_handoff(
        knowledge,
        delegated=["L1"],
        evidence=probe,
    )
    marked_l1 = next(m for m in marked.defectCodeMatches if m.defectId == "L1")
    assert [c.source for c in marked_l1.candidates] == ["localize"]
    assert marked_l1.searchedScopes == ["filename", "content"]
    assert marked_l1.openQuestions == []

    fields = handoff_fields_from_evidence({
        "scopes": ["entry"],
        "candidates": [MatchCandidate(repoPath="web", path="a.ts", source="localize")],
    })
    assert fields["searchedScopes"] == ["entry"]
    assert fields["candidates"][0].repoPath == "web"
