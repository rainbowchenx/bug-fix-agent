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

仓内 ``.claude/skills``（``BUGFIX_REPO_SKILLS``）：

    - ``auto``（默认）—— 未写 profiles 的仓内 skill 视为**业务 skill，每个 stage 都可用**，
      但**正文按需载入**（prompt 只给名称/描述/路径，让模型自己 Read），避免把整仓 skill
      正文塞进 prompt。写了 profiles 且命中的照旧注正文。
    - ``strict`` —— 回到旧行为：未写 profiles 的仓内 skill 不注入。
    - ``off`` —— 完全不发现仓内 skill（做「有/无业务 Skill」对照实验用）。

无论哪种模式，**被跳过的仓内 skill 一律记账**（``SkippedSkill`` + manifest ``skipped``
+ 产物 ``skillDiscovery`` + stderr 一行）——G2 真仓核查抓到过「18 个业务 skill 被静默
过滤、manifest 只列 7 个包内置」的事故。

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
# 仓内 .claude/skills 的发现策略（G2 P0：默认不能让业务 skill 静默消失）。
REPO_SKILL_MODES = ("auto", "strict", "off")
REPO_SKILL_ENV = "BUGFIX_REPO_SKILLS"
SKILL_ALLOWLIST_ENV = "BUGFIX_SKILL_ALLOWLIST"
SKIP_PROFILE_MISMATCH = "profile_mismatch"
SKIP_STRICT_UNPROFILED = "strict_unprofiled"
SKIP_REPO_DISABLED = "repo_skills_disabled"
SKIP_UNREADABLE = "unreadable"


def repo_skill_mode_from_env(environ: Optional[dict] = None) -> str:
    """仓内 skill 策略：``auto``（默认）/ ``strict`` / ``off``；非法值回落 ``auto``。"""
    source = os.environ if environ is None else environ
    raw = (source.get(REPO_SKILL_ENV) or "auto").strip().lower()
    return raw if raw in REPO_SKILL_MODES else "auto"


def _allowlisted_names() -> set[str]:
    return {
        x.strip()
        for x in (os.environ.get(SKILL_ALLOWLIST_ENV) or "").split(",")
        if x.strip()
    }


@dataclass(frozen=True)
class InjectedSkill:
    """一份已解析的注入 skill。

    ``bodyInjected``：正文是否直接进 system prompt。为 ``False`` 时 prompt 只给
    名称/描述/路径，模型判断相关后自己 ``Read``——用于未声明 profiles 的仓内业务
    skill（体积大、与 stage 无关，但绝不能因为没写 profiles 就消失）。
    """

    name: str
    skill_md: Path
    source: SkillSource
    description: str
    body: str
    profiles: tuple[str, ...]
    repoId: str = "."
    bodyInjected: bool = True


@dataclass(frozen=True)
class SkippedSkill:
    """一份被发现但未注入的 skill——必须带原因，不许静默消失。"""

    name: str
    skill_md: Path
    source: SkillSource
    repoId: str
    reason: str
    profiles: tuple[str, ...] = ()


@dataclass(frozen=True)
class SkillDiscovery:
    """一次发现的完整账：注入的 + 跳过的（带原因）。"""

    injected: tuple[InjectedSkill, ...]
    skipped: tuple[SkippedSkill, ...] = ()

    def __iter__(self):
        return iter(self.injected)

    def __len__(self) -> int:
        return len(self.injected)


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
    return list(
        discover_injected_skills_report(
            work_dir,
            repo_roots=repo_roots,
            extra_dirs=extra_dirs,
            profile=CARTOGRAPHY_PROFILE,
        ).injected
    )


def discover_cartography_skills_report(
    work_dir: str | Path,
    repo_roots: Sequence[RepoRoot] | None = None,
    extra_dirs: Sequence[str | Path] | None = None,
) -> SkillDiscovery:
    """同 :func:`discover_cartography_skills`，但连跳过项一起返回。"""
    return discover_injected_skills_report(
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
    return list(
        discover_injected_skills_report(
            work_dir,
            repo_roots=repo_roots,
            extra_dirs=extra_dirs,
            profile=ANALYZE_PROFILE,
        ).injected
    )


def discover_analyze_skills_report(
    work_dir: str | Path,
    repo_roots: Sequence[RepoRoot] | None = None,
    extra_dirs: Sequence[str | Path] | None = None,
) -> SkillDiscovery:
    """同 :func:`discover_analyze_skills`，但连跳过项一起返回。"""
    return discover_injected_skills_report(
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
    return list(
        discover_injected_skills_report(
            work_dir,
            repo_roots=repo_roots,
            extra_dirs=extra_dirs,
            profile=FIX_PROFILE,
        ).injected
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
    """按 merge 顺序发现指定 profile 的 skill（只看注入项）。"""
    return list(
        discover_injected_skills_report(
            work_dir,
            repo_roots=repo_roots,
            extra_dirs=extra_dirs,
            profile=profile,
        ).injected
    )


def discover_injected_skills_report(
    work_dir: str | Path,
    repo_roots: Sequence[RepoRoot] | None = None,
    extra_dirs: Sequence[str | Path] | None = None,
    *,
    profile: str,
) -> SkillDiscovery:
    """按 merge 顺序发现指定 profile 的 skill，并带回**跳过的账**。

    Args:
        work_dir: 目标代码根。
        repo_roots: 已发现的仓根；缺省只扫 ``work_dir`` 自身。
        extra_dirs: Run 级注入目录（每个目录下是 skill 文件夹）。
        profile: ``cartography`` / ``analyze`` / ``fix``。

    Returns:
        :class:`SkillDiscovery`——``injected`` 为 overlay（显式 / 环境 / ``.bugfix`` /
        仓内）在前、包内置在后；``skipped`` 为每个被跳过项 + 原因。
    """
    root = Path(work_dir)
    match_profiles = frozenset({profile, BUGFIX_PROFILE})
    by_key: dict[tuple[str, str], InjectedSkill] = {}
    skipped: list[SkippedSkill] = []

    def absorb(skills: Iterable[InjectedSkill]) -> None:
        for skill in skills:
            by_key[(skill.repoId, skill.name)] = skill

    absorb(_package_skills(match_profiles))
    mode = repo_skill_mode_from_env()
    roots = list(repo_roots) if repo_roots else []
    if not roots:
        roots = [RepoRoot(path=".")]
    for rr in roots:
        abs_path = root if rr.path in (".", "") else root / rr.path
        repo_id = "." if rr.path in (".", "") else rr.path
        found, missed = _scan_skills_in_dir(
            abs_path / ".claude" / "skills",
            source="claude_dir",
            match_profiles=match_profiles,
            repo_id=repo_id,
            # auto：未写 profiles 的业务 skill 全 stage 可用，正文按需载入。
            allow_unprofiled=mode != "strict",
            on_demand_unprofiled=mode == "auto",
            disable_reason=SKIP_REPO_DISABLED if mode == "off" else None,
        )
        absorb(found)
        skipped.extend(missed)
    found, missed = _scan_skills_in_dir(
        root / ".bugfix" / "skills",
        source="bugfix",
        match_profiles=match_profiles,
        repo_id=".",
        allow_unprofiled=True,
    )
    absorb(found)
    skipped.extend(missed)
    # 环境先吸、显式后吸：同名时显式覆盖环境（S9）。
    for env_dir in extra_skill_dirs_from_env():
        found, missed = _scan_skills_in_dir(
            Path(env_dir),
            source="env",
            match_profiles=match_profiles,
            repo_id=".",
            allow_unprofiled=True,
        )
        absorb(found)
        skipped.extend(missed)
    for extra in list(extra_dirs or []):
        found, missed = _scan_skills_in_dir(
            Path(extra),
            source="explicit",
            match_profiles=match_profiles,
            repo_id=".",
            allow_unprofiled=True,
        )
        absorb(found)
        skipped.extend(missed)
    overlay_names = {name for (_rid, name), skill in by_key.items() if skill.source != "package"}
    for key in list(by_key):
        repo_id, name = key
        if repo_id == "package" and name in overlay_names:
            del by_key[key]
    injected = tuple(_priority_order(by_key.values()))
    # 被同名高优先来源盖掉的仓内 skill 也要记账，不能凭空消失。
    live = {str(skill.skill_md) for skill in injected}
    return SkillDiscovery(
        injected=injected,
        skipped=tuple(
            item
            for item in _dedupe_skipped(skipped)
            if str(item.skill_md) not in live
        ),
    )


def _dedupe_skipped(items: Sequence[SkippedSkill]) -> list[SkippedSkill]:
    out: list[SkippedSkill] = []
    seen: set[tuple[str, str]] = set()
    for item in items:
        key = (str(item.skill_md), item.reason)
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def format_skill_report(discovery: SkillDiscovery, *, stage: str) -> str:
    """一行 stderr 摘要：注入多少（正文/按需）、跳过多少（按原因）。"""
    repo = [s for s in discovery.injected if s.source == "claude_dir"]
    body = sum(1 for s in repo if s.bodyInjected)
    on_demand = len(repo) - body
    reasons: dict[str, int] = {}
    for item in discovery.skipped:
        reasons[item.reason] = reasons.get(item.reason, 0) + 1
    skipped = (
        " skipped=" + ",".join(f"{k}×{v}" for k, v in sorted(reasons.items()))
        if reasons
        else " skipped=0"
    )
    return (
        f"[skills] {stage}: injected={len(discovery.injected)} "
        f"(repo_body={body} repo_on_demand={on_demand}){skipped}"
    )


def injected_skills_addon(
    skills: Sequence[InjectedSkill],
    *,
    agent: str,
    hard_limits: str,
) -> str:
    """生成 system-prompt 附录：overlay 正文优先，包内置仅作退路。

    overlay 分两类：``bodyInjected`` 的直接给正文；未注正文的（未声明 profiles 的
    仓内业务 skill）只给名称/描述/路径，并要求模型判断相关时自己 ``Read``。
    """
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
            lines.extend(_skill_excerpt(skill, include_body=skill.bodyInjected))
        on_demand = [s for s in overlay if not s.bodyInjected]
        if on_demand:
            lines.append(
                "\n### Repo skills listed without body (load on demand)\n"
                "Each skill above marked `on-demand` ships its full procedure in the "
                "SKILL.md at the given path. When the ticket touches what its "
                "description covers, Read that SKILL.md before deciding, then follow it. "
                "Do not skip it because only the description was listed."
            )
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
    mode = "" if include_body else " · on-demand" if skill.source != "package" else ""
    lines = [f"\n### {skill.name} ({skill.source}{mode}) — {skill.skill_md}"]
    if skill.description:
        lines.append(skill.description.strip())
    if include_body and skill.body.strip():
        lines.append(skill.body.strip())
    elif skill.source == "package":
        lines.append("When this skill matches, follow its SKILL.md procedure.")
    else:
        lines.append(
            "Body not inlined. Read the SKILL.md at the path above when this skill applies."
        )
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


def _scan_skills_in_dir(
    directory: Path,
    *,
    source: SkillSource,
    match_profiles: frozenset[str],
    repo_id: str = ".",
    allow_unprofiled: bool = True,
    on_demand_unprofiled: bool = False,
    disable_reason: str | None = None,
) -> tuple[list[InjectedSkill], list[SkippedSkill]]:
    """扫一个 skill 目录；返回（注入的，跳过的）。

    跳过的每一项都带原因：``profile_mismatch`` / ``strict_unprofiled`` /
    ``repo_skills_disabled`` / ``unreadable``。未声明 profiles 且允许注入时，
    ``on_demand_unprofiled`` 决定是注正文还是只列描述（按需 Read）。
    """
    if not directory.is_dir():
        return [], []
    out: list[InjectedSkill] = []
    skipped: list[SkippedSkill] = []
    try:
        children = list(directory.iterdir())
    except OSError:
        return [], []
    for child in sorted(children, key=lambda p: p.name.lower()):
        if child.is_file() and child.name == "SKILL.md":
            skill_md = child
        elif child.is_dir() and (child / "SKILL.md").exists():
            skill_md = child / "SKILL.md"
        else:
            continue
        skill = _load_skill(skill_md, source=source, repo_id=repo_id)
        if skill is None:
            skipped.append(
                SkippedSkill(
                    name=skill_md.parent.name if skill_md.name == "SKILL.md" else skill_md.stem,
                    skill_md=skill_md,
                    source=source,
                    repoId=repo_id or ".",
                    reason=SKIP_UNREADABLE,
                )
            )
            continue
        if disable_reason:
            skipped.append(_skip(skill, disable_reason))
            continue
        verdict = _classify(
            skill,
            match_profiles,
            allow_unprofiled=allow_unprofiled,
            on_demand_unprofiled=on_demand_unprofiled,
        )
        if verdict is None:
            out.append(skill)
            continue
        if verdict == "on_demand":
            out.append(
                InjectedSkill(
                    name=skill.name,
                    skill_md=skill.skill_md,
                    source=skill.source,
                    description=skill.description,
                    body=skill.body,
                    profiles=skill.profiles,
                    repoId=skill.repoId,
                    bodyInjected=False,
                )
            )
            continue
        skipped.append(_skip(skill, verdict))
    return out, skipped


def _skip(skill: InjectedSkill, reason: str) -> SkippedSkill:
    return SkippedSkill(
        name=skill.name,
        skill_md=skill.skill_md,
        source=skill.source,
        repoId=skill.repoId,
        reason=reason,
        profiles=skill.profiles,
    )


def _classify(
    skill: InjectedSkill,
    match_profiles: frozenset[str],
    *,
    allow_unprofiled: bool,
    on_demand_unprofiled: bool,
) -> Optional[str]:
    """返回 ``None``（注正文）/ ``"on_demand"``（只列描述）/ 跳过原因。"""
    profiles = set(skill.profiles)
    if profiles & match_profiles:
        return None
    if profiles:
        return SKIP_PROFILE_MISMATCH
    selected = _allowlisted_names()
    if skill.name in selected or f"{skill.repoId}:{skill.name}" in selected:
        return None
    if not allow_unprofiled:
        return SKIP_STRICT_UNPROFILED
    return "on_demand" if on_demand_unprofiled else None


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
        "bodyInjected": skill.bodyInjected,
    }


def skipped_manifest_entry(skill: SkippedSkill) -> dict:
    """被跳过的 skill 摘要：名称 + 路径 + 原因，一个都不能省。"""
    return {
        "name": skill.name,
        "source": skill.source,
        "repoId": skill.repoId,
        "path": str(skill.skill_md),
        "profiles": list(skill.profiles),
        "reason": skill.reason,
    }


def build_skill_manifest(
    *,
    injected: Sequence[InjectedSkill] = (),
    repair_skill: RepairSkill | None = None,
    skipped: Sequence[SkippedSkill] = (),
    stage: str,
) -> dict:
    """首跑/补查/续跑共用的生效清单（跳过项非空才写 ``skipped``）。"""
    entries = [skill_manifest_entry(skill) for skill in injected]
    if repair_skill is not None:
        entries.insert(0, skill_manifest_entry(repair_skill))
    manifest = {
        "stage": stage,
        "skills": entries,
        "names": [entry["name"] for entry in entries],
    }
    if skipped:
        manifest["skipped"] = [skipped_manifest_entry(skill) for skill in skipped]
    return manifest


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


_FORBID_L1_RE = re.compile(r"(?i)(?:force[_-]?l2|forbid[_-]?l1|禁止\s*(?:走\s*)?L1)")
_MUST_INVESTIGATE_RE = re.compile(r"(?i)(?:require[_-]?investigation|must[_-]?investigate|must\s+investigate|必须(?:先)?调查)")
_NEGATION_RE = re.compile(
    r"(?i)(?:\bnot\b|\bnever\b|\bno\b|don't|doesn't|\bexample\b|e\.g\.|例如|示例|比如|不要|无需|不需要|不必|不用|并非|不是)"
)
_CHECK_LINE_RE = re.compile(r"(?im)^\s*(?:[-*]\s*)?(?:required_check|check_command|检查命令)\s*[:=]\s*(.+)$")


def skill_applies_to_repos(skill: InjectedSkill, repos: Sequence[str] | None) -> bool:
    """工作区级 Skill（repoId ``.``）对所有票适用；仓内 Skill 只适用于该仓的票。"""
    repo_id = (skill.repoId or ".").strip("/") or "."
    if repo_id == ".":
        return True
    wanted = {(str(r).strip("/") or ".") for r in (repos or ())}
    return repo_id in wanted


def parse_skill_route_constraints(
    skills: Sequence[InjectedSkill], *, repos: Sequence[str] | None = None,
) -> dict:
    """从 overlay Skill 抽出影响分级的硬约束（缺省空）。

    结构字段优先：frontmatter ``forbid_l1`` / ``must_investigate`` /
    ``required_checks``。正文只认指令行：围栏代码块、否定句与示例句一律忽略。
    给了 ``repos`` 时只取适用于这些物理仓的 Skill。``repos`` 为空（归属未定）时，
    仓内 Skill 不算适用、其检查不借用，但写进 ``pending_owner`` 待确认；其中有
    硬约束的，归属未定前不许直交（``skill_force_l2``）。
    """
    forbid_l1 = False
    must_investigate = False
    pending_hard = False
    required_checks: list[str] = []
    applied: list[str] = []
    pending: list[str] = []
    owner_unknown = repos is not None and not any(str(r).strip() for r in repos)
    for skill in skills:
        if skill.source == "package":
            continue
        rules = _skill_rules(skill)
        if repos is not None and not skill_applies_to_repos(skill, repos):
            if owner_unknown and (rules["forbid_l1"] or rules["must_investigate"] or rules["checks"]):
                pending.append(skill.name)
                pending_hard = pending_hard or rules["forbid_l1"] or rules["must_investigate"]
            continue
        forbid_l1 = forbid_l1 or rules["forbid_l1"]
        must_investigate = must_investigate or rules["must_investigate"]
        required_checks.extend(rules["checks"])
        if rules["forbid_l1"] or rules["must_investigate"] or rules["checks"]:
            applied.append(skill.name)
    return {
        "skill_force_l2": forbid_l1 or must_investigate or pending_hard,
        "skill_must_investigate": must_investigate,
        "concrete_checks": tuple(dict.fromkeys(required_checks)),
        "applied": tuple(dict.fromkeys(applied)),
        "pending_owner": tuple(dict.fromkeys(pending)),
    }


def _skill_rules(skill: InjectedSkill) -> dict:
    forbid_l1 = must_investigate = False
    checks: list[str] = []
    fm, _ = _split_frontmatter(_read_skill_text(skill))
    if _frontmatter_bool(fm, "forbid_l1"):
        forbid_l1 = True
    if _frontmatter_bool(fm, "must_investigate"):
        must_investigate = True
    checks.extend(_frontmatter_list(fm, "required_checks"))
    for line in _directive_lines(f"{skill.description}\n{skill.body}"):
        if _MUST_INVESTIGATE_RE.search(line):
            must_investigate = True
        elif _FORBID_L1_RE.search(line):
            forbid_l1 = True
    for match in _CHECK_LINE_RE.finditer(_strip_fences(skill.body)):
        value = match.group(1).strip().strip("`\"'")
        if value:
            checks.append(value)
    return {"forbid_l1": forbid_l1, "must_investigate": must_investigate, "checks": checks}


def _read_skill_text(skill: InjectedSkill) -> str:
    try:
        return skill.skill_md.read_text(encoding="utf-8")
    except OSError:
        return ""


def _strip_fences(text: str) -> str:
    return re.sub(r"(?s)```.*?```|~~~.*?~~~", "", text)


def _directive_lines(text: str) -> list[str]:
    lines = []
    for line in _strip_fences(text).splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(">"):
            continue
        if _NEGATION_RE.search(stripped):
            continue
        lines.append(stripped)
    return lines


def _frontmatter_bool(fm: str, key: str) -> bool:
    value = _frontmatter_scalar(fm, key) or _frontmatter_scalar(fm, f"  {key}")
    return value.strip().lower() in {"true", "yes", "1", "on"}


def _frontmatter_list(fm: str, key: str) -> list[str]:
    out: list[str] = []
    lines = fm.splitlines()
    for index, line in enumerate(lines):
        m = re.match(rf"^(\s*){re.escape(key)}:\s*(.*)$", line)
        if not m:
            continue
        rest = m.group(2).strip()
        if rest:
            raw = rest.strip("[]")
            out.extend(p.strip().strip("\"'") for p in raw.split(",") if p.strip().strip("\"'"))
            continue
        indent = len(m.group(1))
        for nxt in lines[index + 1:]:
            item = re.match(r"^(\s+)-\s+(\S.*)$", nxt)
            if not item or len(item.group(1)) <= indent:
                break
            out.append(item.group(2).strip().strip("\"'"))
    return out
