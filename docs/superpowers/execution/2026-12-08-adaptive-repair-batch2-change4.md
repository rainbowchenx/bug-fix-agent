# 自适应修复 · 批次 2 · 改动 4 执行记录

日期：2026-12-08  
分支：`review/adaptive-repair`  
范围：改动 4（原 09、10、12，S3）— 收尾额度与提前交付提示

## 结论

| 项 | 本地 | 真仓 | 说明 |
|---|---|---|---|
| 改动 4 收尾额度 / options | 通过 | 待 G1 | `plan_main` / `plan_closing` 对齐设计表；analyze 走 grant；cartography 极小预算不再固定再发两轮 |
| 提前返回提示 | 已写入 | 待 G1 | Agent2/3 system prompt 要求按票短交付、触顶前先交引用与排除项 |
| 程序保留已观察工具证据 | 沿用既有 | 待 G1 | cartography `observed_paths` / analyze tools history；本改动未改合并语义（改动 5～6） |

**G0 / G1**：未执行（真仓与真实 SDK 触顶样例暂留空）。预算表已按设计落地，但正式缩短 L1 / 签收批次 2 前须完成 G1。

## 主要落点

- `platform/.../sdk/turn_budget.py`：`BudgetGrant`、`plan_main`（B−3 / closing_only）、`plan_closing`、`offer_grant`；`probe_offer` 走同一预留口径
- `platform/.../sdk/analyze.py`：`_make_options` 主调用 `plan_main`、只输出收尾 `plan_closing`；提示要求触顶前先交引用与排除项
- `platform/.../sdk/cartography.py`：`main_call_turns` / `salvage_turns_for` 极小上限；提示要求按票短交付
- `tests/platform/test_turn_budget_shared.py`：T01 / T02（含 Agent2 极小预算）
- `tests/platform/test_analyze_sdk.py` / `test_cartography_sdk.py`：期望改为 B−3

## 回归命令与结果

```text
py -3.12 -m pytest -q ^
  tests/platform/test_turn_budget_shared.py ^
  tests/platform/test_analyze_sdk.py ^
  tests/platform/test_cartography_sdk.py
```

结果：102 passed。未跑全量、未跑真实 SDK / 真仓。

## 跳过 / 待办

- [ ] G1：真实 SDK 触顶与格式不合格样例（决定是否分票 / 轻量发现工具）
- [ ] 改动 5～7：局部解析、证据汇总、有效成果下游
- 标注：本改动预算口径已定稿于代码；真仓 G0 仍空，未据此进一步压缩默认主请求
