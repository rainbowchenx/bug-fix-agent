"""Optional navigation hints shared by the two SDK stages. Never source evidence."""

from __future__ import annotations

import json
import sys
from pathlib import Path, PureWindowsPath

from bugfix_contracts.defect_batch import BatchTicket


def _strings(values: object) -> list[str]:
    if not isinstance(values, list):
        return []
    return list(dict.fromkeys(
        value.strip() for value in values
        if isinstance(value, str) and 0 < len(value.strip()) <= 240 and value.isprintable()
    ))[:12]


def _existing_path(root: Path, name: str) -> str | None:
    rel = Path(name.replace("\\", "/"))
    if not rel.parts or PureWindowsPath(name).anchor or ".." in rel.parts or ".git" in rel.parts:
        return None
    try:
        path = (root / rel).resolve()
        if path.is_relative_to(root) and (path.is_file() or path.is_dir()):
            return rel.as_posix()
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def load_module_bindings(work_dir: str | Path, profile: str) -> list[dict]:
    root = Path(work_dir).resolve()
    config = root / ".bugfix" / "modules.json"
    try:
        if not config.is_file():
            return []
        if not config.resolve().is_relative_to(root) or config.stat().st_size > 512 * 1024:
            raise ValueError
        data = json.loads(config.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict) or not isinstance(data.get("modules"), list):
            raise ValueError
        if data.get("profile", profile) != profile:
            raise ValueError
    except (OSError, ValueError, RecursionError, RuntimeError):
        print("[agent2] ignored .bugfix/modules.json: check profile, JSON, location and size", file=sys.stderr)
        return []

    result = []
    for index, item in enumerate(data["modules"]):
        item = item if isinstance(item, dict) else {}
        names = _strings([item.get("testModule")])
        paths = _strings(item.get("paths"))
        existing = [path for value in paths if (path := _existing_path(root, value))]
        routes, ipc = _strings(item.get("routes")), _strings(item.get("ipc"))
        if not names or not (existing or routes or ipc):
            print(f"[agent2] ignored modules[{index}]: missing name or usable location", file=sys.stderr)
            continue
        if len(existing) != len(paths):
            print(f"[agent2] modules[{index}]: skipped invalid or missing paths", file=sys.stderr)
        result.append({
            "kind": "test_module", "testModule": names[0], "aliases": _strings(item.get("aliases")),
            "paths": existing, "routes": routes, "ipc": ipc,
        })
    return result


def module_hints(ticket: BatchTicket, bindings: list[dict], modules: list[dict]) -> list[dict]:
    """Prefer exact module labels. Keep competing locations for the model to confirm."""
    labels = {(value or "").strip().casefold() for value in (ticket.testModule, ticket.titleTag)}
    title = ticket.title.casefold()
    ranked = []
    for item in bindings:
        if not isinstance(item, dict) or item.get("kind") != "test_module":
            continue
        names = _strings([item.get("testModule"), *_strings(item.get("aliases"))])
        score = max((3 if name.casefold() in labels else 1 if len(name) >= 2 and name.casefold() in title else 0
                     for name in names), default=0)
        if score:
            ranked.append((score, {"source": "project", **{k: item[k] for k in
                            ("testModule", "paths", "routes", "ipc") if item.get(k)}}))
    for module in modules:
        name = str(module.get("id") or "")
        path = module.get("path")
        if name and path and path != "." and name.casefold() in labels:
            ranked.append((2, {"source": "architecture", "module": name, "paths": [path]}))
    return [hint for _, hint in sorted(ranked, key=lambda pair: -pair[0])[:3]]
