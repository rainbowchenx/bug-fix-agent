"""Nexas 入口识别批量反馈表，并按工作目录定位原批次。"""

from __future__ import annotations

import json
import runpy
from pathlib import Path

import pytest
from openpyxl import load_workbook

from tests.platform.test_workbook_resume import _fill, _place_run

GRAPH = Path(__file__).resolve().parents[2] / "packaging" / "platform" / "graph.py"


@pytest.fixture(scope="module")
def nx():
    return runpy.run_path(str(GRAPH))


def test_workbook_feedback_does_not_require_defect_id(nx, tmp_path):
    work = tmp_path / "repo"
    root = _place_run(work, "run", ["D1"], "batch-1")
    source = tmp_path / "user.xlsx"
    source.write_bytes((root / "defect-feedback.xlsx").read_bytes())
    nx["_validate"]({
        "action": "resume",
        "work_dir": str(work),
        "feedback_file": str(source),
    })


def test_workbook_cannot_mix_with_ticket_selection(nx, tmp_path):
    work = tmp_path / "repo"
    root = _place_run(work, "run", ["D1"], "batch-1")
    source = tmp_path / "user.xlsx"
    source.write_bytes((root / "defect-feedback.xlsx").read_bytes())
    with pytest.raises(ValueError, match="不能与"):
        nx["_validate"]({
            "action": "resume",
            "work_dir": str(work),
            "feedback_file": str(source),
            "defect_id": "D1",
        })


def test_workbook_resume_locates_original_batch_not_latest(nx, tmp_path, monkeypatch):
    from bugfix_contracts import env
    from tests.platform.test_resume_batch import _report, _ticket

    monkeypatch.setattr(env, "load_env_file", lambda: None)
    work = tmp_path / "repo"
    older = _place_run(work, "older", ["D1", "D2"], "batch-old")
    newer = _place_run(work, "newer", ["D1"], "batch-new")
    nx["_write_latest_pointer"](work, newer)
    source = tmp_path / "user.xlsx"
    source.write_bytes((older / "defect-feedback.xlsx").read_bytes())
    _fill(source, {"D2": "补充页面路径"})
    seen = []

    def fake_analyst(**kwargs):
        seen.append(kwargs["ticket_ids"])
        return _report([_ticket("D2")], work)

    monkeypatch.setattr("bugfix_platform.agents.analyst.run.run_analyst", fake_analyst)
    result = nx["run_workflow"]({"input": json.dumps({
        "action": "resume",
        "work_dir": str(work),
        "feedback_file": str(source),
    })})
    assert result["ok"], result["result"]
    assert seen == [["D2"]]
    assert "本轮处理 1 票" in result["result"]
    assert (older / "analysis-report.json").is_file()


def test_empty_workbook_reports_no_new_feedback(nx, tmp_path, monkeypatch):
    from bugfix_contracts import env

    monkeypatch.setattr(env, "load_env_file", lambda: None)
    work = tmp_path / "repo"
    root = _place_run(work, "run", ["D1", "D2"], "batch-1")
    source = tmp_path / "user.xlsx"
    source.write_bytes((root / "defect-feedback.xlsx").read_bytes())
    monkeypatch.setattr(
        "bugfix_platform.agents.analyst.run.run_analyst",
        lambda **k: pytest.fail("must not run"),
    )
    result = nx["run_workflow"]({"input": json.dumps({
        "action": "resume",
        "work_dir": str(work),
        "feedback_file": str(source),
    })})
    assert result["ok"], result["result"]
    assert "没有新增有效反馈" in result["result"]
    assert "未调用模型" in result["result"]


def test_row_errors_are_listed_and_other_tickets_continue(nx, tmp_path, monkeypatch):
    from bugfix_contracts import env
    from tests.platform.test_resume_batch import _report, _ticket

    monkeypatch.setattr(env, "load_env_file", lambda: None)
    work = tmp_path / "repo"
    root = _place_run(work, "run", ["D1", "D2"], "batch-1")
    source = tmp_path / "user.xlsx"
    source.write_bytes((root / "defect-feedback.xlsx").read_bytes())
    _fill(source, {"D1": "补充页面", "D2": "过期反馈"})
    book = load_workbook(source)
    sheet = book["反馈"]
    headers = [cell.value for cell in sheet[1]]
    hidden = headers.index("defectId") + 1
    row = next(r for r in range(2, sheet.max_row + 1) if sheet.cell(r, hidden).value == "D2")
    sheet.cell(row, headers.index("digest") + 1).value = "f" * 64
    sheet.cell(row, headers.index("attemptId") + 1).value = "old-attempt"
    book.save(source)
    seen = []

    def fake_analyst(**kwargs):
        seen.append(kwargs["ticket_ids"])
        return _report([_ticket("D1")], work)

    monkeypatch.setattr("bugfix_platform.agents.analyst.run.run_analyst", fake_analyst)
    result = nx["run_workflow"]({"input": json.dumps({
        "action": "resume",
        "work_dir": str(work),
        "feedback_file": str(source),
    })})
    assert result["ok"], result["result"]
    assert seen == [["D1"]]
    assert "D2" in result["result"] and "最新" in result["result"]


def test_dsl_inputs_and_end_nodes():
    import yaml

    path = next((GRAPH.parents[2] / "dsl").glob("*.yml"))
    nodes = {n["id"]: n["data"] for n in yaml.safe_load(path.read_text(encoding="utf-8"))["workflow"]["graph"]["nodes"]}
    fields = {v["variable"]: v for v in nodes["1001"]["variables"]}
    assert fields["supplement_before_analysis"]["type"] == "checkbox"
    assert not fields["supplement_before_analysis"]["default"]
    assert fields["project_integrations"]["type"] == "checkbox"
    assert fields["project_integrations"]["default"] is True
    binding = next(v for v in nodes["1002"]["variables"] if v["variable"] == "project_integrations")
    assert binding["value_selector"] == ["1001", "project_integrations"]
    assert binding["value_type"] == "boolean"
    for end, agent in [("1014", "1012"), ("1015", "1013")]:
        assert {v["variable"]: v["value_selector"] for v in nodes[end]["outputs"]} == {
            key: [agent, key] for key in ("summary", "output_files")
        }
    env = {}
    exec(nodes["1020"]["code"], env)
    with pytest.raises(ValueError, match="项目编号"):
        env["main"](userId="tester")
    exec(nodes["1002"]["code"], env)
    for profile in ("device_web", "micro_frontend", "electron_node"):
        work = "D:/app/web;D:/app/ui" if profile == "electron_node" else "D:/app"
        first = json.loads(env["main"](work_dir=work, cartography_profile=profile)["result"])
        assert first["apply_fix"] is False
        assert first["project_integrations"] is True
        assert not first.get("supplement_before_analysis")
        assert first["cartography_profile"] == profile
        resume = env["main"](mode="resume", work_dir=work, feedback_file="D:/反馈.xlsx")
        assert json.loads(resume["result"]) == {
            "action": "resume", "work_dir": first["work_dir"], "feedback_file": "D:/反馈.xlsx", "apply_fix": False,
            "project_integrations": True,
        }
    initial = env["main"](work_dir="D:/app", supplement_before_analysis=True)["result"]
    assert json.loads(initial)["supplement_before_analysis"] is True
    retry = env["main"](mode="continue", work_dir="D:/app", feedback_file="a" * 32)
    assert json.loads(retry["result"]) == {**json.loads(initial), "supplement_id": "a" * 32}
    assert nodes["1031"]["type"] == "human-input"
    assert nodes["1031"]["user_actions"][0]["title"] == "继续"
    exec(nodes["1032"]["code"], env)
    result = env["main"](initial, "待补充批次 " + "a" * 32 + "\n本地路径")
    assert json.loads(result["result"]) == {**json.loads(initial), "supplement_id": "a" * 32}
    edges = yaml.safe_load(path.read_text(encoding="utf-8"))["workflow"]["graph"]["edges"]
    routes = {(e["source"], e["sourceHandle"]): e["target"] for e in edges}
    assert routes["1012", "source"] == "1030"
    assert routes["1030", "false"] == "1014"
    assert routes["1030", "true"] == "1031"
    assert routes["1031", nodes["1031"]["user_actions"][0]["id"]] == "1032"
    assert routes["1032", "source"] == "1033"
    assert routes["1033", "source"] == "1034"


@pytest.mark.parametrize("value,expected", [(True, True), (False, False), ("false", False)])
def test_dsl_project_integrations_independent_of_apply_fix(value, expected):
    import yaml

    path = next((GRAPH.parents[2] / "dsl").glob("*.yml"))
    nodes = {n["id"]: n["data"] for n in yaml.safe_load(path.read_text(encoding="utf-8"))["workflow"]["graph"]["nodes"]}
    env = {}
    exec(nodes["1002"]["code"], env)
    build = env["main"]
    args = dict(work_dir="D:/app", apply_fix=True, project_integrations=value)
    first = build(**args, supplement_before_analysis=True)["result"]
    resume = build(**args, mode="resume", feedback_file="D:/反馈.xlsx")["result"]
    retry = build(**args, mode="continue", feedback_file="a" * 32)["result"]
    exec(nodes["1032"]["code"], env)
    continued = env["main"](first, "待补充批次 " + "a" * 32)["result"]
    for raw in (first, resume, retry, continued):
        params = json.loads(raw)
        assert params["project_integrations"] is expected
        assert params["apply_fix"] is True
