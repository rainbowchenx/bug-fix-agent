"""批量续跑：只重算填了反馈的票，其余票沿用上一轮结果。

第一轮产出的 ``defects/<票号>/feedback-form.md`` 是「当前这一轮待填」的表单。
用户填几张，``resume`` 就重算几张；没填的票不能用空 revision 白跑一遍。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bugfix_contracts.analysis_report import (
    AnalysisReport, AnalysisSnapshot, Localization, ProposedFix, RootCause, TicketReport, TicketSlice,
)
from bugfix_contracts.code_knowledge import CodeKnowledge
from bugfix_platform.workflow import resume as resume_mod
from bugfix_platform.workflow.resume import ResumeRequestError, filled_ticket_ids, resume_defects


def _ticket(defect_id: str, *, outcome: str = "plan_only", allowed: bool = False) -> TicketReport:
    return TicketReport.model_validate({
        "defectId": defect_id,
        "ticket": TicketSlice.model_validate({"observed": "o", "expected": "e", "steps": "s"}),
        "outcome": outcome,
        "localization": Localization(candidates=[]),
        "rootCause": RootCause(summary=f"{defect_id} summary", claims=[]),
        "proposedFix": ProposedFix(summary="fix"),
        "analysisStatus": "completed",
        "actionability": {"allowed": allowed, "reason": "" if allowed else "n/a"},
    })


def _report(tickets: list[TicketReport], work: Path) -> AnalysisReport:
    return AnalysisReport.model_validate({
        "schemaVersion": "0.4.0",
        "productLine": "hc",
        "workDir": str(work),
        "generatedAt": "2026-01-01T00:00:00Z",
        "summary": {"total": len(tickets), "byOutcome": {}},
        "tickets": [t.model_dump() for t in tickets],
    })


def _knowledge(work: Path, ids: list[str]) -> CodeKnowledge:
    return CodeKnowledge.model_validate({
        "schemaVersion": "0.4.0", "productLine": "hc", "workDir": str(work),
        "partial": False, "generatedAt": "2026-01-01T00:00:00Z",
        "repoRoots": [{"path": "."}], "cartographyProfile": "electron_node",
        "secondaryHints": [], "techStack": {"languages": ["ts"], "frameworks": []},
        "architecture": {"summary": "mini", "entryPoints": [], "modules": []},
        "conventions": {"fromClaudeMd": [], "fromRules": []},
        "boundSkills": [], "specAtlas": {"frameworkId": "unknown", "entries": []},
        "capabilities": {"codeGraph": False, "runtimeVerify": False},
        "defectCodeMatches": [
            {"defectId": did, "candidates": [], "confidence": "low", "gap": "no_path_token_overlap"}
            for did in ids
        ],
    })


def _batch(work: Path, ids: list[str]):
    from bugfix_contracts.defect_batch import DefectBatch
    return DefectBatch.model_validate({
        "schemaVersion": "0.4.0", "productLine": "hc", "posture": "alpha",
        "generatedAt": "2026-01-01T00:00:00Z",
        "funnel": {"total": len(ids), "strict": len(ids)},
        "clusters": [],
        "tickets": [
            {"defectId": did, "title": f"t {did}", "pool": "strict",
             "expectQuality": "explicit", "testModule": "m", "titleTag": "g",
             "intent": "ui_layout", "observed": "o", "expected": "e", "steps": "s",
             "intentRationale": "r"}
            for did in ids
        ],
    })


def _form(defect_id: str, attempt_id: str, *, filled: bool) -> str:
    body = "用户补充说明\n" if filled else "\n"
    return (
        "<!-- BUGFIX_FEEDBACK_FORM -->\n"
        f"formId: {attempt_id}\n"
        f"defectId: {defect_id}\n"
        f"attemptId: {attempt_id}\n"
        "digest: " + "0" * 64 + "\n"
        "baseRevisionId: \n"
        "\n"
        "### observed（可选）\n"
        f"<!-- ANSWER:observed -->{body}<!-- /ANSWER:observed -->\n"
    )


def _seed(
    root: Path, work: Path, ids: list[str], *, filled: set[str],
    allowed: set[str] | None = None,
) -> dict[str, str]:
    """造首轮产物：每票一个 attempt（含 analysis 快照）、一张票级表单、一份汇总报告。"""
    allowed = allowed or set()
    root.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    (root / "defect-batch.json").write_text(_batch(work, ids).model_dump_json(), encoding="utf-8")
    (root / "code-knowledge.json").write_text(_knowledge(work, ids).model_dump_json(), encoding="utf-8")
    attempts: dict[str, str] = {}
    for index, defect_id in enumerate(ids):
        attempt_id = f"{defect_id.lower().replace('-', '')}att{index}"
        attempts[defect_id] = attempt_id
        adir = root / "defects" / defect_id / "attempts" / attempt_id
        adir.mkdir(parents=True, exist_ok=True)
        (adir / "attempt.json").write_text(
            json.dumps({"schemaVersion": "0.4.0", "attemptId": attempt_id, "defectId": defect_id,
                        "revisionId": f"{defect_id}:v0", "execution": "completed",
                        "resolution": "analysis_only"}, ensure_ascii=False),
            encoding="utf-8",
        )
        snapshot = AnalysisSnapshot.model_validate({
            "digest": "0" * 64,
            "ticketReport": _ticket(defect_id, allowed=defect_id in allowed).model_dump(),
            "effectiveRevision": {"revisionId": f"{defect_id}:v0", "defectId": defect_id,
                                  "observed": "o", "expected": "e", "steps": "s"},
            "baseRevisionId": f"{defect_id}:v0",
        })
        (adir / "analysis.json").write_text(snapshot.model_dump_json(), encoding="utf-8")
        (root / "defects" / defect_id / "latest.json").write_text(
            json.dumps({"attemptId": attempt_id, "path": str(adir / "attempt.json")}),
            encoding="utf-8",
        )
        (root / "defects" / defect_id / "feedback-form.md").write_text(
            _form(defect_id, attempt_id, filled=defect_id in filled), encoding="utf-8",
        )
    report = _report([_ticket(d, allowed=d in allowed) for d in ids], work)
    (root / "analysis-report.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
    return attempts


def test_scan_returns_only_filled_forms(tmp_path):
    root = tmp_path / "run"
    _seed(root, tmp_path / "repo", ["D1", "D2", "D3"], filled={"D1", "D3"})
    assert filled_ticket_ids(root) == ["D1", "D3"]


def test_scan_skips_form_bound_to_older_attempt(tmp_path):
    """已消费的表单绑定上一轮，不能再被扫成待续跑。"""
    root = tmp_path / "run"
    attempts = _seed(root, tmp_path / "repo", ["D1"], filled={"D1"})
    newer = root / "defects" / "D1" / "attempts" / "newer"
    newer.mkdir(parents=True)
    (root / "defects" / "D1" / "latest.json").write_text(
        json.dumps({"attemptId": "newer", "path": str(newer / "attempt.json")}), encoding="utf-8",
    )
    assert filled_ticket_ids(root) == []
    assert attempts["D1"] != "newer"


def test_resume_only_reruns_filled_tickets(tmp_path, monkeypatch):
    root = tmp_path / "run"
    attempts = _seed(root, tmp_path / "repo", ["D1", "D2", "D3"], filled={"D2"})
    seen: dict[str, object] = {}
    def fake_analyst(**kwargs):
        seen.update(kwargs)
        return _report([_ticket("D2", allowed=True)], tmp_path / "repo")

    monkeypatch.setattr("bugfix_platform.agents.analyst.run.run_analyst", fake_analyst)
    report = resume_defects(root, execute=True)

    assert seen["ticket_ids"] == ["D2"]
    assert seen["parent_attempt_ids"] == {"D2": attempts["D2"]}
    assert report is not None
    by_id = {t.defectId: t for t in report.tickets}
    assert set(by_id) == {"D1", "D2", "D3"}
    assert by_id["D2"].actionability["allowed"] is True
    assert by_id["D1"].actionability["allowed"] is False
    assert by_id["D3"].actionability["allowed"] is False


def test_resume_requires_some_filled_form(tmp_path, monkeypatch):
    root = tmp_path / "run"
    _seed(root, tmp_path / "repo", ["D1"], filled=set())
    monkeypatch.setattr("bugfix_platform.agents.analyst.run.run_analyst", lambda **k: pytest.fail("must not run"))
    with pytest.raises(ResumeRequestError, match="没有可续跑的票"):
        resume_defects(root, execute=True)


def test_resume_rolls_back_regressed_ticket(tmp_path, monkeypatch):
    """重跑变差时保留上一轮结论，避免续跑把可用结果改坏。"""
    root = tmp_path / "run"
    _seed(root, tmp_path / "repo", ["D1", "D2"], filled={"D1"}, allowed={"D1"})
    good = _ticket("D1", outcome="plan_only", allowed=True)
    previous = _report([good, _ticket("D2")], tmp_path / "repo")
    (root / "analysis-report.json").write_text(previous.model_dump_json(indent=2), encoding="utf-8")
    blocked = TicketReport.model_validate({
        **_ticket("D1").model_dump(),
        "outcome": "other_blocked",
        "blockers": {"kind": "other_blocked", "detail": "sdk analysis unusable"},
    })

    monkeypatch.setattr(
        "bugfix_platform.agents.analyst.run.run_analyst",
        lambda **k: _report([blocked], tmp_path / "repo"),
    )
    report = resume_defects(root, execute=True)

    assert report is not None
    by_id = {t.defectId: t for t in report.tickets}
    assert by_id["D1"].outcome == "plan_only"
    assert by_id["D1"].actionability["allowed"] is True
    failures = list((root / "rounds").glob("resume-failures-*.json"))
    assert failures and "D1" in failures[0].read_text(encoding="utf-8")


def test_explicit_defect_ids_still_supported(tmp_path, monkeypatch):
    root = tmp_path / "run"
    _seed(root, tmp_path / "repo", ["D1", "D2"], filled=set())
    seen: dict[str, object] = {}

    def fake_analyst(**kwargs):
        seen.update(kwargs)
        return _report([_ticket("D1")], tmp_path / "repo")

    monkeypatch.setattr("bugfix_platform.agents.analyst.run.run_analyst", fake_analyst)
    resume_defects(root, ["D1"], execute=True)
    assert seen["ticket_ids"] == ["D1"]


def test_unknown_defect_rejected(tmp_path, monkeypatch):
    root = tmp_path / "run"
    _seed(root, tmp_path / "repo", ["D1"], filled=set())
    monkeypatch.setattr("bugfix_platform.agents.analyst.run.run_analyst", lambda **k: pytest.fail("must not run"))
    with pytest.raises(ResumeRequestError, match="unknown defect"):
        resume_defects(root, ["NOPE"], execute=True)


def test_dry_run_previews_without_spending(tmp_path, monkeypatch):
    root = tmp_path / "run"
    _seed(root, tmp_path / "repo", ["D1", "D2"], filled={"D1", "D2"})
    decisions: list[str] = []
    monkeypatch.setattr("bugfix_platform.agents.analyst.run.run_analyst", lambda **k: pytest.fail("must not run"))
    result = resume_defects(root, execute=False, on_decision=lambda d: decisions.append(d.action))
    assert result is None
    assert len(decisions) == 2


def test_gbk_form_is_readable(tmp_path):
    """中文 Windows 记事本默认存 GBK；读不了就等于用户填了白填。"""
    root = tmp_path / "run"
    _seed(root, tmp_path / "repo", ["D1"], filled=set())
    form = root / "defects" / "D1" / "feedback-form.md"
    form.write_bytes(_form("D1", _attempt_id(root, "D1"), filled=True).encode("gb18030"))
    assert filled_ticket_ids(root) == ["D1"]


def _attempt_id(root: Path, defect_id: str) -> str:
    return json.loads((root / "defects" / defect_id / "latest.json").read_text(encoding="utf-8"))["attemptId"]


def test_filled_form_is_imported_into_the_round(tmp_path, monkeypatch):
    """填了表却只重跑不导入，等于用户白填 —— 答案必须进 revisions。"""
    root = tmp_path / "run"
    _seed(root, tmp_path / "repo", ["D1", "D2"], filled={"D1"})
    seen: dict[str, object] = {}

    def fake_analyst(**kwargs):
        seen.update(kwargs)
        return _report([_ticket("D1")], tmp_path / "repo")

    monkeypatch.setattr("bugfix_platform.agents.analyst.run.run_analyst", fake_analyst)
    resume_defects(root, execute=True)

    revision = seen["revisions"]["D1"]
    assert revision is not None
    assert revision.observed == "用户补充说明"
    # 导入结果落盘，后续轮次可以继续引用
    assert (root / "defects" / "D1" / "feedback-latest.json").is_file()


def test_expired_form_falls_back_to_previous_revision(tmp_path, monkeypatch):
    """显式点名时表单过期只打警告，不能把整批续跑卡死。"""
    root = tmp_path / "run"
    _seed(root, tmp_path / "repo", ["D1"], filled={"D1"})
    form = root / "defects" / "D1" / "feedback-form.md"
    form.write_text(
        form.read_text(encoding="utf-8").replace("attemptId: ", "attemptId: dead", 1),
        encoding="utf-8",
    )
    seen: dict[str, object] = {}

    def fake_analyst(**kwargs):
        seen.update(kwargs)
        return _report([_ticket("D1")], tmp_path / "repo")

    monkeypatch.setattr("bugfix_platform.agents.analyst.run.run_analyst", fake_analyst)
    resume_defects(root, ["D1"], execute=True)
    assert "D1" not in (seen["revisions"] or {})


def test_form_round_trip_does_not_double_carriage_returns(tmp_path):
    """原样读回再写回时不能再转一次换行，否则 \\r\\n 会变成 \\r\\r\\n。"""
    from bugfix_platform.agents.analyst.analysis_store import read_form_text, write_form_text

    form = tmp_path / "feedback-form.md"
    form.write_bytes(b"line1\r\nline2\r\n")
    write_form_text(form, read_form_text(form))
    assert form.read_bytes() == b"line1\r\nline2\r\n"


def test_form_is_replaced_once_attempt_advances(tmp_path):
    """决策 1A：票级表单代表当前轮，attempt 前进后旧表让位并归档。"""
    from bugfix_platform.agents.analyst.analysis_store import _archive_consumed_form, _should_reset_form

    form = tmp_path / "feedback-form.md"
    form.write_text(_form("D1", "old", filled=True), encoding="utf-8")
    assert _should_reset_form(form, "new") is True
    assert _should_reset_form(form, "old") is False
    _archive_consumed_form(tmp_path, "D1", form)
    archived = list((tmp_path / "defects" / "D1" / "feedback" / "forms-archive").glob("consumed-*.md"))
    assert len(archived) == 1
    assert "用户补充说明" in archived[0].read_text(encoding="utf-8")
