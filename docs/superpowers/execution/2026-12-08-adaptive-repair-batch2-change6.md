# 自适应修复 · 批次 2 · 改动 6 执行记录

日期：2026-12-08  
分支：`review/adaptive-repair`  
范围：改动 6（原 09、10、12、17，S2/S3/S5）— 证据汇总与最多一次修整

## 结论

| 项 | 本地 | 真仓 | 说明 |
|---|---|---|---|
| 多段合并（S2） | 通过 | 待 G1 | `merge_analysis_fragments`：ruledOut/openQuestions/claims 并集，空值不覆盖 |
| 本地补齐格式缺口 | 通过 | 待 G1 | 缺 claims 等可本地生成时不发模型 |
| salvage + format repair 合一 | 通过 | 待 G1 | 每个原始分析最多一次 `analysis closing` |

## 主要落点

- `platform/.../sdk/analyze.py`：`merge_analysis_fragments`、`missing_analysis_quality_fields`；`_parse_session_json` 合并全部片段；finish 用并集而非 dict.update；closing 单次收尾
- `tests/platform/test_analysis_merge.py`：S2 风格回归

## 回归命令与结果

```text
py -3.12 -m pytest -q ^
  tests/platform/test_analysis_merge.py ^
  tests/platform/test_analyze_sdk.py ^
  tests/platform/test_parse_extract.py ^
  tests/platform/test_turn_budget_shared.py
```

结果：82 passed。未跑全量、未跑真实 SDK。

## 跳过 / 待办

- [ ] 改动 7：有效成果进入下游
- [ ] G1：真实触顶 / 格式不合格样例
