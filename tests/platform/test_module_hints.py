import json
import subprocess
from pathlib import Path

import pytest

from bugfix_platform.agents.cartographer.run import run_cartographer
from bugfix_platform.module_hints import load_module_bindings, module_hints
from bugfix_platform.sdk import analyze, cartography
from bugfix_platform.sdk.skill_inject import load_repair_skill
from tests.platform.test_cartography_sdk import _batch

EXAMPLES = Path(__file__).resolve().parents[2] / "packaging/platform/examples"


def configure(root, data):
    config = root / ".bugfix/modules.json"
    config.parent.mkdir(exist_ok=True)
    config.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


@pytest.mark.parametrize("profile", ["device_web", "micro_frontend", "electron_node"])
def test_examples_reach_both_stages_as_hints_only(tmp_path, profile):
    data = json.loads((EXAMPLES / f"{profile}.json").read_text(encoding="utf-8"))
    item = data["modules"][0]
    for value in item["paths"]:
        path = tmp_path / value
        if value.endswith("/"):
            path.mkdir(parents=True, exist_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("export default {}", encoding="utf-8")
    roots = [tmp_path / "desktop_main", tmp_path / "desktop_web"] if profile == "electron_node" else [tmp_path]
    for root in roots:
        subprocess.run(["git", "init", "-q", str(root)], check=True)
    batch = _batch()
    ticket = batch.tickets[0]
    ticket.testModule = item["aliases"][0]
    ticket.title = "页面点击无响应"
    configure(tmp_path, data)
    knowledge = run_cartographer(work_dir=tmp_path, defect_batch=batch, cartography_mode="heuristic",
                                 cartography_profile=profile, artifact_dir=tmp_path / "out")
    match = knowledge.defectCodeMatches[0]
    before = match.model_dump()
    request = cartography.CartographyRequest(str(tmp_path), batch, knowledge)
    p2 = cartography._build_prompt(request, prompt_pairs=[(ticket, match)])
    p3 = analyze._build_prompt(analyze.AnalyzeRequest(
        str(tmp_path), ticket, {}, spec_atlas=knowledge.specAtlas.model_dump(),
        architecture=knowledge.architecture.model_dump(),
    ))
    for prompt in (p2, p3):
        assert "moduleHints" in prompt and item["routes"][0] in prompt
        assert item["paths"][0].rstrip("/") in prompt
        if profile == "electron_node":
            assert item["ipc"][0] in prompt
    assert before == match.model_dump()
    assert load_module_bindings(tmp_path, "unknown") == []


def test_optional_config_fails_open_and_filters_unsafe_or_stale_paths(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    assert not load_module_bindings(root, "device_web")
    configure(root, {})
    (root / ".bugfix/modules.json").write_text("{")
    assert not load_module_bindings(root, "device_web")
    (tmp_path / "outside").touch()
    (root / "src").mkdir()
    configure(root, {"modules": [None, {"testModule": "unused", "paths": ["missing"]},
                                  {"testModule": "回放", "paths": ["../outside", "C:/temp", "missing", "src/"]}]})
    binding, = load_module_bindings(root, "device_web")
    assert binding["paths"] == ["src"]


def test_matching_keeps_conflicts_and_uses_architecture_without_configuration():
    ticket = _batch().tickets[0]
    modules = [{"id": "回放", "path": "src/player"}]
    auto, = module_hints(ticket, [], modules)
    assert auto["source"] == "architecture"
    bindings = [{"kind": "test_module", "testModule": name, "paths": [name]}
                for name in ("preview", "回放", "unused")]
    assert [x["source"] for x in module_hints(ticket, bindings, modules)] == ["project", "architecture", "project"]
    assert not module_hints(ticket, bindings[-1:], [])


def test_business_skill_loads_as_existing_repair_skill():
    skill = load_repair_skill(EXAMPLES / "business-repair")
    assert skill.skill_md == EXAMPLES / "business-repair/SKILL.md"
