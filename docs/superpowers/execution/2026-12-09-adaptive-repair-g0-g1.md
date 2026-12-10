# G0 / G1 执行记录

> 本文保留当次版本的结论。当前修复状态见[逐项复验](2026-12-10-adaptive-repair-recheck.md)和[实施计划](../plans/2026-12-06-adaptive-repair-plan.md)。

日期：2026-12-09
分支：`review/adaptive-repair`（基于 `473f340`）
探针脚本：`evals/g1_probe.py`（本次新增）
节点：**G0（真仓冻结对照）+ G1（真实 SDK 小样）**，两者共用同一批运行

## 0. 跑之前先做的事

- **修掉拉取后 2 个失败**，全量恢复绿：`1176 passed, 4 skipped`。
  - `parse._scan_text_objects` 顶层扫描留空前缀，出处回落为 `objects[1]`（不再 `scan.objects[1]`）；
    围栏仍带 `fence[k]` 前缀。
  - `recover_analysis_fields` 不再无条件把 `supported` 降级：真伪交给 `bind_claims`
    对着本次证据判，悬空引用交给隔离路径判。降级逻辑原本连"正常返回的完整 payload"也一起降，
    导致合法 `supported` 结论被吞。
- **T00～T10 核对**（映射到实际测试文件，逐项实跑）：

| 项 | 覆盖文件 | 本地结果 | 真实 SDK |
|---|---|---|---|
| T00 基线 | `test_repair_baseline.py` | 绿 | — |
| T01 契约/预算 | `test_repair_contracts.py`、`test_analyze_sdk.py`、`test_turn_budget_shared.py` | 绿 | ✅ 本次 G1 见证触顶与扣量 |
| T02 输入保真 | `test_repair_provenance.py`、`test_repair_context.py`、`test_turn_budget_shared.py` | 绿 | ✅ 同上 |
| T03 工作副本 | `test_repair_workspace.py` | 绿 | — |
| T04 证据门槛 | `test_parse_extract.py`、`test_repair_evidence.py` | 绿 | ✅ 真实格式修复（见 §2） |
| T05 补丁 | `test_repair_patch.py` | 绿 | G3 再验 |
| T06 检查 | `test_repair_checks.py` | 绿 | G3 再验 |
| T07 循环 | `test_repair_loop.py` | 绿 | G3 再验 |
| T08 Agent-2 覆盖 | `test_cartography_coverage.py` | 绿 | ✅ 本次两仓真跑 |
| T09 Skill | `test_repair_skills.py` | 绿 | G2 再验 |
| T10 报告/持久化 | `test_convergence_metrics.py`、`test_repair_report_store.py` | 绿 | ✅ 产物齐全 |

T01～T10 合计 `140 passed`。**未覆盖项**：T05/T06/T07/T09 的真实改码与 Skill 影响属 G2/G3，本轮标「未验」，不计入通过。

## 1. 运行条件（可复现）

| 项 | 值 |
|---|---|
| 平台提交 | `473f340` + 本次两处修复（见 §0，本记录提交前的工作树） |
| 模型 | `EB-DeepSeek-Flash`（`~/.claude/settings.json` 的 `ANTHROPIC_MODEL`） |
| SDK | `claude_agent_sdk 0.2.182` |
| CodeGraph | `BUGFIX_CODEGRAPH=0`（避免在业务仓留索引） |
| 模式 | `cartography=sdk`、`analyze=sdk`、`routing=off`（shadow 冒烟单列） |
| 改码 | **全程只读**，`--apply-fix` 未开 |
| 选票 | 每次 `--ticket-ids` 单票 |
| 输出 | 每次独立目录 `_baseline_runs/g1-<仓>-<标签>-<时间戳>/` |

仓与子模块 SHA（运行前）：

- hct：父仓 `hct` 工作树仅一个实际仓 `69687eec2`（`dev-v7.0.0`，干净）
- led：外层非 Git，两个实际仓 `calibrationtool@ab8dddbfd`、`calibration-subsystem@bd103d619`；
  两者 `git status` 仅 12-07 遗留的 `?? .codegraph/`（本次运行未新增）

**transport 未参与**（冻结清单里 `releasedAt` 非空，探针脚本直接拒绝）。

## 2. G1 结果

| 场景 | 票 | 耗时 | Agent-2 | Agent-3 发放/num_turns/扣量/调用 | closing | 结果 |
|---|---|---|---|---|---|---|
| hct（micro_frontend）正常预算 | BGCM2026091602416 | 293.3s | turns=33、reason=completed、$1.08、facts 6、候选 3 | 18 / 22 / 22 / 2 | 1 次（主调用触顶后） | plan_only、claims 6、候选 13 |
| hct 压低轮次（6/6） | BGCM2026091602514 | 145.1s | turns=5、**reason=max_turns**、dropped=bad_string_element:2/no_business_envelope:1、partial=True、facts 3 | 6 / 7 / 7 / 2 | 1 次 | needs_ticket_info、claims 5、候选 0 |
| led（electron_node）正常预算 | BGCM2026051104842 | 400.4s | turns=33 级、facts 7、候选 3 | 18 / 22 / 22 / 2 | 1 次 | plan_only、claims 6、候选 20 |
| led 压低轮次（6/6） | BGCM2026051102234 | 120.2s | facts 4、候选 3 | 6 / 8 / **7** / **1** | 0 次 | plan_only、claims 7、候选 6 |
| hct 同票 shadow 冒烟 | BGCM2026091602416 | 361.6s | 与正常预算一致 | 18 / 22 / 22 / 2 | 1 次 | plan_only、claims 7、候选 13 |

### 逐条对照清单

| 要求 | 观察 | 结论 |
|---|---|---|
| Agent2 低轮次下已返回字段进 knowledge | hct 6 轮：`partial=True`，`facts 3` 保留，仅候选为空 | ✅ |
| Agent3 格式不合格时本地恢复或最多一次 closing | 三次运行日志均为 `reason=max_turns; single closing salvage after unusable first response`，且**每次只一次 closing** | ✅ |
| 至少 1 次真实触顶 | 5 次运行 4 次 `reason=max_turns`（含 Agent2 与 Agent3） | ✅ |
| 至少 1 次格式不合格（真实或变异） | **真实**：hct 正常预算的 repository-map attempt 留下 `format-repair.json`（`before` 为空串 → 包成 fenced JSON 后被采用），另有 `dropped=bad_string_element:2` 记录。未使用变异样本 | ✅（真实，非模拟） |
| 中间成果在末次回答前可得 | hct 压低轮次在 Agent2 触顶时仍有 facts 3 → 交给 Agent3；Agent3 触顶仍产出 claims 5 | ✅（无需分票/轻量工具） |
| 完整票不因保全逻辑多打一轮无条件收尾 | led 压低轮次 `calls=1`（只主调用）；其余 `calls=2` 均因首次响应不可用才收尾 | ✅ |
| 正常 vs 压低轮次各记发放/num_turns/扣量/closing | 见上表两列 | ✅ |
| 可回放样本（命令、模型/SDK、产物路径） | 每次运行落盘 `response.json`、`parse-candidates.json`、`format-repair.json`、`transcript.jsonl` 与 `g1-record.json` | ✅（离线重放本轮未执行，原始件齐备） |
| shadow 与 off 请求集合/业务动作等价 | 同票同预算：num_turns 22、发放 18/24、扣量 22、调用 2、候选 13 全同；仅 claims 6 vs 7（模型随机） | ✅ |

**G1 结论：通过。** 按计划，通过后才可固定预算/输出方式并进入压缩 L1；批次 3 可以开工。

## 3. G0 结果（冻结对照，与 G1 共用运行）

| profile | 票数 | 已见有效项 | 丢失位置 | 调用次数 | 耗时 |
|---|---|---|---|---|---|
| micro_frontend（hct） | 2 | 正常：facts 6 / 候选 3；低轮次：facts 3 / 候选 0 | 低轮次下候选与部分事实未产出（`dropped=bad_string_element:2/no_business_envelope:1`） | 2（含 1 次 closing） | 293s / 145s |
| electron_node（led） | 2 | 正常：facts 7 / 候选 3；低轮次：facts 4 / 候选 3 | 低轮次下事实少 3 条 | 2 / 1 | 400s / 120s |
| device_web | 0 | — | — | — | — |

**device_web 缺口**：transport 已放出且按指示不使用，暂无同型替代仓。登记为待补，
不参与本次 G0 结论。

**仓型核对**：led 用 `electron_node` 跑出的 architecture 明确给出
main / preload / renderer / ipc-domain / ipc-registry / external-node / driver-asset / node-service，
与"非 Git 外层 + 两个实际仓"的实际形态一致；此前把它当 `device_web` 的跑法不再作为 Electron 证据。

**off / shadow 冒烟**：同票同输入，请求集合（num_turns、调用次数、发放/扣量）与业务动作
（outcome=plan_only、候选 13）完全一致 → 批次 1 的"旁观不改执行"承诺成立。

## 4. 本轮发现的问题（进入后续改动）

| 级别 | 问题 | 影响 | 建议 |
|---|---|---|---|
| P1 | **预算环境变量双轨**：`BUGFIX_ANALYZE_MAX_TURNS` 只压主调用，票面 `ticketLimit` 仍由 `BUGFIX_AGENT3_MAX_TURNS` 决定，于是压低轮次时报告里 `offered=24` 而实际只发 6 | 报告口径与真实发放不一致，验收时容易误读"没压住" | 在改动 9 前统一口径：记录"实际发放"与"票面上限+来源"两列，别让 ticketLimit 冒充发放 |
| P2 | 离线重放未执行 | 无法复核"同响应下解析是否稳定" | 原始件已齐备，可用同一批 `response.json` 补一次离线重放 |

## 5. 受影响任务与放行判断

- 批次 2（改动 4～7）：**本地全绿 + G1 通过** → 可签收，预算与输出方式按现状固定。
- 批次 3（改动 8～10）：**可以开工**；开工前先把 §4 的 P1 口径问题在改动 9 里一并解决。
- G2 及以后的真实改码：**未开始**，按计划需改动 10 完成后触发；本次运行全程只读，未触碰业务仓文件。
- 未把刻意压低轮次的样本计入业务成功率（本记录只作工程证据）。

## 6. 证据路径

```text
_baseline_runs/g1-hct-normal-20261209-093932/      # hct 正常预算
_baseline_runs/g1-hct-low-budget-20261209-094440/  # hct 压低轮次（Agent2 真实触顶）
_baseline_runs/g1-hct-shadow-20261209-095645/      # hct 同票 shadow 冒烟
_baseline_runs/g1-led-normal-20261209-094735/      # led Electron 型正常预算
_baseline_runs/g1-led-low-budget-20261209-095440/  # led 压低轮次（calls=1）
```

每个目录内：`g1-record.json`（条件与指标）、`cli.log`、`code-knowledge.json`、
`analysis-report.json`、`agent2/**/response.json`、`agent2/**/format-repair.json`。

**归档（随仓库，可复核）**：`docs/baseline-runs/20261209-g0-g1-evidence.zip`
（78 个文件 / 275 KB）——只收条件记录、日志、产物与原始响应/解析候选/格式修复件，
不含 `transcript.jsonl` 等大件。解压即为上面五个运行目录的同名结构。
