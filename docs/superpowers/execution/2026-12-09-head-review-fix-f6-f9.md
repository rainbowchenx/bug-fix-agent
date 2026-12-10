# HEAD 审核修复：F6～F9（Skill 接线与分级）

> 本文保留当次版本的结论。当前修复状态见[逐项复验](2026-12-10-adaptive-repair-recheck.md)和[实施计划](../plans/2026-12-06-adaptive-repair-plan.md)。

依据：`2026-12-09-adaptive-repair-head-review.md`。接在 F1～F5（`d02b50b`）之后。策略版本升到 `adaptive-route/1.2`，默认 `off` 不变。

## 改了什么

| 发现 | 修复 | 位置 |
|---|---|---|
| F6 显式 Skill 目录丢失 | `SharedBaseline.extra_skill_dirs` 保存 CLI/HTTP 指定的目录，分级重新发现时直接用 | `agents/cartographer/shared.py`、`workflow/routing.py` |
| F6 正则误抓示例/否定 | 结构字段优先：frontmatter `forbid_l1` / `must_investigate` / `required_checks`；正文只认指令行，围栏代码块、引用行、否定句、示例句忽略 | `sdk/skill_inject.py` `parse_skill_route_constraints` |
| F6 跨仓串用规则 | 约束改为逐票取：工作区级 Skill 对所有票适用，仓内 Skill 只作用于候选所在仓；适用的 Skill 名与约束写进 `probe_evidence.evidence[*].skillConstraints` | 同上，`skill_applies_to_repos` |
| F7 要求调查仍直交 | 拆成两种约束：`forbid_l1` 只抬最低等级（`skill_forbids_l1`）；`must_investigate` 置 `needs_agent2=True`（`skill_requires_investigation`），fixed/cluster 下都实际进 SDK 组 | `agents/analyst/adaptive_route.py` |
| F8 L1 条件近乎恒真 | 不再用已定位文件名自动拼 `entry-verify`；只认显式检查或票面"步骤 + 预期"；L1 还要求归属已知（候选落在工作区外壳记 `owner_unknown`）、候选落在已知模块内（否则 `shared_scope_unknown`） | 同上 |
| F8 路径与仓证据混用 | 路径、物理仓、强证据仓来自同一组逐票候选（有定位命中用命中，否则用软匹配） | `route_from_knowledge` |
| F8 软噪声升 L3 | 跨仓 L3 只认两侧都有代码级证据，或多仓同时伴随协议/跨界信号；一侧强命中加异仓软候选留 L2 补查 | `_confirmed_cross_boundary` |
| F8 同签名口径不一 | 先定位全批，再在定位集合上一次算同签名（`shared_signatures_from_localizations`），不按软匹配、不逐票重扫；证据里保留 `alternatives` | `workflow/routing.py` |
| F9 分级前同步建图 | 分级前的共享基线只认已就绪索引（`init_codegraph=False`）；全部直交时不做冷初始化，确有票进调查才 `ensure_codegraph`，冷启动耗时记在 `timings.codegraphColdStart` | `workflow/graph.py` `_ensure_codegraph_for_investigation` |

## 验证

- 新增反例：`test_adaptive_route.py`（Skill 硬调查、L1 缺检查/缺模块/外壳归属、定位集合同签名、同名异仓与单侧强证据、冷建图延后）；`test_batch3_skill_repo_route.py`（示例/否定/代码块不算约束、两仓相反规则、显式目录进首次分级）；`test_localize.py`（fixed/cluster 都把硬调查票送进 SDK 组）。
- 旧测试按旧放宽条件写的 L1 正例补齐了模块与复现步骤，旧 `skill_force_l2` 断言改为 `skill_forbids_l1`。
- `py -3.12 -m pytest -q`：1236 passed，6 skipped。

## 未做

- G2 按 1.2 重跑（真实仓 + 真实 CodeGraph + SDK）：需要真实环境，留空待验。L1 命中率可能下降，按审核要求不为命中率放松门槛。
- F9 中 Agent-3（`analyst/run.py`、`attempt.py`）在活动目录再次 `ensure_codegraph` 的跨阶段复用、projectPath 记账未改。
