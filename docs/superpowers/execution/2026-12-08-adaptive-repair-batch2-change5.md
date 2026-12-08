# 自适应修复 · 批次 2 · 改动 5 执行记录

日期：2026-12-08  
分支：`review/adaptive-repair`  
范围：改动 5（原 05、12，S2/S5 解析层）— 先局部解析再严格交接

## 结论

| 项 | 本地 | 真仓 | 说明 |
|---|---|---|---|
| 改动 5 公共提取 / 多信封 / 尾部局部 | 通过 | 待 G1 | `extract_json_objects` + `recover_partial_object`；S5 多票信封合并 |
| Agent2 领域校验 | 沿用 + 合并入口 | 待 G1 | `normalize_group_matches` 仍逐票隔离；入口改为合并全部业务信封 |
| Agent3 领域校验 | 通过 | 待 G1 | 重复 claimId / 悬空问题 / 坏候选本地隔离，不整票作废 |

**G0 / G1**：未执行。跨段字段级合并（S2 后段覆盖）留给改动 6。

## 主要落点

- `platform/.../sdk/parse.py`：共享提取、`ExtractedObject`、尾部顶层字段抢救；截断对象不再误剥嵌套块
- `platform/.../sdk/match_payload.py`：`find_business_envelopes` / `merge_business_envelopes`；`find_business_envelope` 多段时合并
- `platform/.../sdk/analyze.py`：`parse_analyze_payload` 局部优先分析信封；`_normalize_payload` 逐字段隔离
- `tests/platform/test_parse_extract.py`：S5 / T04 风格回归

## 回归命令与结果

```text
py -3.12 -m pytest -q ^
  tests/platform/test_parse_extract.py ^
  tests/platform/test_sdk_match_normalization.py ^
  tests/platform/test_analyze_sdk.py ^
  tests/platform/test_turn_budget_shared.py ^
  tests/platform/test_cartography_sdk.py
```

结果：130 passed。未跑全量、未跑真实 SDK。

## 跳过 / 待办

- [ ] 改动 6：多段字段合并（S2）、最多一次修整
- [ ] 改动 7：有效成果进入下游
- [ ] G1：真实触顶 / 截断样例
