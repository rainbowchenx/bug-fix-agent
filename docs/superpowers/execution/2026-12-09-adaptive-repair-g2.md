# G2 执行记录（真仓分级核查）

> 本文保留当次版本的结论。当前修复状态见[逐项复验](2026-12-10-adaptive-repair-recheck.md)和[实施计划](../plans/2026-12-06-adaptive-repair-plan.md)。

日期：2026-12-09
分支：`review/adaptive-repair@63c8b06`（拉取批次 3 后）
探针：`evals/g1_probe.py --codegraph on`
节点：**G2**（改动 10 之后、固定路由/跳过调查之前）

## 0. 样本与条件

| 类型 | 仓 | 票（局部 / 竞争入口 / 跨边界） |
|---|---|---|
| micro_frontend | `hct/hct`（父仓 `69687eec2`） | BGCM2026091602416 / BGCM2026091602681 / BGCM2026091706048 |
| electron_node | `led`（`calibrationtool@ab8dddbfd` + `calibration-subsystem@bd103d619`） | BGCM2026051201340 / BGCM2026051102234 / BGCM2026051202648 |
| device_web | **独立 worktree 副本** `_g2-device-web`@`92ed6fc0c`（transport 缺陷时代代码，子模块已对齐） | BGCM2026103010836 / BGCM2026103011369 / BGCM2026103010876 |

- 真实 CodeGraph：`codegraph 1.6.2`，`BUGFIX_CODEGRAPH=1`；每次运行 Agent-2 实际调用
  `mcp__codegraph__codegraph_explore` 10～25 次，索引确实在用。
- 真实 SDK：`EB-DeepSeek-Flash` + `claude_agent_sdk 0.2.182`。
- **全程只读**：未开 `--apply-fix`，业务仓源码未改（`git status` 干净）。真实索引会在命中
  仓里生成 `.codegraph/`（忽略文件，冻结政策允许）：本次 hct 新建 300MB、led 两个仓各自
  更新 12MB 级索引；需要时可直接删除，删后下次运行会重建。
- 每票独立输出目录，15 次运行全部 `exitCode=0`。

## 1. 派发对照（off / shadow / adaptive，同票同输入）

| 仓 | 票 | off | shadow | adaptive | 派发是否等价 |
|---|---|---|---|---|---|
| device_web | 0836 | turns 22 / 22 / 2 调用 | 22 / 22 / 2 | 22 / 22 / 2 | ✅ 完全一致 |
| hct | 02416 | 25 / 19 / 1 | 19 / 19 / 1 | 22 / 22 / 2 | ✅ 模式层一致（见注） |
| led | 1201340 | 22 / 22 / 2 | 32 / 19 / 1 | 22 / 22 / 2 | ✅ 模式层一致（见注） |

（列值 = `analysisUsage.turns` / 账本 charged / SDK 调用次数）

**注**：`calls` 的差异来自"首次响应是否可用"（不可用才会多发一次 closing），属模型侧
不确定性，不是调度差异。三种模式的分级结论都是 `L2`、`delegated=[]`，**没有任何票被
跳过调查**，所以 off 与 shadow/adaptive 的实际派发集合相同。这一点与批次 1 的承诺一致。

## 2. 人工复核（9 票，adaptive）

| 类型 | 票 | 分级 | 候选 | 物理仓 | 根因落点（目标文件） | 最小范围判定 |
|---|---|---|---|---|---|---|
| device_web | 0836 | L2 | 3 | `.`（单仓） | `src/RapidConfig/view/index/index.vue` 单文件 | 合理 |
| device_web | 1369 | L2 | 1 | `.` | `securityCertificate.vue` + `validate.js` + 3 个 i18n | 合理（含文案） |
| device_web | 0876 | L2 | 2 | `.` | `securityCertificate.vue` | 合理 |
| hct | 02416 | L2 | 2 | `hct`（单子应用 HCBVideo） | `TimelineHeader.vue` + `FocusTimeBar.vue` | 合理，与历史定位一致 |
| hct | 02681 | L2 | 3 | `hct` | `LegendBar.vue` + `EventDetailModal.vue` | 合理 |
| hct | 1706048 | L2 | 3 | `hct` | FocusView 4 个文件 | 合理（同一子应用内多模块） |
| led | 1201340 | L2 | 3 | `calibrationtool` | `CameraAdjust.vue` + 2 个 i18n | 合理 |
| led | 02234 | L2 | 2 | `calibrationtool` | `projectDetail.json` 单文件 | 合理 |
| led | 1202648 | L2 | 2 | `calibrationtool` | `CameraAdjust.vue` + store + i18n | 合理（数据来自 node 服务，但改点在渲染侧） |

**物理仓没有串仓**：led 9 票里所有候选都只在 `calibrationtool`，没有误落到
`calibration-subsystem`；hct 全部在 `hct` 一个子应用内；device_web 副本单仓。

**跨边界票的真实情况**：三张"跨边界"候选票（0836/1706048/1202648）经复核，改动点都在
**同一个进程边界内**（renderer / 子应用），数据来源跨边界但改动不跨 —— 判 L2 是对的。

## 3. 结论

### 通过的部分

1. **分级与证据一致**：15 次真跑全部 L2，人工复核 9 票的最小合理范围确实落在单一进程
   边界内 → 没有"该 L3 却判 L2"的漏判，也没有"危险误入 L1"（本轮 L1 从未触发）。
2. **索引没有被无理由弃用**：Agent-2 每次 10～25 次 `codegraph_explore`，`codeGraphCalls`
   在报告里可查。
3. **off / shadow 派发等价**，旁观不改执行。

### 不能签收的部分（阻塞"固定路由 / 跳过调查"）

- **L1 与 L3 在真仓一次都没被有效见证**。L1 没触发是因为每票都有 2～3 个候选（不满足"单一
  归属 + 具体检查"）；L3 历史上确有过真仓标签，但无真执行、且 3 张经复核**全部是假阳性**
  （见 §9）。因此"L1 直交零模型调用"与"L3 多仓联合调查"目前只有单测与构造票证据，
  **不足以固定分级规则或开放跳过调查**。
- 若要真验 L1/L3，需要另取票：真正单文件单入口且带可执行检查的票（L1），以及
  真跨 main/preload/renderer 或宿主↔子仓的票（L3）。这两类在现有冻结样本里没有。

## 4. 本轮发现的问题

| 级别 | 问题 | 证据 | 建议落点 |
|---|---|---|---|
| **P0** | **仓内业务 Skill 全部没被载入，且无提示** | device_web 副本有 18 个 `.claude/skills`，`discover_injected_skills` 只返回 7 个 package skill；`skill-manifest.json` 也只列这 7 个，日志无告警。根因：`.claude/skills` 走 `allow_unprofiled=False`，而仓内 skill 的 frontmatter 只写 name/description/version/author，没有 `profiles` → 全被过滤 | 改动 8 收尾：仓内 Skill 未声明 profiles 时应"默认可用 + 记录来源"，或至少在 manifest/日志里显式报"仓内 18 个未匹配 profile"。这正是计划要防的"必要 Skill 静默缺失" |
| P1 | **`max_turns` 不是硬上限，账本会低估成本** | device_web 1369：单次 analysis `offered=18`、`reported=31`、`charged=19`；led shadow 同票 `reported=32`。真实跑了 31～32 轮，账本只记 19 | 预算口径：`reported` 与 `charged` 分列展示，并在超额时打 `overrun` 标记；不要把 charged 当实际消耗做成本对照 |
| P2 | 模型非确定性很大 | 同票同模式：候选数 16 / 5 / 15，facts 10 / 5 / 8 | G2 类判定必须以"派发、证据、最小范围"为准，禁止用产出规模做通过标准 |

## 5. 放行判断

- **G2 判定：部分通过（L2 路径）**。可以继续做"仓根 / Skill / 反馈"这类本地实现，但
  **不得固定分级规则、不得开放"跳过调查"**，批次 4 的受控编辑（G3）也应等 P0 修完
  再开，否则编辑阶段会带着"业务 Skill 静默缺失"跑。
- `device_web` 类证据来自独立 worktree 副本（`92ed6fc0c`），已登记仓型与 SHA；transport
  用户工作仓未被使用，副本验证后已删除（重建命令见 §6）。

## 6. 证据路径与复现

```text
_baseline_runs/g1-device_web-g2-dw-{off,shadow,adaptive,local,compete,noskill}-*/
_baseline_runs/g1-hct-g2-hct-{off,shadow,local,compete,cross}-*/
_baseline_runs/g1-led-g2-led-{off,shadow,local,compete,cross}-*/
归档：docs/baseline-runs/20261209-g2-evidence.zip（180 文件 / 836 KB）
```

重建 device_web 副本：

```bash
git -C E:/working_code_webfront/bug-fix-demo-project/transport worktree add --detach \
    E:/working_code_webfront/bug-fix-demo-project/_g2-device-web 92ed6fc0c
git -C .../_g2-device-web submodule update --init --recursive
```

## 7. P0 修复回执（2026-12-09，提交见 `fix(skills)`）

**问题**：仓内 `.claude/skills` 走 `allow_unprofiled=False`，而仓内 skill 的 frontmatter 只写
name/description/version/author（没有 `profiles`）→ 18 个业务 skill 全被过滤，manifest 只列 7 个
包内置 skill，日志无提示。

**修法**（`platform/bugfix_platform/sdk/skill_inject.py`）：

| 项 | 行为 |
|---|---|
| 默认策略 `BUGFIX_REPO_SKILLS=auto` | 未写 profiles 的仓内 skill **每个 stage 都可用**，但**正文按需载入**（prompt 只给名称/描述/路径 + 明确要求相关时 `Read`）；写了 profiles 且命中的照旧注正文 |
| `=strict` | 回到旧行为（未写 profiles 不注入），**但仍记账** |
| `=off` | 完全不发现仓内 skill（「有/无业务 Skill」对照实验的干净开关），**仍记账** |
| 记账 | `SkippedSkill(name/path/reason)` → manifest `skipped`（空即不写）+ 产物 `skillDiscovery` 逐条原因 + stderr `[skills] <stage>: injected=… (repo_body=… repo_on_demand=…) skipped=…` |
| 跳过原因 | `profile_mismatch` / `strict_unprofiled` / `repo_skills_disabled` / `unreadable`（原来「SKILL.md 不是普通文件」会悄悄 `continue`，现在也记账） |
| 正文预算 | 未写 profiles 的仓内 skill 一律 `bodyInjected=False`；`BUGFIX_SKILL_ALLOWLIST` 选中 = 明确要求注正文 |
| 分级 | `parse_skill_route_constraints` 读的是文件（不是 prompt），按需载入**不丢** `required_check` / `force_l2` 约束 |

**真仓验证（零成本 heuristic，独立 worktree `_p0-verify`@`92ed6fc0c`，用完已删）**：

```
[skills] cartography: injected=20 (repo_body=0 repo_on_demand=16) skipped=0
[skills] analyze:     injected=23 (repo_body=0 repo_on_demand=16) skipped=0
manifest: 注入 23 | 仓内 16 | 正文注入 0 | 按需 16
产物 skillDiscovery: 23 行，全部 selected，原因 "body on demand (Read SKILL.md when it applies)"
```

对比修复前：同一仓 18 个仓内 skill **一个都不可见**，manifest 只有 7 个包内置。

**回归**：`tests/platform/test_repo_skill_visibility.py`（17 条，先写失败样例再实现）；
全量 **1203 passed / 4 skipped（4 分 26 秒）**。

**已知取舍**：仓内业务 skill 现在也参与 `parse_skill_route_constraints`——正文里出现
`must investigate` / `禁止 L1` 之类措辞会让该仓所有票强制 L2。方向是保守的（宁可多调查），
且 `routeDecision.reasonCodes` 里能看到 `skill_requires_investigation`，不是暗箱。

## 8. P1 修复回执（预算 overrun 分列）

**问题**：`max_turns` 不是硬上限。G2 样例 `offered=18`、`reported=31`、`charged=19`；账本
只按 soft cap 扣量，成本对照若看 `used`/`charged` 会低估实际 SDK 消耗。

**修法**（不改扣量策略，只把口径说清楚）：

| 项 | 行为 |
|---|---|
| 单次调用 | `charge()` 写入 `overrun` / `overrunTurns`（`reported − (offered + CLI_OVERCOUNT)`，未知 reported 不标 overrun） |
| `describe()` | 增加 `totalReported` / `totalCharged` / `overrun` / `overrunTurns` / `reportedUnknownCalls`；保留 `used` 兼容 |
| Markdown 报告 | `sdkTurnBudget: offered=… reported=… charged=… overrun=…` |
| `evals/g1_probe.py` | 指标改用 `totalReported` 与 `totalCharged` 分列，不再把 `ticketLimit` 误标成 offered |

**验收**：`test_charge_records_five_different_measures`、`test_budget_describe_marks_reported_overrun`；
同票 `offered=18 reported=31` → `totalCharged=19`、`overrunTurns=12`。

## 8b. L1 证据质量修复指针

可达性诊断确认 L1 不可达主因是 R2（`consumer` 误当共享）与 R1（入口占候选 /
同签名噪声）。实现回执见
[L1/L3 可达性诊断 §8](2026-12-09-adaptive-repair-l1-l3-reachability.md#8-修复回执r2--r1)。
**仍不构成 G2 全量签收**：需真仓重测后再谈固定路由；L3 仍待真跨仓票。

## 9. L1 / L3 历史证据追溯（2026-12-09 补）

### 9.1 L1：只有两张「假 L1」，已被改动 10 堵住

| 出处 | 票 | 实况 |
|---|---|---|
| `_baseline_runs/three-repo-adaptive/transport`（12-08，heuristic） | BGCM2026103010967、BGCM2026103011603 | 判 L1（`entry_verified`/`single_owner`/`no_shared_consumer`/`low_cost_check_available`），但 Agent-2 自身 `investigationStatus=failed`、产物候选为空，最终 **outcome=unlocalized、analysisUsage=null（零模型）、无 `fastPath` 记录** —— 典型「危险误入 L1 且零产出」 |
| `_baseline_runs/mixed-l1-hct`、`mixed-l1-sched`（12-08） | `BGCM-SYNTH-L1-001` | **合成票**，不是真仓票 |

改动 10 之后，**所有真仓运行（含 G2 的 15 次真实 SDK + CodeGraph）的 `reasonCodes` 里再没出现过**
`entry_verified` / `single_owner` / `low_cost_check_available`（只有 `multiple_candidates` /
`shared_consumers_unknown_scope` / `needs_agent2_followup` / `entry_unknown`）。结论：**L1 目前
在真仓不可达**，不是「没样本」，是三个必要条件从未同时成立。

### 9.2 L3：真仓有过 3 张标签，经复核是假阳性

`_baseline_runs/live-adaptive/led` 等（12-08，heuristic，**cartographyProfile 误填 `device_web`**）
判出 3 张 L3（`cross_repo_evidence`）：BGCM2026051102234 / BGCM2026051305582 /
BGCM2026051400655。三张票的候选**完全相同**：

```
calibration-subsystem/src/controllers/LED/index.ts
calibration-subsystem/src/service/LED.ts
calibrationtool/web/src/views/boxManagement/scripts/recordData.ts
```

且 `status=search_draft`、`needsAgent2=None`、`followupRequest=false`、**`analysisUsage=null`（零模型）**
—— 从未真正执行过跨仓调查。

复核（2026-12-09，真实 SDK + CodeGraph，`electron_node`，两票各 319s / 499s）：

| 票 | 分级 | 目标文件 | 判定 |
|---|---|---|---|
| BGCM2026051102234 | L2 | `calibrationtool/web/src/i18n/zh_CN/projectDetail.json` | 单仓文案，L2 正确 |
| BGCM2026051305582 | L2 | `web/src/views/config/CameraAdjust.vue` + `PicturePreview.vue` + `electron/electron/controller/projectDetail/index.ts` + `common/type.ts` | 全部 `calibrationtool`；日志 0 次提到 `calibration-subsystem`；L2 正确 |
| BGCM2026051400655 | L2 | `web/src/views/config/EnvironmentPrep.vue` + `electron/controller/camera/index.ts` + `service/calibration/index.ts` + `controller/polling/cameraPolling.ts` | 全部 `calibrationtool`（USB 未连接提示与 `ResponseUtil.error` 把 HTTP 状态写死 400）；L2 正确 |

并且旧候选本身就是噪声：`calibration-subsystem/src/controllers/LED/index.ts` 是 **LED 屏列表**
接口（`getScreenList`），`grep -c -iE "camera|定位|标定|覆盖"` 结果为 **0**，与相机标定无关。

三票日志中出现 `calibration-subsystem` 的次数：0 / 0（前两票复核），说明 Agent-3 自己也没把
它当相关仓。

**结论：改动 10 让 led 的 L3 从 3 降到 0 不是漏判，而是去掉了 3 张同源假阳性。** 真跨仓证据
（`cross_repo_evidence`）要求「候选分布在**不同仓**且都站得住」，而不是关键词命中另一个仓的
同名概念。
