"""按 profile 标注归属仓、进程边界、消费者与缺失边界。

三类仓的边界含义不同，但"是不是局部改动"的判据是统一的：

* **归属仓**：路径落在哪个 repoRoot 下（``repo_of``），多仓批次里决定改动范围。
* **进程 / 装配边界**：Renderer / preload / Main / 外部 Node、PC / mobile、宿主 / 子仓 / 共享包。
* **消费者**：谁实际引用它（来自 ``bindings`` 的真实引用，不是目录名）。
* **缺失项**：该有却没有的东西（缺 preload、缺子仓挂载、缺能力对象）。缺失只记
  未知，**不编造调用链**。

规则只认实际引用：目录叫 ``bridge`` 不算桥接，``role`` 由各 ``_map_*`` 从清单和
文件内容推出来；本模块只做归类与缺口统计。
"""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable, Optional, Sequence

from bugfix_contracts.code_knowledge import ArchModule, CartographyProfile, RepoRoot

if TYPE_CHECKING:  # 只做类型提示：architecture 会反过来调用本模块。
    from bugfix_platform.agents.cartographer.architecture import MappedArchitecture


# role → 边界种类。角色由各 profile 的 _map_* 产出，这里只做统一命名。
ROLE_BOUNDARY: dict[str, dict[str, str]] = {
    "electron_node": {
        "main": "main",
        "preload": "preload",
        "renderer": "renderer",
        "ipc_domain": "ipc-domain",
        "driver_asset": "main-asset",
        "external_node": "external-node",
    },
    "device_web": {
        "device_capability": "capability",
        "device_bridge": "capability-bridge",
        "host": "host",
        "route_table": "route-table",
        "route_module": "route",
        "mixin": "shared",
    },
    "micro_frontend": {
        "shell": "host",
        "micro_app": "same-repo",
        "embedded_app": "nested-app",
        "shared_kernel": "shared",
        "route_table": "route-table",
    },
}

_MIXIN_HINT = ("mixin", "mixins")
_GITMODULE_PATH_RE = re.compile(r"^\s*path\s*=\s*(\S+)", re.M)


def repo_of(path: Optional[str], repo_roots: Sequence[RepoRoot]) -> Optional[str]:
    """路径归属哪个 repoRoot（workDir 相对路径）。不匹配返回 ``None``。

    最长前缀优先，避免 ``sub/app`` 抢走 ``sub/app/inner`` 的归属。
    """
    if not path:
        return None
    rel = path.replace("\\", "/").strip("/")
    best: Optional[str] = None
    best_len = -1
    for root in repo_roots:
        recorded = (root.path or ".").replace("\\", "/") or "."
        base = recorded.strip("/")
        if base in ("", "."):
            if best is None:
                best, best_len = recorded, 0
            continue
        if rel == base or rel.startswith(f"{base}/"):
            if len(base) > best_len:
                best, best_len = recorded, len(base)
    return best


def annotate(
    root: Path,
    mapped: "MappedArchitecture",
    *,
    profile: CartographyProfile,
    repo_roots: Sequence[RepoRoot],
) -> "MappedArchitecture":
    """补齐归属仓 / 边界 / 消费者 / 端，并统计缺失边界（就地返回新对象）。"""
    root = Path(root)
    role_map = ROLE_BOUNDARY.get(profile, {})
    modules = list(mapped.modules)
    # 子仓归属只认 .gitmodules 里真实登记的 gitlink，不看目录名。
    submodules = _submodule_paths(root, repo_roots) if profile == "micro_frontend" else ()
    modules = _with_external_nodes(modules, profile=profile, bindings=mapped.bindings)
    if profile == "device_web":
        modules = _with_mixins(root, modules, repo_roots)

    host = next(
        (m for m in modules if m.role == "shell" or m.boundary == "host"), None
    )
    # 宿主在仓外：装配点只是退回的引导文件（apps mounted by host/device page）。
    host_external = host is None or "mounted by host" in (host.notes or "")
    # 先定边界，再定消费者：消费者必须是**确实存在**的那个模块。
    boundaries = [_boundary_of(m, profile, role_map, submodules) for m in modules]
    known = {b for b in boundaries if b}
    annotated: list[ArchModule] = []
    for module, boundary in zip(modules, boundaries):
        end = module.end
        if profile == "device_web" and end is None:
            end = _end_of(module.path)
        annotated.append(module.model_copy(update={
            "repo": module.repo if module.repo is not None else repo_of(module.path, repo_roots),
            "boundary": boundary,
            "end": end,
            "consumer": module.consumer or _consumer(
                module, boundary, profile, host, host_external, known_boundaries=known,
            ),
        }))

    gaps = list(mapped.gaps)
    gaps.extend(_missing(annotated, profile=profile, bindings=mapped.bindings))
    return replace(
        mapped,
        entry_points=list(mapped.entry_points),
        modules=annotated,
        bindings=list(mapped.bindings),
        gaps=list(dict.fromkeys(gaps)),
    )


def _boundary_of(
    module: ArchModule,
    profile: str,
    role_map: dict[str, str],
    submodules: Sequence[str],
) -> Optional[str]:
    boundary = module.boundary or role_map.get(module.role or "")
    if profile == "micro_frontend" and boundary == "same-repo" and _is_submodule(module, submodules):
        return "submodule"
    return boundary


def _submodule_paths(root: Path, repo_roots: Sequence[RepoRoot]) -> tuple[str, ...]:
    """读 ``.gitmodules`` 里登记的 gitlink 路径（workDir 相对）。"""
    paths: list[str] = []
    for base in _bases(root, repo_roots):
        text_path = base / ".gitmodules"
        if not text_path.is_file():
            continue
        try:
            text = text_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for raw in _GITMODULE_PATH_RE.findall(text):
            rel = raw.replace("\\", "/").strip().strip("/")
            if rel:
                paths.append(rel if base == root else f"{base.relative_to(root).as_posix().strip('/')}/{rel}")
    return tuple(dict.fromkeys(paths))


def _is_submodule(module: ArchModule, submodules: Sequence[str]) -> bool:
    if "from=.gitmodules" in (module.notes or ""):
        return True
    path = (module.path or "").replace("\\", "/").strip("/")
    if not path:
        return False
    return any(path == sub or path.startswith(f"{sub}/") for sub in submodules)


def _bases(root: Path, repo_roots: Sequence[RepoRoot]) -> list[Path]:
    roots = [r.path or "." for r in repo_roots] or ["."]
    return [root if (r or ".") in ("", ".") else root / r for r in roots]


def _end_of(path: Optional[str]) -> Optional[str]:
    """PC / mobile 由**实际文件名**判定，不看目录名。

    认 ``main-pc.js`` / ``pc.js`` / ``APP-pc.vue`` / ``*/pc/`` 这些真实入口形态；
    ``mobile`` 同理。判定不出来就留空——宁可未知，不按目录名猜等级。
    """
    if not path:
        return None
    normalized = path.replace("\\", "/")
    name = Path(normalized).name.lower()
    stem = Path(normalized).stem.lower()
    parent = Path(normalized).parent.name.lower()
    if parent in {"pc", "mobile"}:
        return parent
    if stem in {"pc", "main-pc"} or stem.endswith(("-pc", "_pc")):
        return "pc"
    if stem in {"mobile", "main-mobile"} or stem.endswith(("-mobile", "_mobile")):
        return "mobile"
    del name
    return None


def _consumer(
    module: ArchModule,
    boundary: Optional[str],
    profile: str,
    host: Optional[ArchModule],
    host_external: bool = False,
    known_boundaries: Iterable[Optional[str]] = (),
) -> Optional[str]:
    """消费者只从已识别的结构推：宿主装配 app、renderer 经 IPC 到 controller。

    宿主在仓外（没有 shell）时记 ``host:outside-repo``，不编造装配点。
    """
    if profile == "micro_frontend" and boundary in {"same-repo", "submodule", "nested-app"}:
        return "host:outside-repo" if host_external or host is None else host.id
    if profile == "electron_node" and boundary == "renderer":
        return "preload"
    if profile == "electron_node" and boundary == "preload":
        return "main"
    if profile == "device_web" and boundary in {"route", "route-table"}:
        # 能力桥不存在就不能声称"视图由它消费"——没有证据就留空。
        return "device_bridge" if "capability-bridge" in set(known_boundaries) else None
    return None


def _with_external_nodes(
    modules: list[ArchModule], *, profile: str, bindings: Iterable[dict]
) -> list[ArchModule]:
    """外部 Node 服务只认 ``fork`` 绑定这条真实证据。"""
    if profile != "electron_node":
        return modules
    known = {m.path for m in modules if m.path}
    extra: list[ArchModule] = []
    for binding in bindings:
        if binding.get("kind") != "fork":
            continue
        path = str(binding.get("path") or "")
        if not path or path in known:
            continue
        known.add(path)
        extra.append(ArchModule(
            id="external-node",
            path=path,
            role="external_node",
            notes=f"via={binding.get('via') or 'fork'} — external node service, not this repo's main",
        ))
    return [*modules, *extra]


def _with_mixins(
    root: Path, modules: list[ArchModule], repo_roots: Sequence[RepoRoot]
) -> list[ArchModule]:
    """Vue Mixin 是共享复用单元，不是视图；只在真的存在混合目录/文件时登记。"""
    seen = {m.path for m in modules if m.path}
    extra: list[ArchModule] = []
    bases = [root] if repo_of(".", repo_roots) == "" else [root / (r.path or ".") for r in repo_roots]
    for base in bases:
        src = base / "src"
        if not src.is_dir():
            continue
        for hit in _mixin_files(src):
            rel = hit.relative_to(root).as_posix()
            if rel in seen:
                continue
            seen.add(rel)
            extra.append(ArchModule(
                id=f"mixin:{hit.stem}",
                path=rel,
                role="mixin",
                shared=True,
                notes="Vue mixin — shared behaviour, not a view",
            ))
    return [*modules, *extra]


def _mixin_files(src: Path, *, limit: int = 6, max_depth: int = 4) -> list[Path]:
    hits: list[Path] = []
    for path in sorted(src.rglob("*")):
        if len(hits) >= limit:
            break
        if not path.is_file() or path.suffix.lower() not in {".js", ".ts", ".mjs"}:
            continue
        parts = [p.lower() for p in path.relative_to(src).parts]
        if len(parts) > max_depth:
            continue
        if any(part in _MIXIN_HINT for part in parts[:-1]) or "mixin" in path.stem.lower():
            hits.append(path)
    return hits


def _missing(
    modules: Sequence[ArchModule], *, profile: str, bindings: Iterable[dict]
) -> list[str]:
    """缺失项：该有却没有的边界。只记未知，不补造调用链。"""
    boundaries = {m.boundary for m in modules}
    roles = {m.role for m in modules}
    gaps: list[str] = []
    if profile == "unknown":
        return ["profile-unknown", "boundaries-unverified"]
    if profile == "electron_node":
        for role, gap in (
            ("main", "main-missing"),
            ("preload", "preload-missing"),
            ("renderer", "renderer-missing"),
        ):
            if role not in roles:
                gaps.append(gap)
        if "preload" in roles and not any(b.get("kind") == "ipc" for b in bindings):
            gaps.append("ipc-evidence-missing")
    elif profile == "device_web":
        if "device_capability" not in roles:
            gaps.append("capability-object-missing")
        if "route" in roles and "capability-bridge" not in boundaries:
            gaps.append("capability-bridge-missing")
        if not any(m.end for m in modules):
            gaps.append("end-unknown")
    elif profile == "micro_frontend":
        # 没有 shell，或 shell 只是"由宿主/设备页挂载"的退路，都算宿主在仓外。
        inside = any(
            (m.role == "shell" or m.boundary == "host")
            and "mounted by host" not in (m.notes or "")
            for m in modules
        )
        if "micro_app" in roles and not inside:
            gaps.append("host-outside-repo")
        if "shared" not in boundaries and "shared_kernel" in roles:
            gaps.append("shared-kernel-unverified")
    return gaps
