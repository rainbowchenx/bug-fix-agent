"""G2 可达性诊断 R1/R2：候选质量与共享语义（先写失败样例）。

见 docs/superpowers/execution/2026-12-09-adaptive-repair-l1-l3-reachability.md。
"""

from __future__ import annotations

from pathlib import Path

from bugfix_contracts.code_knowledge import Architecture, ArchModule, DefectCodeMatch, MatchCandidate, RepoRoot
from bugfix_contracts.defect_batch import BatchTicket
from bugfix_platform.agents.analyst.adaptive_route import (
    _scope_from_architecture,
    decide_route,
    route_from_knowledge,
    RouteInput,
)
from bugfix_platform.agents.cartographer import localize as localize_mod
from bugfix_platform.agents.cartographer.localize import LocalizeBudget, localize_ticket


def _ticket(**overrides) -> BatchTicket:
    payload = {
        "defectId": "D1", "title": "[回放] 缩略图不显示", "pool": "strict",
        "expectQuality": "explicit", "testModule": "回放", "titleTag": "回放",
        "observed": "缩略图空白", "expected": "应显示缩略图", "steps": "打开回放页",
    }
    payload.update(overrides)
    return BatchTicket.model_validate(payload)


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    from tests.helpers import ensure_git_repo

    root = ensure_git_repo(tmp_path / "repo")
    for rel, body in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return root


def _table(root: Path) -> dict[str, list[str]]:
    skip = {".git", "node_modules", "dist", "build", "out"}
    return {".": [
        p.relative_to(root).as_posix() for p in sorted(root.rglob("*"))
        if p.is_file() and not skip & set(p.relative_to(root).parts)
    ]}


def test_module_consumer_is_not_shared_scope():
    """R2：consumer 是归属/路由，不得塞进 shared_consumers。"""
    arch = Architecture(
        summary="t",
        modules=[
            ArchModule(
                id="hcb-video", path="src/HCBVideo", role="micro_app",
                consumer="hct:shell", shared=False, boundary="nested-app",
            ),
        ],
    )
    shared, cross, protocol = _scope_from_architecture(arch, ("src/HCBVideo/TimelineHeader.vue",))
    assert shared == ()
    assert "hct:shell" not in shared
    assert protocol is False
    assert cross == ()


def test_real_shared_kernel_still_counts():
    """R2：真正的 shared / shared_kernel / boundary=shared 仍要抬升影响范围。"""
    arch = Architecture(
        summary="t",
        modules=[
            ArchModule(id="kit", path="src/shared", role="shared_kernel", shared=True, boundary="shared"),
        ],
    )
    shared, _, _ = _scope_from_architecture(arch, ("src/shared/api.ts",))
    assert "kit" in shared


def test_consumer_only_module_can_still_be_L1():
    """R2：仅有 consumer 的子应用局部票，在其余条件满足时应能进 L1。"""
    arch = Architecture(
        summary="t",
        modules=[
            ArchModule(
                id="hcb-video", path="src/HCBVideo", role="micro_app",
                consumer="hct:shell",
            ),
        ],
    )
    knowledge = type("K", (), {
        "defectCodeMatches": (),
        "architecture": arch,
        "investigationProgress": {},
    })()
    localization = type("L", (), {
        "located": True,
        "stop_reason": "found",
        "candidates": [type("C", (), {"rel": "src/HCBVideo/TimelineHeader.vue"})()],
        "scopes": (),
        "reads": 0,
    })()
    route = route_from_knowledge(ticket=_ticket(), knowledge=knowledge, localization=localization)
    assert route.level == "L1", route.decision.reasonCodes
    assert "shared_consumers_unknown_scope" not in route.decision.reasonCodes
    assert route.needs_agent2 is False


def test_entry_points_do_not_crowd_out_business_candidates(tmp_path, monkeypatch):
    """R1：有业务正文命中时，entryPoints 不得占满 max_candidates。"""
    monkeypatch.setattr(localize_mod, "has_codegraph_index", lambda *_a, **_k: False)
    root = _repo(tmp_path, {
        "electron/preload/index.ts": "export const previewUrl = 'entry'\n",
        "electron/main/index.ts": "export const previewUrl = 'entry'\n",
        "web/src/main.ts": "export const previewUrl = 'entry'\n",
        "web/src/views/Preview.vue": "export const previewUrl = 'business'\n",
    })
    arch = Architecture(
        summary="t",
        entryPoints=[
            "electron/preload/index.ts",
            "electron/main/index.ts",
            "web/src/main.ts",
        ],
    )
    result = localize_ticket(
        _ticket(title="[预览] previewUrl 为空", module="预览"),
        work_dir=root, repo_roots=[RepoRoot(path=".")], files_by_root=_table(root),
        architecture=arch, budget=LocalizeBudget(max_candidates=3, max_reads=40),
    )
    paths = {hit.path for hit in result.candidates}
    assert "web/src/views/Preview.vue" in paths, paths
    assert result.located is True
    # 入口可留在 alternatives，但不得把业务落点挤掉。
    assert not paths <= set(arch.entryPoints)


def test_shared_candidate_signature_demotes_located_for_routing():
    """R1：≥3 张票完全相同的候选集，在路由侧降为未定位，不能当唯一落点。"""
    shared_cands = [
        MatchCandidate(path="src/controllers/boxManage/featureLearn.ts", repoPath=".", source="localize"),
        MatchCandidate(path="src/views/config/CameraAdjust.vue", repoPath=".", source="localize"),
    ]
    matches = [
        DefectCodeMatch(defectId=f"D{i}", confidence="medium", candidates=list(shared_cands))
        for i in range(1, 4)
    ]
    knowledge = type("K", (), {
        "defectCodeMatches": matches,
        "architecture": Architecture(summary="t"),
        "investigationProgress": {},
    })()
    route = route_from_knowledge(ticket=_ticket(defectId="D1"), knowledge=knowledge)
    assert route.level == "L2", route.decision.reasonCodes
    assert "shared_candidate_signature" in route.decision.reasonCodes
    assert route.needs_agent2 is True
