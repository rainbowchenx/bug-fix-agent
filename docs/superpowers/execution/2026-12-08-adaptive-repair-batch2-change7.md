# 自适应修复 · 批次 2 · 改动 7 执行记录

日期：2026-12-08  
分支：`review/adaptive-repair`  
范围：改动 7（原 05、10、19、29，S6）— 有效成果进入下一步

## 结论

| 项 | 本地 | 真仓 | 说明 |
|---|---|---|---|
| 改动 7 降级保留程序字段 | 通过 | 待 G1 | S6：confidence 非法仍保留 decisionLedger / sdkTurnBudget / followupRequest |
| 可读部分结果 | 通过 | 待 G1 | openQuestions 含 known / unknown / next |
| 续跑可取回 | 通过 | 待 G1 | `AnalysisSnapshotRef` 携带预算、账本、followup、字符串问题笔记 |
| 编辑报告收尾 | 沿用既有 | 待 G1 | fix 路径已有只输出收尾，不重改码 |

**G0 / G1**：未执行。批次 2 改动 4～7 本地齐套，正式签收仍待 G1。

## 主要落点

- `platform/.../analyst/attempt.py`：`_coerce_ticket_entry` 保留 `_PROGRAM_TICKET_FIELDS`，生成部分结果说明
- `contracts/.../repair.py`：`AnalysisSnapshotRef` 可选程序上下文字段
- `platform/.../analyst/continuation.py`：续跑 analysisRef 带出预算与笔记
- `tests/platform/test_coerce_program_fields.py`：S6 回归

## 回归命令与结果

```text
py -3.12 -m pytest -q ^
  tests/platform/test_coerce_program_fields.py ^
  tests/platform/test_analyze_sdk.py ^
  tests/platform/test_effective_state.py ^
  tests/platform/test_resume_batch.py
```

结果：通过。未跑全量、未跑真实 SDK。

## 跳过 / 待办

- [ ] G0：真仓对照（暂留空）
- [ ] G1：真实 SDK 触顶 / 格式不合格样例
