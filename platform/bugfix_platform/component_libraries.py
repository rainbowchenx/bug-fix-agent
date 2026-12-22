"""Per-ticket, read-only evidence from named npm packages and checked-in UMD assets."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path, PureWindowsPath


DEFAULT_CONFIG = Path(__file__).with_name("component-libraries.json")
_PACKAGE = re.compile(r"(?:@[\w.-]+/)?[\w-][\w.-]*")
_SOURCE = {".js", ".cjs", ".mjs", ".ts", ".tsx", ".jsx", ".vue", ".css", ".scss", ".less"}


def _relative(value: str) -> Path:
    if (not value or PureWindowsPath(value).anchor or ":" in value or "\\" in value
            or any(not p or p.startswith(".") or p.endswith((" ", ".")) for p in value.split("/"))):
        raise ValueError("expected a relative path")
    return Path(value)


def _text(root: Path, path: Path, limit: int) -> str:
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(root) or not resolved.is_file() or resolved.stat().st_size > limit:
        raise ValueError("unavailable file")
    return resolved.read_text(encoding="utf-8-sig")


def _manifest(root: Path, path: Path) -> dict:
    data = json.loads(_text(root, path, 16 * 1024 * 1024))
    if not isinstance(data, dict):
        raise ValueError("invalid manifest")
    return data


def _load(source: Path) -> list[dict]:
    config = source / ".bugfix" / DEFAULT_CONFIG.name
    try:
        if not config.exists():
            config = DEFAULT_CONFIG
        raw = json.loads(_text(source if config != DEFAULT_CONFIG else config.parent, config, 65536))
        items = raw["libraries"]
        if not isinstance(items, list):
            raise ValueError
        result = []
        for item in items:
            name = item.get("name", "").strip()
            values = {}
            for key in ("packages", "componentPrefixes", "umdGlobals", "umdFiles"):
                entries = item.get(key, [])
                if not isinstance(entries, list):
                    raise ValueError
                values[key] = [v.strip() for v in entries if v.strip()]
            if not name and not any(values.values()):
                continue
            if not name or not (values["packages"] or values["umdFiles"]):
                raise ValueError
            if any(not _PACKAGE.fullmatch(p) for p in values["packages"]):
                raise ValueError
            for asset in values["umdFiles"]:
                if _relative(asset).suffix.lower() not in _SOURCE:
                    raise ValueError
            result.append({"name": name, **values})
        return result
    except (OSError, ValueError, AttributeError, KeyError, TypeError, RecursionError, RuntimeError):
        print("[agent3] ignored invalid component-libraries.json", file=sys.stderr)
        return []


def _expected_version(root: Path, folder: Path, package: str) -> str:
    # The same package may resolve to different versions in sibling apps.
    for parent in (folder, *folder.parents):
        lock = parent / "package-lock.json"
        if lock.is_file():
            key = (folder / "node_modules" / package).relative_to(parent).as_posix()
            data = _manifest(root, lock)
            if "packages" in data:
                return data["packages"].get(key, {}).get("version", "")
            if parent == folder:
                return data.get("dependencies", {}).get(package, {}).get("version", "")
        if parent == root:
            break
    manifest = _manifest(root, folder / "package.json")
    return manifest.get("dependencies", {}).get(package) or manifest.get("devDependencies", {}).get(package, "")


def enforce_library_boundary(entry: dict) -> None:
    blocker = entry.get("blockers")
    if isinstance(blocker, dict) and (blocker.get("kind") == "component_library"
                                     or blocker.get("libraryRef") or blocker.get("libraryQuote")):
        blocker["kind"] = "component_library"
        entry.update(outcome="outside_workspace", proposedFix=None, patch=None)


def _asset(path: Path, libraries: list[dict]) -> dict | None:
    normalized = "/" + path.as_posix().casefold()
    return next((lib for lib in libraries if any(
        normalized.endswith("/" + name.casefold()) for name in lib["umdFiles"]
    )), None)


def protected_path(path: Path, libraries: list[dict]) -> bool:
    return ("node_modules" in path.as_posix().casefold().split("/")
            or path.name.casefold() == DEFAULT_CONFIG.name or bool(_asset(path, libraries)))


class LibraryEvidence:
    def __init__(self, source: Path, checkout: Path, repos: tuple[Path, ...] = (Path("."),)):
        self.source = source.resolve()
        self.checkout = checkout.resolve()
        self.repos = repos
        self.libraries = _load(self.source)
        self.reads: dict[str, dict] = {}

    def protected(self, path: Path) -> bool:
        return protected_path(path, self.libraries)

    def _resolve(self, path: Path) -> tuple[dict, str]:
        if not any(path.is_relative_to(repo) for repo in self.repos):
            raise ValueError
        if "node_modules" not in path.parts:
            library = _asset(path, self.libraries)
            if not library or (self.checkout / path).resolve() != self.checkout / path:
                raise ValueError
            return {"name": library["name"], "format": "umd"}, _text(
                self.checkout, self.checkout / path, 16 * 1024 * 1024)
        index = path.parts.index("node_modules")
        folder = Path(*path.parts[:index])
        modules = self.source / folder / "node_modules"
        if modules.resolve() != modules or path.parts.count("node_modules") != 1:
            raise ValueError
        relative = Path(*path.parts[index + 1:])
        for library in self.libraries:
            for package in library["packages"]:
                if not relative.is_relative_to(package):
                    continue
                base = (modules / package).resolve()
                if base != modules / package:
                    raise ValueError
                manifest = _manifest(base, base / "package.json")
                version = manifest.get("version")
                if manifest.get("name") != package or not isinstance(version, str) or not version:
                    raise ValueError
                info = {"name": library["name"], "format": "npm", "package": package, "version": version}
                if relative == Path(package) / "package.json":
                    return info, json.dumps({k: manifest.get(k) for k in ("main", "module", "style", "exports")})
                if version != _expected_version(self.checkout, self.checkout / folder, package):
                    raise ValueError
                return info, _text(base, self.source / path, 16 * 1024 * 1024)
        raise ValueError

    def read(self, path: str, find: str = "") -> dict:
        try:
            file = _relative(path)
            if file.suffix.lower() not in _SOURCE and file.name != "package.json":
                raise ValueError
            info, text = self._resolve(file)
            offset = text.find(find)
            if offset < 0:
                return {"error": "text not found"}
            excerpt = text[max(0, offset - 800):offset + 3200]
            result = {**info, "path": path, "excerpt": excerpt}
            if file.name.lower() != "package.json" and not file.name.lower().endswith(".d.ts"):
                ref = f"library-{len(self.reads) + 1}"
                self.reads[ref] = result
                result["libraryRef"] = ref
            return result
        except (OSError, ValueError, AttributeError, TypeError, RecursionError, RuntimeError):
            return {"error": "Unavailable library file or unverified version. Do not infer ownership."}

    def validate(self, blocker: dict) -> str:
        ref = blocker.get("libraryRef")
        read = self.reads.get(ref) if isinstance(ref, str) else None
        quote = blocker.get("libraryQuote")
        if (not read or not isinstance(quote, str) or len(quote.strip()) < 8
                or quote not in read["excerpt"]):
            return "组件库归属缺少本票已读取的实现引用及原文"
        try:
            info, text = self._resolve(_relative(read["path"]))
            if any(read.get(k) != v for k, v in info.items()) or read["excerpt"] not in text:
                return "组件库实现已改变，需重新核实"
        except (OSError, ValueError, AttributeError, TypeError, RecursionError, RuntimeError):
            return "当前无法核实组件库实现或版本"
        package = f" {read['package']}@{read['version']}" if "package" in read else ""
        label = f"{read['name']} ({read['format']}{package}) · {read['path']}"
        blocker["detail"] = f"{label}\n{blocker['detail']}"
        return ""
