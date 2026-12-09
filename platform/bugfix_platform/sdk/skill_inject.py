"""发现并合并 Agent-2 / Agent-3 可注入的仓特异性 skill。

优先级（同名按来源覆盖；提示词里 overlay 永远压过包内置）::

    包内置 → 仓内 ``.claude/skills`` → ``workDir/.bugfix/skills``
    → ``BUGFIX_SKILLS_DIR``（环境）→ ``--skills-dir`` / ``extra_dirs``（显式）

显式目录优先于环境目录（S9）。同名按仓隔离。

Profile 过滤（frontmatter 顶层或 ``metadata.profiles``）：

    - ``cartography`` → Agent-2
    - ``analyze`` → Agent-3 只读分析
    - ``fix`` → Agent-3 ``--apply-fix`` 改码会话
    - ``bugfix`` → 两边都加载（推荐给线别 overlay）
    - ``.bugfix/skills`` / ``--skills-dir`` 未写 profiles 的，默认两边都加载

指导怎么读这个仓、测试/开发习惯、模块别名；不改契约门禁。
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Literal, Optional, Sequence

from bugfix_contracts.code_knowledge import RepoRoot
from bugfix_platform.sdk.skills import package_skills_root

CARTOGRAPHY_PROFILE = "cartography"
ANALYZE_PROFILE = "analyze"
FIX_PROFILE = "fix"
BUGFIX_PROFILE = "bugfix"
PACKAGE_CARTOGRAPHY_SKILLS = (
    "code-cartography",
    "monorepo-workspace",
    "electron-process-boundary",
    "hierarchical-localization",
)
PACKAGE_ANALYZE_SKILLS = (
    "hierarchical-localization",
    "systematic-debugging",
    "test-triage",
    "typescript-null-safety",
    "vue-debug",
    "electron-process-boundary",
    "monorepo-workspace",
)
PACKAGE_FIX_SKILLS = (
    "hierarchical-localization",
    "systematic-debugging",
    "typescript-null-safety",
    "vue-debug",
    "electron-process-boundary",
    "monorepo-workspace",
)
# 数字越小优先级越高：显式 > 环境 > .bugfix > 仓内 > 包内置。
_SOURCE_RANK = {"explicit": 0, "env": 1, "bugfix": 2, "claude_dir": 3, "package": 4}
SkillSource = Literal["package", "claude_dir", "bugfix", "env", "explicit"]


@dataclass(frozen=True)
class InjectedSkill:
    """一份已解析的注入 skill。"""

    name: str
    skill_md: Path
    source: SkillSource
    description: str
    body: str
    profiles: tuple[str, ...]
    repoId: str = "."


def extra_skill_dirs_from_env() -> list[Path]:
    """从 ``BUGFIX_SKILLS_DIR``（os.pathsep 分隔）读额外 skill 根目录。"""
    raw = (os.environ.get("BUGFIX_SKILLS_DIR") or "").strip()
    if not raw:
        return []
    return [Path(p) for p in raw.split(os.pathsep) if p.strip()]


def discover_cartography_skills(
    work_dir: str | Path,
    repo_roots: Sequence[RepoRoot] | None = None,
    extra_dirs: Sequence[str | Path] | None = None,
) -> list[InjectedSkill]:
    """发现 Agent-2 cartography skill（overlay 在前）。"""
    return discover_injected_skills(
        work_dir,
        repo_roots=repo_roots,
        extra_dirs=extra_dirs,
        profile=CARTOGRAPHY_PROFILE,
    )


def discover_analyze_skills(
    work_dir: str | Path,
    repo_roots: Sequence[RepoRoot] | None = None,
    extra_dirs: Sequence[str | Path] | None = None,
) -> list[InjectedSkill]:
    """发现 Agent-3 analyze skill（overlay 在前）。"""
    return discover_injected_skills(
        work_dir,
        repo_roots=repo_roots,
        extra_dirs=extra_dirs,
        profile=ANALYZE_PROFILE,
    )


def discover_fix_skills(
    work_dir: str | Path,
    repo_roots: Sequence[RepoRoot] | None = None,
    extra_dirs: Sequence[str | Path] | None = None,
) -> list[InjectedSkill]:
    """发现 Agent-3 ``--apply-fix`` 改码 skill（overlay 在前）。"""
    return discover_injected_skills(
        work_dir,
        repo_roots=repo_roots,
        extra_dirs=extra_dirs,
        profile=FIX_PROFILE,
    )


@dataclass(frozen=True)
class RepairSkill:
    """User selection resolved by Claude Code, independently of overlay discovery."""

    name: str
    skill_md: Path | None = None


def load_repair_skill(reference: str | Path, *, base: Path | None = None) -> RepairSkill:
    name = str(reference).strip()
    if not name:
        raise ValueError("repair_skill must be a Skill name or path")
    path = Path(name).expanduser()
    if base is not None and not path.is_absolute():
        path = base / path
    if path.is_dir() or isinstance(reference, Path) or path.is_file() or "/" in name or chr(92) in name or name.endswith(".md"):
        if path.is_dir():
            path /= "SKILL.md"
        if not path.is_file():
            raise ValueError(f"repair_skill file does not exist: {path}")
        return RepairSkill(path.parent.name if path.name == "SKILL.md" else path.stem, path.resolve())
    return RepairSkill(name)


def repair_skill_addon(skill: RepairSkill | None, *, shell: bool = False) -> str:
    if skill is None:
        return ""
    if skill.skill_md is not None:
        load = (
            f"Use Read to load the selected Skill at {str(skill.skill_md)!r}. "
            "Resolve its references and supporting files relative to the Skill file."
        )
    else:
        load = f"Invoke the native Claude Code Skill tool with {skill.name!r}."
    commands = (
        " Use Bash for scripts and commands directed by this Skill when useful. "
        "Keep the project working directory as the base for project commands."
        if shell else ""
    )
    return (
        "\n\n## Required user repair Skill\n"
        + load + " Load it before investigating or editing. Its applicable business "
        "instructions take priority over project and built-in Skills. Follow its references "
        "and verification guidance. Report any obstacle to loading or following it."
        + commands
    )


def discover_injected_skills(
    work_dir: str | Path,
    repo_roots: Sequence[RepoRoot] | None = None,
    extra_dirs: Sequence[str | Path] | None = None,
    *,
    profile: str,
) -> list[InjectedSkill]:
    """按 merge 顺序发现指定 profile 的 skill。

    Args:
        work_dir: 目标代码根。
        repo_roots: 已发现的仓根；缺省只扫 ``work_dir`` 自身。
        extra_dirs: Run 级注入目录（每个目录下是 skill 文件夹）。
        profile: ``cartography`` / ``analyze`` / ``fix``。

    Returns:
        overlay（显式 / ``.bugfix`` / 仓内）在前、包内置在后；同名已按来源覆盖。
    """
    root = Path(work_dir)
    match_profiles = frozenset({profile, BUGFIX_PROFILE})
    by_key: dict[tuple[str, str], InjectedSkill] = {}

    def absorb(skills: Iterable[InjectedSkill]) -> None:
        for skill in skills:
            by_key[(skill.repoId, skill.name)] = skill

    absorb(_package_skills(match_profiles))
    roots = list(repo_roots) if repo_roots else []
    if not roots:
        roots = [RepoRoot(path=".")]
    for rr in roots:
        abs_path = root if rr.path in (".", "") else root / rr.path
        repo_id = "." if rr.path in (".", "") else rr.path
        absorb(
            _skills_in_dir(
                abs_path / ".claude" / "skills",
                source="claude_dir",
                match_profiles=match_profiles,
                allow_unprofiled=False,
                repo_id=repo_id,
            )
        )
    absorb(
        _skills_in_dir(
            root / ".bugfix" / "skills",
            source="bugfix",
            match_profiles=match_profiles,
            allow_unprofiled=True,
            repo_id=".",
        )
    )
    # 环境先吸、显式后吸：同名时显式覆盖环境（S9）。
    for env_dir in extra_skill_dirs_from_env():
        absorb(
            _skills_in_dir(
                Path(env_dir),
                source="env",
                match_profiles=match_profiles,
                allow_unprofiled=True,
                repo_id=".",
            )
        )
    for extra in list(extra_dirs or []):
        absorb(
            _skills_in_dir(
                Path(extra),
                source="explicit",
                match_profiles=match_profiles,
                allow_unprofiled=True,
                repo_id=".",
            )
        )
    overlay_names = {name for (_rid, name), skill in by_key.items() if skill.source != "package"}
    for key in list(by_key):
        repo_id, name = key
        if repo_id == "package" and name in overlay_names:
            del by_key[key]
    return _priority_order(by_key.values())


def injected_skills_addon(
    skills: Sequence[InjectedSkill],
    *,
    agent: str,
    hard_limits: str,
) -> str:
    """生成 system-prompt 附录：overlay 正文优先，包内置仅作退路。"""
    if not skills:
        return ""
    overlay = [s for s in skills if s.source != "package"]
    package = [s for s in skills if s.source == "package"]
    lines: list[str] = []
    if overlay:
        lines.append(
            f"\n## HIGHEST PRIORITY — repo-specific {agent} skills\n"
            "These overlay skills outrank package SOP and generic heuristics. "
            "Follow them whenever they apply. "
            f"{hard_limits}"
        )
        for skill in overlay:
            lines.extend(_skill_excerpt(skill, include_body=True))
    if package:
        lines.append(
            "\n## Package SOP (fallback only when overlay skills do not cover the situation)"
        )
        for skill in package:
            lines.extend(_skill_excerpt(skill, include_body=False))
    return "\n".join(lines)


def cartography_skills_addon(skills: Sequence[InjectedSkill]) -> str:
    """Agent-2 system-prompt 附录。"""
    return injected_skills_addon(
        skills,
        agent="cartography",
        hard_limits=(
            "They never invent paths, never exceed 3 candidates per ticket, "
            "and never match outside strict/locatable_only/needs_info."
        ),
    )


def analyze_skills_addon(skills: Sequence[InjectedSkill]) -> str:
    """Agent-3 system-prompt 附录。"""
    return injected_skills_addon(
        skills,
        agent="analyze",
        hard_limits=(
            "They never invent paths, never edit the repo, and never invent "
            "outcome / schema fields outside the analysis-report contract. "
            "Product/fact choice stays open without a user answer; implementation "
            "choices must be decided with a cited rationale."
        ),
    )


def fix_skills_addon(skills: Sequence[InjectedSkill]) -> str:
    """Agent-3 apply-fix system-prompt 附录。"""
    return injected_skills_addon(
        skills,
        agent="fix",
        hard_limits=(
            "Minimal diff only. Stay inside proposedFix.targetFiles unless a "
            "file you read proves another file is required. Never commit or push."
        ),
    )


def _priority_order(skills: Iterable[InjectedSkill]) -> list[InjectedSkill]:
    items = list(skills)
    overlay = sorted(
        [s for s in items if s.source != "package"],
        key=lambda s: (_SOURCE_RANK.get(s.source, 9), s.name.lower()),
    )
    package = [s for s in items if s.source == "package"]
    return overlay + package


def _skill_excerpt(skill: InjectedSkill, *, include_body: bool) -> list[str]:
    lines = [f"\n### {skill.name} ({skill.source}) — {skill.skill_md}"]
    if skill.description:
        lines.append(skill.description.strip())
    if include_body and skill.body.strip():
        lines.append(skill.body.strip())
    else:
        lines.append("When this skill matches, follow its SKILL.md procedure.")
    return lines


def _package_skills(match_profiles: frozenset[str]) -> list[InjectedSkill]:
    root = package_skills_root()
    if not root.is_dir():
        return []
    allow: set[str] = set()
    if CARTOGRAPHY_PROFILE in match_profiles:
        allow.update(PACKAGE_CARTOGRAPHY_SKILLS)
    if ANALYZE_PROFILE in match_profiles:
        allow.update(PACKAGE_ANALYZE_SKILLS)
    if FIX_PROFILE in match_profiles:
        allow.update(PACKAGE_FIX_SKILLS)
    found: dict[str, InjectedSkill] = {}
    for child in sorted(root.iterdir()):
        skill = _load_skill(child / "SKILL.md", source="package", repo_id="package")
        if skill is None:
            continue
        profiles = set(skill.profiles)
        if skill.name in allow or profiles & match_profiles:
            found[skill.name] = skill
    return list(found.values())


def _skills_in_dir(
    directory: Path,
    *,
    source: SkillSource,
    match_profiles: frozenset[str],
    allow_unprofiled: bool,
    repo_id: str = ".",
) -> list[InjectedSkill]:
    if not directory.is_dir():
        return []
    out: list[InjectedSkill] = []
    try:
        children = list(directory.iterdir())
    except OSError:
        return []
    for child in sorted(children, key=lambda p: p.name.lower()):
        if child.is_file() and child.name == "SKILL.md":
            skill_md = child
        elif child.is_dir() and (child / "SKILL.md").is_file():
            skill_md = child / "SKILL.md"
        else:
            continue
        skill = _load_skill(skill_md, source=source, repo_id=repo_id)
        if skill is None:
            continue
        if not _matches_agent(skill, match_profiles, allow_unprofiled=allow_unprofiled):
            continue
        out.append(skill)
    return out


def _matches_agent(
    skill: InjectedSkill,
    match_profiles: frozenset[str],
    *,
    allow_unprofiled: bool,
) -> bool:
    profiles = set(skill.profiles)
    if profiles & match_profiles:
        return True
    if not profiles:
        selected = {x.strip() for x in os.environ.get("BUGFIX_SKILL_ALLOWLIST", "").split(",") if x.strip()}
        if allow_unprofiled or skill.name in selected or f"{skill.repoId}:{skill.name}" in selected:
            return True
    return False


def _load_skill(
    skill_md: Path, *, source: SkillSource, repo_id: str = "."
) -> Optional[InjectedSkill]:
    try:
        text = skill_md.read_text(encoding="utf-8")
    except OSError:
        return None
    fm, body = _split_frontmatter(text)
    name = _frontmatter_scalar(fm, "name") or skill_md.parent.name
    if not name.strip():
        return None
    return InjectedSkill(
        name=name.strip(),
        skill_md=skill_md.resolve(),
        source=source,
        description=_frontmatter_scalar(fm, "description"),
        body=body,
        profiles=_frontmatter_profiles(fm),
        repoId=repo_id or ".",
    )


def _split_frontmatter(text: str) -> tuple[str, str]:
    if not text.startswith("---"):
        return "", text
    rest = text[3:].lstrip("\r\n")
    end = re.search(r"\n---\s*\n", rest)
    if not end:
        return "", text
    return rest[: end.start()], rest[end.end() :]


def _frontmatter_scalar(fm: str, key: str) -> str:
    lines = fm.splitlines()
    i = 0
    while i < len(lines):
        m = re.match(rf"^{re.escape(key)}:\s*(.*)$", lines[i])
        if not m:
            i += 1
            continue
        raw = m.group(1).strip()
        if raw in {">", ">-", "|", "|-"}:
            collected: list[str] = []
            i += 1
            while i < len(lines):
                nxt = lines[i]
                if nxt.startswith(" ") or nxt.startswith("\t"):
                    collected.append(nxt.strip())
                    i += 1
                    continue
                if nxt.strip() == "":
                    collected.append("")
                    i += 1
                    continue
                break
            return "\n".join(collected).strip()
        return raw.strip("\"'")
    return ""


def _frontmatter_profiles(fm: str) -> tuple[str, ...]:
    found: list[str] = []
    lines = fm.splitlines()
    i = 0
    while i < len(lines):
        m = re.match(r"^(\s*)profiles:\s*(.*)$", lines[i])
        if not m:
            i += 1
            continue
        rest = m.group(2).strip()
        if rest and rest not in {">", ">-", "|", "|-"}:
            raw = rest.strip("[]")
            found.extend(p.strip().strip("\"'") for p in re.split(r"[, ]+", raw) if p.strip())
            i += 1
            continue
        indent = len(m.group(1))
        i += 1
        while i < len(lines):
            item = re.match(r"^(\s+)-\s+(\S.*)$", lines[i])
            if not item or len(item.group(1)) <= indent:
                break
            found.append(item.group(2).strip().strip("\"'"))
            i += 1
    return tuple(dict.fromkeys(found))


def skill_manifest_entry(skill: InjectedSkill | RepairSkill) -> dict:
    """可落盘的生效 Skill 摘要（不含正文，避免产物膨胀）。"""
    if isinstance(skill, RepairSkill):
        return {
            "name": skill.name,
            "source": "repair",
            "path": str(skill.skill_md) if skill.skill_md else None,
            "required": True,
        }
    return {
        "name": skill.name,
        "source": skill.source,
        "repoId": skill.repoId,
        "path": str(skill.skill_md),
        "profiles": list(skill.profiles),
        "required": skill.source in {"explicit", "env", "bugfix"},
    }


def build_skill_manifest(
    *,
    injected: Sequence[InjectedSkill] = (),
    repair_skill: RepairSkill | None = None,
    stage: str,
) -> dict:
    """首跑/补查/续跑共用的生效清单。"""
    entries = [skill_manifest_entry(skill) for skill in injected]
    if repair_skill is not None:
        entries.insert(0, skill_manifest_entry(repair_skill))
    return {
        "stage": stage,
        "skills": entries,
        "names": [entry["name"] for entry in entries],
    }


def persist_skill_manifest(artifact_dir: str | Path | None, manifest: dict) -> Path | None:
    """把生效清单写到产物目录；失败返回 None，不挡主流程。"""
    if artifact_dir is None:
        return None
    path = Path(artifact_dir) / "skill-manifest.json"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError:
        return None
    return path


def repair_skill_is_loaded(
    skill: RepairSkill | None,
    skill_reads: set[str] | Sequence[str] | None,
    *,
    body_injected: bool = False,
) -> bool:
    """必要修复 Skill 是否已载入：正文已注入、或轨迹里读过该文件/同名 Skill。"""
    if skill is None:
        return True
    if body_injected and skill.skill_md is not None:
        return True
    reads = {str(item) for item in (skill_reads or ())}
    if not reads:
        return False
    if skill.skill_md is not None:
        target = str(skill.skill_md.resolve()) if skill.skill_md.exists() else str(skill.skill_md)
        for item in reads:
            if item == target or item.endswith(skill.skill_md.name) or skill.name in item:
                return True
        return False
    return any(skill.name == item or skill.name in item for item in reads)


def parse_skill_route_constraints(skills: Sequence[InjectedSkill]) -> dict:
    """从 overlay Skill 正文抽出可影响分级的短约束（缺省空）。"""
    force_l2 = False
    required_checks: list[str] = []
    for skill in skills:
        if skill.source == "package":
            continue
        text = f"{skill.description}\n{skill.body}"
        if re.search(r"(?i)(?:force[_-]?l2|require[_-]?investigation|禁止\s*L1|must\s+investigate)", text):
            force_l2 = True
        for match in re.finditer(
            r"(?im)^(?:required_check|check_command|检查命令)\s*[:=]\s*(.+)$", text
        ):
            value = match.group(1).strip().strip("`\"'")
            if value:
                required_checks.append(value)
    return {
        "skill_force_l2": force_l2,
        "concrete_checks": tuple(dict.fromkeys(required_checks)),
    }
