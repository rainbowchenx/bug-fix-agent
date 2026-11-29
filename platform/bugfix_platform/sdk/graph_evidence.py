"""Recognize CodeGraph source blocks and verify their exact live line ranges."""

from pathlib import Path
import re
from typing import Any

_FILE_BLOCK = re.compile(r"^\*\*`([^`\n]+)`\*\*[^\n]*\n[ \t\n]*```[^\n]*\n(.*?)^```", re.M | re.S)


def verified_graph_ranges(
    payload: Any, root: Path, project: Path,
) -> dict[Path, list[tuple[int, list[str]]]]:
    if not project.is_relative_to(root):
        return {}
    if isinstance(payload, dict):
        payload = payload.get("content", payload.get("text"))
    chunks = [payload] if isinstance(payload, str) else [
        part["text"] for part in payload if isinstance(part, dict) and isinstance(part.get("text"), str)
    ] if isinstance(payload, list) else []
    verified: dict[Path, list[tuple[int, list[str]]]] = {}
    files: dict[Path, list[str]] = {}
    for chunk in chunks:
        for match in _FILE_BLOCK.finditer(chunk.replace("\r\n", "\n")):
            try:
                path = (project / match[1]).resolve()
                if not path.is_relative_to(project):
                    continue
                if path not in files:
                    files[path] = path.read_text(encoding="utf-8").splitlines()
            except (OSError, ValueError, RuntimeError):
                continue
            run: list[str] = []
            start = 0
            for line in match[2].splitlines():
                number, sep, body = line.partition("\t")
                number = number.strip()
                if not sep or not number.isascii() or not number.isdecimal() or len(number) > 9:
                    if run:
                        verified.setdefault(path, []).append((start, run))
                        run = []
                    continue
                index = int(number)
                source = files[path]
                if not 1 <= index <= len(source) or source[index - 1] != body:
                    if run:
                        verified.setdefault(path, []).append((start, run))
                        run = []
                    continue
                if run and index != start + len(run):
                    verified.setdefault(path, []).append((start, run))
                    run = []
                if not run:
                    start = index
                run.append(body)
            if run:
                verified.setdefault(path, []).append((start, run))
    return verified
