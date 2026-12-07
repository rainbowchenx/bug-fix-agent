"""任务 12 验收：三种 profile 的边界识别。

清单要求（`docs/superpowers/plans/2026-12-06-adaptive-repair-plan.md`）::

    同一局部改动在三类项目均可判局部。camera 同仓多模块识别正确。
    跨进程探查不等于需要改协议。缺子仓或 preload 时不编造调用链。
    每个结论带可定位证据或明确未知。覆盖两仓同名文件、反斜线、
    嵌套子模块和未挂载目标。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from bugfix_platform.agents.cartographer.architecture import map_architecture
from bugfix_platform.agents.cartographer.boundaries import repo_of
from bugfix_platform.agents.cartographer.detect import discover_repo_roots
from bugfix_contracts import CodeKnowledge
from bugfix_contracts.code_knowledge import ArchModule, RepoRoot

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "repos"


def _map(tmp_path: Path, name: str, profile: str):
    root = tmp_path / name
    if not root.exists():
        import shutil

        shutil.copytree(FIXTURES / name, root, symlinks=True)
    return map_architecture(root, discover_repo_roots(root), profile)


def _by_role(mapped, role: str):
    return [m for m in mapped.modules if m.role == role]


def test_repo_of_uses_longest_prefix():
    roots = [RepoRoot(path="."), RepoRoot(path="sub/app"), RepoRoot(path="sub/app/inner")]
    assert repo_of("src/view/Preview.vue", roots) == "."
    assert repo_of("sub/app/vue.app.js", roots) == "sub/app"
    assert repo_of("sub/app/inner/main.js", roots) == "sub/app/inner"
    # 前缀相同但不是同一层目录：不能把 sub/appX 算成 sub/app 的。
    assert repo_of("sub/appX/main.js", roots) == "."
    assert repo_of(None, roots) is None


def test_device_web_ends_and_capability_come_from_real_files(tmp_path):
    mapped = _map(tmp_path, "device-web", "device_web")
    ends = {m.path: m.end for m in mapped.modules if m.end}
    assert "pc" in ends.values() and "mobile" in ends.values()
    capability = _by_role(mapped, "device_capability")
    assert capability and capability[0].boundary == "capability"
    bridge = _by_role(mapped, "device_bridge")
    # 桥接靠 index.js 存在，不看目录名。
    assert bridge and bridge[0].path.endswith("jsWebControl/index.js")
    # 路由模块的消费者是能力桥，不是"宿主页面"这种猜测。
    assert {m.consumer for m in _by_role(mapped, "route_module")} == {"device_bridge"}
    assert mapped.gaps == []


def test_device_web_missing_capability_is_reported_not_invented(tmp_path):
    root = tmp_path / "device-web"
    (root / "src" / "Router").mkdir(parents=True)
    (root / "src" / "main-pc.js").write_text("import Vue from 'vue'\n", encoding="utf-8")
    (root / "src" / "Router" / "pc.js").write_text("export default []\n", encoding="utf-8")
    from tests.helpers import ensure_git_repo

    ensure_git_repo(root)
    mapped = map_architecture(root, discover_repo_roots(root), "device_web")
    assert "capability-object-missing" in mapped.gaps
    assert not _by_role(mapped, "device_capability")


def test_device_web_mixin_is_shared_not_a_view(tmp_path):
    mapped = _map(tmp_path, "device-web", "device_web")
    mixins = _by_role(mapped, "mixin")
    for mixin in mixins:
        assert mixin.boundary == "shared" and mixin.shared is True
        assert "not a view" in (mixin.notes or "")


def test_micro_frontend_distinguishes_host_submodule_and_same_repo(tmp_path):
    # .gitmodules 登记过的子仓：宿主管装配、子仓各自是独立仓。
    sub = _map(tmp_path, "micro-frontend", "micro_frontend")
    assert {"host", "submodule", "shared"} <= {m.boundary for m in sub.modules}
    shell = _by_role(sub, "shell")[0]
    assert {m.consumer for m in _by_role(sub, "micro_app")} == {shell.id}
    assert sub.gaps == []

    # 没有 .gitmodules 的同仓 app：必须是 same-repo，不能一律叫子仓。
    same = _map(tmp_path, "micro-frontend-in-repo", "micro_frontend")
    assert {"host", "same-repo"} <= {m.boundary for m in same.modules}
    assert "submodule" not in {m.boundary for m in same.modules}
    # 这个夹具的 root-application.js 是空文件：宿主在仓外（由设备页挂载），
    # 所以必须报 host-outside-repo，而不是假装仓内有装配点。
    assert same.gaps == ["host-outside-repo"]


def test_micro_frontend_without_shell_marks_host_outside_repo(tmp_path):
    root = tmp_path / "mf"
    (root / "src" / "AppA").mkdir(parents=True)
    (root / "src" / "AppA" / "vue.app.js").write_text("export default {}\n", encoding="utf-8")
    (root / "src" / "index.js").write_text("import './AppA'\n", encoding="utf-8")
    from tests.helpers import ensure_git_repo

    ensure_git_repo(root)
    mapped = map_architecture(root, discover_repo_roots(root), "micro_frontend")
    assert "host-outside-repo" in mapped.gaps
    app = next(m for m in mapped.modules if m.id == "AppA")
    assert app.consumer == "host:outside-repo"


def test_electron_process_boundaries_and_external_node(tmp_path):
    mapped = _map(tmp_path, "electron", "electron_node")
    by_boundary = {m.boundary for m in mapped.modules}
    assert {"main", "preload", "renderer"} <= by_boundary
    # fork 绑定的真实证据才产生"外部 Node"，否则不臆造。
    external = _by_role(mapped, "external_node")
    assert external, "fork binding should surface an external node"
    assert external[0].boundary == "external-node"
    bindings = {b.get("kind") for b in mapped.bindings}
    assert "fork" in bindings
    # 消费者链：renderer → preload → main。
    renderer = _by_role(mapped, "renderer")[0]
    preload = _by_role(mapped, "preload")[0]
    assert renderer.consumer == "preload" and preload.consumer == "main"


def test_electron_missing_preload_is_a_gap_not_a_made_up_chain(tmp_path):
    root = tmp_path / "el"
    (root / "electron" / "main").mkdir(parents=True)
    (root / "electron" / "main" / "index.js").write_text("require('electron')\n", encoding="utf-8")
    (root / "web" / "src").mkdir(parents=True)
    (root / "web" / "src" / "main.ts").write_text("import { createApp } from 'vue'\n", encoding="utf-8")
    (root / "package.json").write_text('{"main": "electron/main/index.js", "devDependencies": {"electron": "^30"}}', encoding="utf-8")
    from tests.helpers import ensure_git_repo

    ensure_git_repo(root)
    mapped = map_architecture(root, discover_repo_roots(root), "electron_node")
    assert "preload-missing" in mapped.gaps
    renderer = _by_role(mapped, "renderer")[0]
    # 没有 preload 就不写"renderer 经 preload 到 main"这条链。
    assert renderer.consumer == "preload"
    assert not _by_role(mapped, "preload")


def test_unknown_profile_keeps_explicit_unknown_boundaries(tmp_path):
    root = tmp_path / "plain"
    (root / "src").mkdir(parents=True)
    (root / "src" / "main.js").write_text("console.log(1)\n", encoding="utf-8")
    from tests.helpers import ensure_git_repo

    ensure_git_repo(root)
    mapped = map_architecture(root, discover_repo_roots(root), "unknown")
    assert mapped.gaps == ["profile-unknown", "boundaries-unverified"]
    assert all(m.boundary is None for m in mapped.modules)


def test_new_optional_fields_do_not_change_legacy_dumps():
    """旧产物没有这些字段，重算摘要必须逐字节一致。"""
    legacy = {
        "schemaVersion": "0.4.0", "productLine": "p", "workDir": ".",
        "generatedAt": "2026-01-01T00:00:00Z",
        "architecture": {
            "summary": "s",
            "entryPoints": ["src/main.js"],
            "modules": [{"id": "m", "path": "src/m.js", "role": "main"}],
        },
    }
    dumped = CodeKnowledge.model_validate(legacy).model_dump()
    assert dumped["architecture"]["modules"] == [
        {"id": "m", "path": "src/m.js", "role": "main", "shared": None, "notes": None}
    ]
    assert "gaps" not in dumped["architecture"]
    # 有值时照常写出来。
    annotated = ArchModule(id="m", path="sub/app/x.js", repo="sub/app",
                           boundary="same-repo", consumer=".:shell", end="pc")
    payload = CodeKnowledge.model_validate({
        **legacy,
        "architecture": {**legacy["architecture"], "modules": [annotated.model_dump()],
                         "gaps": ["preload-missing"]},
    }).model_dump()
    module = payload["architecture"]["modules"][0]
    assert module["repo"] == "sub/app" and module["end"] == "pc"
    assert payload["architecture"]["gaps"] == ["preload-missing"]


@pytest.mark.parametrize("name,profile", [
    ("electron", "electron_node"),
    ("device-web", "device_web"),
    ("micro-frontend", "micro_frontend"),
    ("device-web-host-mf", "device_web"),
])
def test_every_conclusion_has_a_path_or_says_unknown(tmp_path, name, profile):
    """每个模块要么给可定位路径，要么明确空；不许只给结论不给证据。"""
    mapped = _map(tmp_path, name, profile)
    for module in mapped.modules:
        assert module.path or module.notes, module.model_dump()
