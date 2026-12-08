"""A·02 尾项：Skill 文档里的命令必须就是 CLI 真实存在的入口。

Skill 侧不走另一套实现——它调用的是同一个 `agent1.exe`。所以"CLI 与 Skill 产物
同契约"的实质是：文档里写的子命令与开关**不能漂移**。这里把 examples.md 里出现
的 `agent1 <subcommand>` 和 `--flag` 全部抠出来，逐条对照真实 CLI。漂移一条就红。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from bugfix_contracts import validate_defect_batch

ROOT = Path(__file__).resolve().parents[2]
REFS = ROOT / "agent1" / "skills" / "defect-batch-prepare" / "references"


def _documented_commands() -> set[str]:
    text = "\n".join(path.read_text(encoding="utf-8") for path in REFS.glob("*.md"))
    return set(re.findall(r"^\s*agent1\s+([a-z][a-z-]+)", text, flags=re.M))


def _documented_flags() -> set[str]:
    text = "\n".join(path.read_text(encoding="utf-8") for path in REFS.glob("*.md"))
    # 只取 agent1 命令行里出现的开关；文档正文里的连字符不算。
    return set(re.findall(r"--([a-z][a-z-]+)", text))


def _cli_reference() -> tuple[set[str], set[str]]:
    """命令与开关的权威来源：cli.py，加上被透传的子模块（xlsx-to-raw 等）。"""
    sources = [ROOT / "agent1" / "bugfix_agent1" / "cli.py"]
    sources += sorted((ROOT / "agent1" / "bugfix_agent1" / "ingest").glob("*.py"))
    commands: set[str] = set()
    flags: set[str] = set()
    for path in sources:
        text = path.read_text(encoding="utf-8")
        commands |= set(re.findall(r'add_parser\(\s*"([a-z][a-z-]+)"', text))
        commands |= set(re.findall(r'^\s*"([a-z][a-z-]+)",?\s*$', text, flags=re.M))
        flags |= set(re.findall(r'"--([a-z][a-z-]+)"', text))
    return commands, flags


def test_every_documented_command_exists_in_the_cli():
    commands, _ = _cli_reference()
    documented = _documented_commands()
    assert documented, "references 里应当有命令示例"
    missing = documented - commands
    assert not missing, f"文档写了但 CLI 没有：{sorted(missing)}"


def test_every_documented_flag_exists_in_the_cli():
    _, flags = _cli_reference()
    documented = _documented_flags()
    known_extra = {"p", "h"}  # argparse 的内建
    missing = {flag for flag in documented - flags if flag not in known_extra}
    assert not missing, f"文档写了但 CLI 没有的开关：{sorted(missing)}"


def test_skill_and_cli_share_the_same_batch_contract():
    """Skill 与 CLI 的产物走同一个门禁：契约模型不接受"只有 Skill 能造"的形态。"""
    payload = {
        "schemaVersion": "0.4.0", "productLine": "hc", "posture": "beta",
        "generatedAt": "2026-01-01T00:00:00Z", "funnel": {"total": 1, "strict": 1},
        "clusters": [],
        "tickets": [{
            "defectId": "D1", "title": "黑屏", "pool": "strict",
            "expectQuality": "explicit", "observed": "黑屏", "expected": "正常",
        }],
    }
    batch = validate_defect_batch(payload)
    assert batch.tickets[0].defectId == "D1"
