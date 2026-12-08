# 自适应修复 · 批次 1 执行记录

日期：2026-12-08  
分支：`review/adaptive-repair`  
范围：修订计划改动 1～3（R01、R15、R04、R02、R03）

## 结论

| 改动 | 本地 | 真仓 | 说明 |
|---|---|---|---|
| 1 统一候选及版本 | 通过 | 待 G0 | 正式链路用真实 localize 候选，不再手改 source |
| 2 隔离旁观动作 | 通过 | 待 G0 | off/shadow 调查集合一致；拟议等级只进 progress |
| 3 统一交付资格 | 通过 | 待 G0 | 不可读反馈停交付；重建展示当前资格 |

**G0**：未执行（真仓样本与对照暂留空）。不得据此压缩轮次或签收批次 1 工程节点。

## 主要落点

- `contracts/bugfix_contracts/code_knowledge.py`：`MatchSource` 含 `localize`；候选可选片段/行号
- `contracts/bugfix_contracts/routing.py`：`stamp_reader_version` 扫描 tickets / defectCodeMatches
- `contracts/bugfix_contracts/analysis_report.py`：报告级 `ticketEligibility`
- `platform/.../localize.py`：`to_match_candidate`、`handoff_fields_from_evidence`
- `platform/.../investigation.py`：交接共用转换；scopes → searchedScopes；尊重 needs_agent2
- `platform/.../workflow/graph.py`：仅 adaptive 注入执行 routes；shadow 不写匹配 routeDecision
- `platform/.../analyst/eligibility.py`：反馈 absent/readable/indeterminate；绑定 attempt/patch
- `platform/.../analyst/report_store.py` / `report.py` / `run.py`：盖章、重建资格、Markdown 展示

## 回归命令与结果

```text
py -3.12 -m pytest -q ^
  tests/platform/test_localize.py ^
  tests/platform/test_routing_wiring.py ^
  tests/platform/test_eligibility.py ^
  tests/contracts/test_reader_version_gate.py ^
  tests/platform/test_legacy_artifact_compatibility.py
```

结果：77 passed（另有相关平台子集通过）。未跑全量、未跑真实仓。

## 跳过 / 待办

- [ ] G0：三类各 2 票冻结对照（不改码）
- 批次 2 起：改动 4～7；动预算前须有 G0 冻结或明确标注「预算未定稿」
