"""Declared execution capabilities, never inferred from a marketing model name."""
from pathlib import Path
from typing import Literal
import os
from pydantic import BaseModel, Field

class RuntimeProfile(BaseModel):
    modelId: str = ''
    contextWindow: int | None = None
    inputModalities: list[str] = Field(default_factory=lambda:['text'])
    capabilityStatus: Literal['declared','verified','unknown'] = 'unknown'
    smokeStatus: Literal['not_executed'] = 'not_executed'
    budgets: dict[str,str] = Field(default_factory=dict)

def runtime_profile() -> RuntimeProfile:
    from bugfix_platform.sdk.analyze import resolve_analyze_max_turns
    context=os.environ.get('BUGFIX_MODEL_CONTEXT_WINDOW')
    return RuntimeProfile(modelId=os.environ.get('ANTHROPIC_MODEL',''),
        contextWindow=int(context) if context else None,
        inputModalities=[x.strip() for x in os.environ.get('BUGFIX_MODEL_MODALITIES','text').split(',') if x.strip()],
        capabilityStatus='declared' if context or os.environ.get('BUGFIX_MODEL_MODALITIES') else 'unknown',
        budgets={**{k:v for k,v in os.environ.items() if k in {'BUGFIX_ANALYZE_MAX_TURNS','BUGFIX_CARTOGRAPHY_MAX_TURNS','BUGFIX_INVESTIGATION_MAX_GROUPS','BUGFIX_INVESTIGATION_TIMEOUT_SECONDS'}}, 'effectiveAnalyzeMaxTurns':str(resolve_analyze_max_turns()),'needsInfoMaxTurns':str(min(8,resolve_analyze_max_turns())), 'maxTokens':'SDK default; not explicitly configured'})

def skill_discovery(work_dir: str, repo_roots, selected, read_paths=(), *, profile="analyze"):
    """逐个仓内 skill 的账：选没选、读没读、为什么没选。

    G2 P0：不允许「仓内业务 skill 静默缺失」。这里把所有仓内 SKILL.md 都列出来，
    选中的说清是正文注入还是按需载入，没选中的说清原因（profile 不匹配 / strict
    过滤 / 仓内 skill 被关 / 读不出来 / 被高优先来源盖掉）。
    """
    from bugfix_platform.sdk.skill_inject import _load_skill, repo_skill_mode_from_env
    chosen={str(s.skill_md.resolve()) for s in selected}
    by_path={str(s.skill_md.resolve()): s for s in selected}
    mode=repo_skill_mode_from_env()
    results=[]
    seen=set()
    for rr in repo_roots or []:
        root=Path(work_dir)/rr.path/'.claude'/'skills'
        if not root.is_dir():
            continue
        candidates=[root/'SKILL.md', *sorted(root.glob('*/SKILL.md'))]
        for path in candidates:
            if not path.exists():
                continue
            seen.add(str(path.resolve()))
            selected_here=str(path.resolve()) in chosen
            parsed = _load_skill(path, source="claude_dir", repo_id=rr.path)
            if parsed is None:
                reason = "unreadable skill metadata"
            elif selected_here:
                skill = by_path[str(path.resolve())]
                reason = ("selected; body injected; application not independently verified"
                          if getattr(skill, "bodyInjected", True)
                          else "selected; body on demand (Read SKILL.md when it applies); "
                               "application not independently verified")
            elif mode == 'off':
                reason = f"repo skills disabled by BUGFIX_REPO_SKILLS=off"
            elif not parsed.profiles and mode == 'strict':
                reason = "missing profiles; BUGFIX_REPO_SKILLS=strict filtered it"
            elif parsed.profiles and not {profile, 'bugfix'}.intersection(parsed.profiles):
                reason = f"profiles {parsed.profiles} do not include {profile}/bugfix"
            else:
                reason = "overridden by higher priority skill"
            results.append({'repoId':rr.path,'path':str(path),'selected':selected_here,
                            'read':str(path.resolve()) in read_paths,'applied':False,
                            'reason':reason})
    for skill in selected:
        ref=str(skill.skill_md.resolve())
        if ref not in seen:
            reason = ("selected; body injected; application not independently verified"
                      if getattr(skill, "bodyInjected", True)
                      else "selected; body on demand (Read SKILL.md when it applies); "
                           "application not independently verified")
            results.append({'repoId':skill.repoId,'path':ref,'selected':True,'read':ref in read_paths,
                            'applied':False,'reason':reason})
    return results

def modality_error(message: str) -> bool:
    text=message.lower()
    return ('image' in text or '图像' in text) and any(x in text for x in ['not support','only supports text','unsupported','不支持'])
