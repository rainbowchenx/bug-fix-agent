"""Public run inputs should not expose model switches or skip the pipeline."""

import json
import runpy
from pathlib import Path

import pytest
from pydantic import ValidationError

from bugfix_platform import cli
from bugfix_platform.agents.cartographer.handoff import create_cartography_runner, run_claude_cartography
from bugfix_platform.sdk.analyze import create_analyze_runner, run_claude_analyze


def test_sdk_is_fixed_even_with_old_environment_settings(monkeypatch):
    monkeypatch.setenv("BUGFIX_CARTOGRAPHY_MODE", "heuristic")
    monkeypatch.setenv("BUGFIX_ANALYZE_MODE", "heuristic")
    assert create_cartography_runner() is run_claude_cartography
    assert create_analyze_runner() is run_claude_analyze


def test_production_cli_has_no_debug_switches(monkeypatch, capsys):
    monkeypatch.setattr(cli, "load_env_file", lambda: None)
    with pytest.raises(SystemExit) as exc:
        cli.main(["run", "--help"])
    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    for flag in ("--cartography-mode", "--analyze-mode", "--skip-agent", "--open-mr",
                 "--product-line", "--posture"):
        assert flag not in help_text
    assert "--apply-fix" in help_text and "--repair-skill" in help_text
    with pytest.raises(SystemExit) as invalid:
        cli.main(["run", "--work-dir", ".", "--defect-batch", "batch.json", "--analyze-mode", "heuristic"])
    assert invalid.value.code == 2


def test_http_options_do_not_publish_modes_or_silently_ignore_old_offline_requests():
    pytest.importorskip("fastapi")
    from bugfix_platform.http.models import CreateRunOptions

    keys = CreateRunOptions.model_json_schema()["properties"]
    assert not {"analyzeMode", "cartographyMode", "skipAgent2", "skipAgent3", "openMr"} & keys.keys()
    assert CreateRunOptions.model_validate({"analyzeMode": "sdk", "cartographyMode": "sdk"}) == CreateRunOptions()
    for options in ({"analyzeMode": "heuristic"}, {"cartographyMode": "heuristic"},
                    {"skipAgent2": True}, {"skipAgent3": True}, {"openMr": True}):
        with pytest.raises(ValidationError):
            CreateRunOptions.model_validate(options)


def test_nexas_examples_and_legacy_inputs(tmp_path, monkeypatch):
    from bugfix_contracts import env

    monkeypatch.setattr(env, "load_env_file", lambda: None)
    root = Path(__file__).resolve().parents[2] / "packaging/platform"
    validate = runpy.run_path(str(root / "graph.py"))["_validate"]
    example = json.loads((root / "params.example.json").read_text(encoding="utf-8"))
    assert set(example) == {"defect_batch", "work_dir", "cartography_profile", "apply_fix"}
    assert json.loads((root / "resume.example.json").read_text(encoding="utf-8")) == {
        "action": "resume", "apply_fix": True,
    }
    batch = tmp_path / "batch.json"
    batch.write_text("{}", encoding="utf-8")
    params = {"defect_batch": str(batch)}
    validate(params)
    validate({"action": "resume"})
    validate({**params, "cartography_mode": "sdk", "analyze_mode": "sdk"})
    for key in ("cartography_mode", "analyze_mode"):
        with pytest.raises(ValueError, match=key):
            validate({**params, key: "heuristic"})
    with pytest.raises(ValueError, match="analyze_mode"):
        validate({"action": "resume", "analyze_mode": "heuristic"})
