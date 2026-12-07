# 2026-12-04 transport 10 票批次运行分析

本轮是首次跑通「10 票全流程 + 改码 + 批次 worktree」的 transport 仓。结论：**管线端到端完整、无丢票、无落盘失败；耗时 133.5 分钟里 81% 是模型在生成 token，29% 属于与模型无关的结构性浪费。**

- 业务仓：`E:\working_code_webfront\bug-fix-demo-project\transport`（单仓 Vue3 设备 Web，Options API）
- 票：`PJ01PM20260711040` 系统测试 10 条
- 产物：`transport/.bugfix-runs/20261204T094102Z-cca8`
- 入参要点：`cartography_profile=micro_frontend`、`apply_fix=true`、`project_integrations=true`、`agent3_max_turns=40`、`trace_mode=detailed`
- 模型：`EB-DeepSeek-Flash`（`contextWindow=900000`、`maxOutputTokens=32000`）
- 批次分支：`bugfix/batch-pj01pm20260711040-10tickets-20261204`（仅本地，未推送）

所有引用均可在 `logs/*.jsonl`（19 个 trace、35 MB）或产物中复核。

---

## 0. 一句话

10 票全部走完、6 票交付补丁、0 票因平台故障丢失；但改码状态词表不匹配让 3 票整会话重跑、预算预留算错让 2 票在 salvage 门口被掐死，合计 39 分钟 / $13.77 是纯浪费。

---

## 1. 运行账目

墙钟 **17:41:08 → 19:54:39 = 8011 s（133.5 min）**，25 个 SDK 会话，**$67.87**。

| 项 | 秒 | 分钟 | 占墙钟 |
|---|---|---|---|
| 模型生成（tool_result → 下一步动作） | 6521 | 108.7 | **81.4%** |
| 工具空转（tool_use → tool_result，去重叠） | 973 | 16.2 | 12.1% |
| 平台侧开销（worktree / collect / journal / 表单） | 849 | 14.2 | 10.6% |

> 会话内工具与生成有重叠，所以三项之和大于 100%。

按阶段（会话时长合计 7162 s）：

| 阶段 | 会话 | 分钟 | 轮次 | 成本 | 输出 token | 工具 | 思考字符 |
|---|---|---|---|---|---|---|---|
| Agent-2 调查 | 2 | 16.8 | 63 | $4.65 | 53,119 | 61 | 97,831 |
| Agent-3 分析 | 11 | **73.4** | 430 | $31.26 | 573,634 | 480 | **1,648,400** |
| Agent-3 改码 | 12 | 29.2 | 371 | $31.96 | 217,328 | 359 | 556,034 |
| **合计** | 25 | 119.4 | 864 | **$67.87** | 844,081 | 900 | 2,302,265 |

逐票：

| 票 | 结局 | 分析状态 | 分析轮 | 改码轮 | 改码会话 | 置信 | 补丁 |
|---|---|---|---|---|---|---|---|
| BGCM2026102908209 | plan_only | incomplete | 64 | — | 0 | medium | — |
| BGCM2026102909060 | patch_ready | completed | 48 | 73 | 1 | medium | 42.8 KB / 35 文件 |
| BGCM2026103010836 | patch_ready | completed | 50 | 45 | **3** | medium | 2.3 KB / 1 文件 |
| BGCM2026103010876 | patch_ready | completed | 53 | 9 | 1 | medium | 1.8 KB / 1 文件 |
| BGCM2026103010967 | **other_blocked** | incomplete | 39 | — | 0 | low | — |
| BGCM2026103011175 | patch_ready | completed | 42 | 53 | 1 | high | 22.5 KB / 36 文件 |
| BGCM2026103011369 | patch_ready | completed | 59 | 122 | **3** | high | 31.6 KB / 37 文件 |
| BGCM2026103011426 | **other_blocked** | incomplete | 39 | — | 0 | low | — |
| BGCM2026103011603 | patch_ready | completed | 27 | 69 | **3** | high | 5.4 KB / 4 文件 |
| BGJY2026103000059 | needs_ticket_info | incomplete | 9 | — | 0 | medium | — |

### 1.1 成本口径提醒

`ResultMessage.cost` / `modelUsage` 是**按会话累计**的，同一会话多次 `ResultMessage` 重复读会重复计。本轮按 `session_id` 去重取最后一条。

例如 `agent3-fix-BGCM2026103011369.jsonl` 里有 3 条 result（$7.065 / $7.744 / $1.820），前两条同属 session `f3711a14`，真实成本是 $7.744 + $1.820 = **$9.56**，不是 $16.63。

**这条口径与 `2026-12-04-hct-run-findings.md` §1 的 $37.70 一致（单会话单 result），但只要出现补救/重试就会算重。**

---

## 2. 完整性

### 2.1 平台侧：全部正常

- Agent-2 `investigationProgress.counts` = `{planned: 10, launched: 10, accepted: 10, pending: 0, complete: 10, partial: 0, failed: 0}`；2 组（8 + 2）逐票 `storageStatus: saved`。
- **hct 那轮的两个平台 bug 本轮均未复现**：无 `WinError 5`（`c208fc3` 已修）、无 `time_budget` 丢票（第 1 组 510 s 远低于 1800 s 上限）。
- 6 个 `patch_ready` 的 `bundle.diff` 全部在盘可读。
- 10 票全部落了 `defects/{票号}/attempts/{id}/`。

### 2.2 P0：预算预留算错，salvage 一轮都发不出去

`10967` 和 `11426` 都是 `error_max_turns` → 预算耗尽 → `can_start == False` → **salvage 被跳过** → `other_blocked`，`rootCause.summary` 写成 `"Analyze session did not complete"`，`claims = 0`。

算术链（`sdk/analyze.py:298-301` + `sdk/turn_budget.py`）：

```
agent3_max_turns = 40
remaining = 40
reserve   = 2                                  # 「给 output recovery 留 2 轮」
offered   = offer(min(40, 40 - 2)) = 38        # offer 再减 1 → 实际 38
首轮报 num_turns=39 → charge: min(39, 38+1) = 39 → used=39
remaining = 1  →  can_start (remaining >= 2) == False
```

**`reserve=2` 减去 `offer()` 内部的 `-1`，只剩 1 轮余量；而 `can_start` 要求 `>= 2`。** 预留的 2 轮正好被 CLI 终止轮那 `+1` 吃光，salvage / format-repair 两个出口同时关闭。

`sdk/analyze.py:536` 与 `:603` 的两处补救都写 `if ... and budget.can_start`，所以不是"补救失败"，是**根本没发出去**。

代价：2 票、$7.37、16.8 分钟，换来两份 `other_blocked`。而两票的 Agent-2 facts 其实很扎实（`11426` 的 5 条已把 i18n 覆盖链 `Common.json → Config.json` 讲清，直接可支撑结论）。

### 2.3 假设与待复核

- 若 §2.2 修好，这两票**能否**真的 salvage 成功是未验证的——`10967` 的 39 轮里最后 3 轮仍是 Read/Grep，说明模型当时还在探索，未必愿意直接收口。
- `08209`（`plan_only`）判定为"阻断问题未解"是**正确**的：需要实测 `GetAutoDetectLaneResult` 的 HTTP 响应，前端改完仍可能报错。不算失败。
- `BGJY2026103000059`（`needs_ticket_info`）判定也正确：工单本身是命名建议而非功能失败。
- `verifyStatus` 全为 `skipped`（本轮未提供 `repair_skill`），符合预期。

---

## 3. 质量

### 3.1 好的部分

**Agent-3 会推翻 Agent-2 的错误候选。** `10836` 里 Agent-2 把 `regionClip.changeStreamType` 列为"现成码流切换样板"（`candidates[2]`），Agent-3 给出 `claim [refuted]`：该 SFC 模板无任何 `streamType` 绑定，方法未被引用。这是三段式分工应有的样子。

**Agent-2 证据引用率高。** `cited/available` = 4/5、2/2、3/3、3/3、3/3、3/4、2/2（7 票有数据）。

**`11603`（重启提示延后至流程最后）是本轮质量最高的一票**：`confidence: high`、4 文件 +32/−15、根因链完整（`statusCode=7` → `Response.saveState` → 立即 `restart()`，而快速配置父容器对其它 tab 已有延后策略，唯独 `rapidOSDConfig` 分支漏了）。

### 3.2 P0：改码会话的 `semanticReviewStatus` 词表不匹配 → 3 票整会话重跑

`sdk/fix.py:337` 的 `_REVIEW_STATUSES = {"passed", "failed", "not_executed"}`，系统提示（`fix.py:327`）也写了这三个值。但模型实际吐出：

| 票 | 模型给的值 | `_has_fix_report` | 后果 |
|---|---|---|---|
| 10836 | `"pass"` | False | `ValueError` → `ok=False` → `run_ticket` 重试 |
| 11369 | `"pass"` | False | 同上 |
| 11603 | `"passed_with_notes"` | False | 同上 |

链路：`fix.py:269` 抛 `ValueError("repair session returned no valid semantic review report")` → `fix.py:273` 返回 `ok=False` → `loop.py:238` 的 `review()` 返回 `{"status": "failed", ...}` → `loop.py:268` 把失败原因塞进 `context.hypotheses` 后 `continue` → 重试。

重试时 `attempt.py:979` 是 `analysis_session_id if state["n"] == 1 else None`，**开一个全新会话**。模型进 worktree 发现改动已在，于是 21 Read + 21 Grep + **0 Edit** 纯复核一遍，再报一次。

实测（`agent3-fix-BGCM2026103011369.jsonl`）：

```
SEG1 19:22:52  Read 12 / Glob 5 / Grep 17 / Edit 39   ← 真正的改码
SEG2 19:28:09  0 tools  1 turn  1079 out tok          ← 报告补救轮，仍给 "pass"
SEG3 19:29:41  Read 21 / Grep 21 / Glob 3 / Edit 0    ← 全新会话，纯复核
```

浪费：**$6.40 + 12.4 分钟**（占改码总成本 $31.96 的 20%）。

**根因：改码路径没有 `--json-schema`。** 分析路径有（`analyze.py:322` `output_format = {"type": "json_schema", ...}`），改码路径全靠文本 JSON 解析（`parse.py:36`），任何同义词/近义写法都会掉进 `_has_fix_report == False`。

对比：分析路径同样遇到词表问题时有 `salvage` + `format repair` 两道兜底，且 `salvage` 轮的 `output_format` 仍带 schema（`analyze.py:322` 对 `output_only` 轮同样生效）。改码路径只有一道 `REPAIR_REPORT_TURNS = 2` 的纯文本补救轮（`fix.py:249-266`）。

### 3.3 P1：Agent-2 自报 `partial: true` 污染整份产物

`code-knowledge.json` 顶层 `partial: true`、`stopReason: "partial"`，但 `counts` 是 10/10 complete、逐票 `investigationStatus: complete`、`storageStatus: saved`。

`logs/agent2-g000-f198e57f.jsonl` 的最终 JSON 里模型自己写了 `"partial": true`；`agent2-g001-47afb2ba.jsonl` 写的是 `false`。

链路：`cartography.py:41` / `:729` 的提示词明确说 *"Incomplete is OK; set partial=true"*（为了不逼模型凑数）→ 模型保守乱填 → `handoff.py:231` 直接信任 `bool(group.shared.get("partial"))`，不与逐票 `investigationStatus` 交叉校验 → `investigation.py:364` `group_partial = ... or result.knowledge.partial` → 整份产物 `partial: true`。

g001（2 票）没污染 g000（8 票），但**因为 `investigation.py:435-440` 的 `partial` 是全局聚合**，一份组自报就够让整轮标 partial。

下游任何按 `partial` 决定是否重跑 / 是否降级信任的逻辑都会误判。

### 3.4 P1：Agent-2 的产出比重过低

| | 工具调用 | 耗时 | 成本 | 占总成本 |
|---|---|---|---|---|
| Agent-2（10 票） | 61（6.1/票） | 16.8 min | $4.65 | 6.9% |
| Agent-3 分析（10 票） | 480（48/票） | 73.4 min | $31.26 | 46.1% |

Agent-2 只做了"轻侦察"（每票 2–3 条 candidates、2–6 条 facts），Agent-3 每票仍要自己跑 40–74 次工具。**Agent-2 花的 16.8 分钟没有替 Agent-3 省下对等时间**——分组的规模（8 票一组、37 轮）也说明它没有被要求做深。

### 3.5 P2：`rootCause.summary` 的 `[Conditional / unverified]` 标签失效

8 张出结论的票里 5 张的 `summary` 以 `[Conditional / unverified]` 开头，其中 3 张（09060 / 10836 / 11175）都交付了补丁。这个前缀是模型自己写在散文里的，**不从 claim 的 `status` 派生**，等于没信息量。

正确做法：从 `rootCause.claims[].status` 的分布派生（例如存在 `unverified` 且无 `supported` 才标）。

---

## 4. 耗时

### 4.1 生成占 81%，且几乎全是 thinking

- 生成的字符里 **92.8% 是 thinking**：2,302,265 字符 thinking vs 178,721 字符正文。
- 446 个 thinking 块：**153 块 ≥5000 字符（占全部思考量 75%）**，17 块 ≥20000 字符。
- 生成速度 380 字符/s ≈ 129 tok/s —— **基本没有 API 排队**。对比 hct 那轮：3015 s 里只有 39 s 是 round-trip 等待。
- 分布长尾：40 s 以上占 22.7%，20–40 s 占 34.2%，5–10 s 只占 14.4%。
- **最慢的 9 段全是「写最终 JSON 答案」那一轮**，单轮 77–258 s，合计约 17 分钟。Agent-2 的 g000 那一轮 258 s（13,937 字符 thinking + 37,497 字符正文）。

按 hct 那轮的换算，思考量砍半 → 生成 6521 → ~4400 s → 墙钟 133 → ~98 分钟。

### 4.2 与模型无关的浪费：39.2 分钟 / $13.77

| 项 | 秒 | 分钟 | 成本 |
|---|---|---|---|
| §3.2 改码状态词表 → 3 票重跑 | 742 | 12.4 | $6.40 |
| `search_pmp` MCP 两次 300 s 超时（10836） | 600 | 10.0 | — |
| §2.2 预算 bug → 2 票 blocked | 1008 | 16.8 | $7.37 |
| **合计** | **2350** | **39.2** | **$13.77** |

### 4.3 P1：`project_integrations` 注入 305 个 MCP 工具，只用了 1 个

`project_integrations: true` 给**每个会话**注入 15 个 MCP server / 305 个工具（`gitlab-enterprise` 78、`irdms-mcp-server` 44、`excel-csv` 39、`chrome-devtools` 27、`playwright` 25、`claude-mem` 15、`search_pmp` 2 …）。

整轮运行**只有 `codegraph_explore` 被真正调用过**（60 次）。`search_pmp` 在 `10836` 里被并发调了两次，两个都撞 300 s idle timeout：

```
18:27:56  tool_use  mcp__search_pmp_1c4836__search_pmp  {"protocol": ".../overlays?format=json"}
18:27:56  tool_use  mcp__search_pmp_1c4836__search_pmp  {"protocol": ".../overlays/text?format=json"}
18:32:56  tool_result ok=False  "sent no response or progress for 300s; aborting"
18:37:56  tool_result ok=False  "sent no response or progress for 300s; aborting"
```

这一票 1072 s 里有 **600 s 是纯等死**。

### 4.4 P2：被禁工具的无效尝试

| 工具 | 调用 | 失败 | 说明 |
|---|---|---|---|
| Grep | 377 | 17 | PreToolUse hook 拦截（重复检索） |
| Glob | 49 | 5 | 同上 |
| Read | 267 | 2 | 重复读取拦截 |
| Bash | 11 | **11** | `disallowed_tools` 里有，但模型不知道 |
| Edit | 125 | 0 | 532 s 工具等待（4.3 s/次） |

改码会话的 `Bash` 11 次全被拒——因为改码路径 `disallowed_tools=["Bash","NotebookEdit"]`，而系统提示只在有 `repair_skill` 时才说可以用 Bash。模型默认会想 `git status` / `git diff` 自查。

### 4.5 P2：i18n 扇出决定改码轮次

3 张票的补丁是"改 1 个 key × 35~37 个语言文件"：

| 票 | 改码轮 | 文件数 | Edit 次数 |
|---|---|---|---|
| 09060 | 73 | 35 | — |
| 11175 | 53 | 36 | — |
| 11369 | 122 | 37 | 39 |

`11369` 单票 122 轮（74 + 1 + 47）。全轮 125 次 Edit、532 s 工具等待，模型还要为每次 Edit 思考一遍。改码会话里 Bash 被禁，**没法用一条脚本批量传播同一个 key**。

---

## 5. 修复顺序建议

| 优先级 | 问题 | 收益 | 位置 | 状态 |
|---|---|---|---|---|
| P0 | 改码状态词表：加 `--json-schema` 或收编近义值（§3.2） | −12.4 min / −$6.40 | `sdk/fix.py` | ✅ 本轮已修 |
| P0 | 预算 `reserve` 算术：salvage 的 2 轮要真正留出来（§2.2） | 救回 2 票 / −$7.37 | `sdk/analyze.py:298-301` | ✅ 本轮已修 |
| P1 | `project_integrations` 白名单：只注入实际会用的 MCP（§4.3） | −10 min + 每轮省 300 工具 schema | `sdk/project_mcp.py` | 待修 |
| P1 | i18n 扇出走程序化传播，不走 35 次 Edit（§4.5） | 改码轮次 73→~15 | 需放开受限 Bash 或平台侧批量写 | 待修 |
| P1 | Agent-2 `partial` 与逐票状态交叉校验（§3.3） | 消除假 partial | `cartographer/handoff.py:231` | 待修 |
| P2 | Agent-2 分组按 cluster 而非按数量切 | 保留共享读上下文 | `investigation.py:plan_groups` | 待修 |
| P2 | `summary` 标签从 claim status 派生（§3.5） | 恢复标签信息量 | `agents/analyst/attempt.py` | 待修 |
| P2 | 改码系统提示明确「无 Bash」，或按需放开只读 git（§4.4） | −11 次无效调用 | `sdk/fix.py:313-334` | 待修 |

---

## 5.1 已修项明细（未提交）

### §2.2 预算预留算术 — `sdk/analyze.py`

旧代码 `reserve = 2` 在 `offer()` 内部 `-1` 和 CLI 终止轮 `+1` 之后正好归零。新增 `SALVAGE_RESERVE_TURNS = 2`，首轮按 `remaining - SALVAGE_RESERVE_TURNS - 2` 取轮次：

| `agent3_max_turns` | 首轮下发 | 最坏扣完 remaining | `can_start` | salvage 实得 |
|---|---|---|---|---|
| 24 | 20 | 3 | ✅ | 2 |
| **40** | **36** | **3** | ✅ | **2** |
| 48 | 44 | 3 | ✅ | 2 |

旧算术三个预算下 `can_start` 全为 `False`、salvage **一轮都发不出**。代价是首轮少 2 轮（40 → 36），换来补救出口可用。

### §3.2 改码状态词表 — `sdk/fix.py`

两道防线，都不依赖模型听话：

1. **生成阶段** — 改码主轮与报告补救轮都带 `output_format = {"type": "json_schema", "schema": _REVIEW_SCHEMA}`，`semanticReviewStatus` 用 `enum: ["failed","not_executed","passed"]` 锁死。实测该环境 `--json-schema` 可用（8 个分析会话的最终响应都带 `structured_output`）。
2. **解析阶段** — `canonical_review_status()` 收编 `pass` / `passed_with_notes` / `fail` 等形态变体（`ok` 仍按未知处理，含义不确定）。

另加：
- `BUGFIX_FIX_SCHEMA=0` 开关，可关掉改码结构化输出。
- CLI 不认 `output_format` 时回退纯文本 JSON（`unsupported_schema()`，与分析路径共用同一判据，已从 `analyze.py` 移到 `sdk/parse.py`），不让整段改码白跑。
- 系统提示补一句 `Use exactly one of those three words. Do not write pass, ok, or passed_with_notes.`

**回归测试**：`tests/platform/test_fix_sdk.py` +6（近义值不重跑、未知值仍补救、schema 锁词表、schema 不可用回退、env 开关）；`tests/platform/test_analyze_sdk.py` +2（三个真实预算下 salvage 必发、逐轮核对预留），并更新 3 处硬编码旧预留数的断言。

**未验证**：两项都只在单测层面验证过，尚未在真实批次上跑。`§3.2` 的收益（−12.4 min / −$6.40）取决于模型在 schema 约束下确实只吐枚举值；`§2.2` 的收益（救回 2 票）取决于 `10967` / `11426` 撞顶时是否愿意收口（见 §6）。

---

## 6. 待复核

- §2.2 修好后，`10967` / `11426` 能否真的 salvage 成功——两票撞顶前最后几轮仍在探索。
- §3.3 的 `partial` 污染是否已造成过下游误判：本轮 `analysis-report.json` 未见 `partial` 相关降级，但未逐路径验证。
- `search_pmp` 的 300 s 超时是**服务端慢**还是**该 MCP 在此环境不可用**——本轮只有 2 次样本，都是同一票。
- Agent-2 g000 那一轮 258 s 的最终答案（37,497 字符正文）是否值得——本轮未评估 Agent-2 输出的信息密度。
- hct 那轮 §2 的子模块基线错位（P0-A）在 transport 仓不存在（单仓），**不代表已修**。
