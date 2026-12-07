# 2026-12-04 hct 10 票批次运行分析

本轮目的是验证 `51107c1` 打包后的质量。结论：**产出质量受一个基线错位问题支配，钱花在了重复修已经修好的代码上。**

- 业务仓：`E:\working_code_webfront\bug-fix-demo-project\hct\hct`（父仓 `dev-v7.0.0`，21 个子模块）
- 票：`PJ14PD20260512128` 系统测试 10 条
- 产物：`hct/.bugfix-runs/20261204T013353Z-c2b0`
- 工具版本：`51107c1`（`dist/bugfix-agent-platform.zip` 2026-12-04 09:15）
- 模型：`EB-DeepSeek-Flash`
- 事后修复：`c208fc3`（2026-12-04 12:19）已修 §3 P0-B

所有引用均可在产物或仓库中复核。

---

## 0. 一句话

Agent-2 从**当前源码**取证，Agent-3 在**落后 115 个提交的批次 worktree** 里定位与改码。两边看到的不是同一份代码，导致每张票的分析证据失效、被迫递归重跑，而重跑修出来的"缺陷"在上游早已修好。

---

## 1. 运行账目（12:07 快照，第 8 票重跑中）

| 阶段 | 时间 | SDK 轮次 | 成本 |
|---|---|---|---|
| Agent-2（1 组 8 票） | 09:34:41 → 10:28:32（54 min） | `turns=97`（预算 62） | $6.44 |
| Agent-3 分析 + 改码（8 票） | 10:29 → 进行中 | 逐票见下 | $31.26 |
| **合计** | 约 2.5 小时 | | **$37.70** |

逐票：

| 票 | 结局 | 分析状态 | SDK 会话数 | 轮次 | 说明 |
|---|---|---|---|---|---|
| BGCM2026091602416 | plan_only | incomplete | **4** | 38 | 基线不一致 → 递归重跑 |
| BGCM2026091602514 | patch_ready | completed | 1 | 14 | 唯一一次不撞顶 |
| BGCM2026091602600 | patch_ready | completed | 2 | 21 | 撞顶 + salvage |
| BGCM2026091602681 | plan_only | incomplete | 2 | 22 | 撞顶 + salvage |
| BGCM2026091604698 | patch_ready | completed | 2 | 21 | 撞顶 + salvage |
| BGCM2026091705641 | plan_only | completed | 2 | 22 | 改码 29 次工具、0 次编辑 |
| BGCM2026091706048 | plan_only | incomplete | 2 | 22 | 撞顶 + salvage |
| BGCM2026091607744 | — | — | 2 | 18+3 | **产物缺失**，正在重跑 |

**7 张出结果的票全部触发 `error_max_turns`，撞顶率 100%（原估计 71%）。**

均无 `verifyStatus` 非 `skipped`（本轮未提供 `repair_skill`，符合预期）。

---

## 2. P0-A：批次 worktree 基线错位（本次最贵的问题）

### 证据

`BatchWorktree` 从父仓 `_gitlinks` 记录的 SHA 创建子模块 worktree：

```python
# platform/bugfix_platform/agents/analyst/batch_worktree.py:163-175
def register(relative: Path, head: str) -> None:
    ...
    for child, commit in _gitlinks(repo, head).items():
        register(relative / child, commit)
```

实测：

```
父仓记录（gitlink）  7a3e6d4d328d18cc39c38d625c61ed35111940a2
子模块实际 HEAD      ba630308028860d9ca6a3302431fc9b1ea2b5c72
落后                 115 个提交，82 个文件，+2364 / −794
```

导致：

```
ticket            fact-digest  src-match  worktree-match  file
BGCM2026091602416  ad29ad6b89    YES        no    TimelineHeader.vue
BGCM2026091602514  4e29d71a26    YES        no    useTimeline.js
BGCM2026091604698  b3cb268f96    YES        no    FocusTimeBar.vue
BGCM2026091705641  06cbeff0cc    YES        no    LegendBar.vue
```

**Agent-2 的子模块证据全部失效；Common 层的证据仍然有效。**

`src/Common` 由父仓直接管理，不走 gitlink，两个基线一致：

```
BGCM2026091602600  9943e9cf02  src YES  worktree YES  src/Common/i18n/index.js
BGCM2026091607744  d824e5cb73  src YES  worktree YES  src/Common/libs/hcc/browserDownload.js
```

所以准确的说法是：**`src/HCBVideo` 子模块内的证据不匹配，父仓 Common 层的证据仍可用。**

### 后果 1：recheck 递归把整轮分析作废

`attempt.py:566` 发现分析树与 checkout 不一致时，**丢弃已完成的分析，从零重跑**：

```python
changed = _changed_checkout_input(analyzed, checkout.batch.root, (*targets, *comparable))
if changed is not None:
    ...
    return _run_matched_ticket(ticket, inputs, revision, current, checkout,
                               budget=turn_budget, previous_usage=usage, recheck_path=changed)
```

2416 的实际时间线：

```
10:29:01  分析（读源码树，22 次工具调用）→ error_max_turns(18)
10:35:28  salvage → success，但检测到 TimelineHeader.vue 变了
10:38:46  递归重跑分析（读 worktree，20 次工具调用）→ error_max_turns(12)
10:40:45  salvage → success
```

同一票 4 次 SDK 会话、38 轮、$6.33。

按工具调用的目标树统计所有票的首轮：

```
2416   首轮 src=22 → 撞顶 → salvage → 第2轮 wt=20 → 撞顶 → salvage
2600   首轮 wt=31 → 撞顶
2681   首轮 wt=31 → 撞顶
4698   首轮 wt=19 + other=11 → 撞顶
7744   首轮 src=23 → 撞顶 → salvage → 第2轮 wt=3（预算耗尽，无 result）
05641  首轮 wt=34 → 撞顶
06048  首轮 wt=34 → 撞顶
```

2416 和 7744 走了「先读源码树 → 发现基线不一致 → 递归重跑读 worktree」；其余 5 票一开始就在 worktree 里——因为 `checkout.batch` 已存在时 `attempt.py:498` 的 `work_dir` 直接取 `batch.root`。

### 后果 1.1：recheck 在预算耗尽时静默丢分析（7744）

```python
# attempt.py:566
if changed is not None:
    if not turn_budget.can_start:
        raise ValueError(f"Repair baseline differs from the analyzed source: {changed}")
```

7744 的第二次会话（11:51:54 起）在 worktree 里读了 3 个文件后**没有 result 记录**——`can_start == False` 直接抛错。外层 `attempt.py:580-584` 把它接成 `deliveryError`，票降级为 `plan_only`。

**后果：`defects/BGCM2026091607744` 目录根本不存在，连分析结论都没落盘，$2.96 白花。**

### 后果 2：修出来的"缺陷"上游已经修好

| 票 | Agent-3 结论 | 上游状态 |
|---|---|---|
| 2514 时间轴重复 `09.52` | `showSeconds = majorStepMinutes < 1` | `a0c97705` 已把 `totalMinutes < 5` 改为 `< 6`；`totalMinutes/6 < 1 ⟺ totalMinutes < 6`，**等价** |
| 2416 隐藏弹窗未加载图片 | 裸 `<img>` 换 `ImageDecryption` | `a0c97705` 已换（`TimelineHeader.vue:6` import、`:192` 使用） |
| 2600 小语种显示中文 | i18n 化 | `a0c97705` 已做（key 不同：源码用 `hcb_video_loading_text` / `hcb_video_no_data`，补丁另造了 `hcb_video_searching` / `hcb_video_no_match_result`） |
| 4698 追加目标封面变未解密 | 补 `deviceSerial` / `encrypt` | 源码 `FocusTimeBar.vue:2223` 已有 `deviceSerial: ev.deviceSerial \|\| ''` |

三个候选补丁对当前源码全部 `git apply --check` 失败：

```
BGCM2026091602514  applies_to_source=1
BGCM2026091602600  applies_to_source=1
BGCM2026091604698  applies_to_source=1
```

**$31.26 的 Agent-3 支出里，至少 3 票做的事在当前源码上一行都不用改。**

---

## 3. P0-B：Agent-2 产物落盘失败，8 票降级 — ✅ 已由 `c208fc3` 修复

### 证据

`code-knowledge.json` 的 `detail`：

```
artifact_error: [WinError 5] 拒绝访问。:
  '...\246dbaf050df\parse-result.json.tmp' -> '...\246dbaf050df\parse-result.json'
```

但 `parse-candidates.json` 里 `[1]` 是**完整** 36,009 字符 JSON（括号深度 0、`in_string=False`），`response.json` 里 `errors: []`、`terminal: completed`。**数据没丢，是状态文件写不进去。**

### 因果链

1. `trace_mode: detailed` → `trace.py:246-256` 返回 `include_partial_messages=True`，SDK 逐 delta 推消息
2. `cartography.py:476-484` 每条消息无条件调 `recorder.append_event(...)`
3. `investigation_store.py:111` 的 `append_event` 结尾是 `self._write_parse_status("incomplete", "streaming")` → `_atomic_write(parse-result.json)` → `tmp.write_text()` + `tmp.replace(path)`
4. 实测 **44,540 次**（`transcript.jsonl` 有 44,540 条 `assistant` 事件），54 分钟内对同一路径 4.4 万次 create+rename，平均 73 ms 一次
5. `cartography.py:429-433` 的 `artifact_error` 是**粘性**的，一旦置位永不清除
6. `handoff.py:142-150` 把 8 票全部改写为 `storageStatus: artifact_error`、`investigationStatus: partial`

### 后果

- `_complete()`（`investigation.py:34-40`）要求 `storageStatus != "artifact_error"` → **组缓存不落盘**，`resume` 必须重跑这两小时的 Agent-2
- `stopReason: artifact_error` → 整份 `code-knowledge.json` 标 `partial: true`
- 第 9 票 `pending`（`counts: {planned: 9, launched: 8, pending: 1}`），被超时检查挡下

### 附：主会话没有超时保护

```python
# investigation.py:304-305
timed_out = time.monotonic() - started >= seconds
if exhausted or timed_out:
    stop_reason = "time_budget" if timed_out else "group_budget"
    continue          # 只跳过下一组，不中断当前组
```

`BUGFIX_INVESTIGATION_TIMEOUT_SECONDS` 默认 1800 s。09:34:41 起跑，10:04:41 到点，但第 1 组跑到 **10:28:32**，超时 24 分钟无人叫停。`deadline` 在 `cartography.py:567` 只用于挡 salvage 轮。

### 修复：`c208fc3`（2026-12-04 12:19）

```python
# investigation_store.py
self._streaming_status_attempted = False

def append_event(self, event):
    ...
    self._transcript_bytes += len(encoded)
    if not self._streaming_status_attempted:
        self._streaming_status_attempted = True
        self._write_stream_status("streaming")      # 只写一次

def _write_stream_status(self, detail):
    # The final status, written by finalize(), determines whether the attempt is durable.
    try:
        self._write_parse_status("incomplete", detail)
    except OSError as err:
        _LOG.warning("Could not write interim Agent-2 status for %s: %s", self.call_id, err)
```

- **44,540 次原子写降为 1 次**（门闩）
- **中间状态写失败不再置位 `artifact_error`**，只记 warning；最终状态由 `finalize()` 写，那条路径的 `OSError` 仍会降级（合理：最终状态写不进去才是真丢数据）

新增测试 `test_streaming_status_failure_keeps_group_complete_and_resumable` 直接复现了本轮的 WinError 5：第一次写失败后仍 `complete`、仍可 resume、不重跑 SDK。`tests/platform/test_investigation_store.py` 23 passed。

**仍未覆盖**：`_atomic_write` 没有 `PermissionError` 重试；`cartography.py:428-434` 的 `write_artifact` 仍是粘性的（`transcript.jsonl` 写失败仍会降级整组）。

---

## 4. P1-C：分析轮次预算在 `apply_fix=true` 时被封顶 18

```python
# sdk/analyze.py:1027-1034
def _analysis_turns(req: AnalyzeRequest) -> int:
    if (req.previous_attempt or {}).get("closingPass"):
        return 2
    if req.ticket.pool == "needs_info":
        return 5
    if not req.apply_fix and req.turn_budget and req.turn_budget.configured_limit is not None:
        return req.turn_budget.configured_limit
    return 18
```

`agent3_max_turns` 只扩大总池子（salvage / 改码可用更多），**不会让首轮分析变长**。本轮 `runtimeProfile.budgets` 显示 `effectiveAnalyzeMaxTurns: 24`（未显式传参），实际首轮给的是 18。

**实测撞顶率 100%**——7 张出结果的票每张都触发过一次 `error_max_turns(18)`：

```
2416   10:35:26  error_max_turns(18)   → 递归重跑 → 10:40:42 error_max_turns(12)
2600   10:49:51  error_max_turns(18)   → salvage(2)
2681   10:56:45  error_max_turns(18)   → salvage(3)
4698   11:00:17  error_max_turns(18)   → salvage(2)
05641  11:10:09  error_max_turns(18)   → salvage(3)
06048  11:29:17  error_max_turns(18)   → salvage(3)
7744   11:48:27  error_max_turns(18)   → salvage(3)
```

撞顶的代价是双重的：先烧掉 18 轮（$1.2~1.5），再花 2~3 轮 salvage（$1.5~2.3），单票分析成本从 ~$1 涨到 ~$2.8。**这是 Agent-3 支出的最大单点。**

### 附：改码会话不继承分析 session（05641）

```
agent3-fix-BGCM2026091705641  11:12:25 → 11:18:40  error_max_turns(17)  $1.34
工具：Read 15、Grep 13、Bash 1（git status）
Edit/Write：0
```

`FixRequest`（`fix.py:29-42`）没有 `session_id` 字段，改码会话是**从零重新理解代码**——分析阶段 22 轮的上下文全部丢弃。结果是 29 次工具调用、7 分钟、0 次编辑，最后 `Ticket SDK turn budget exhausted before delivering a candidate`。

这和 §2 后果 1 是同一个浪费模式：已付费的分析上下文在下一阶段被丢弃。

---

## 5. P1-D：`num_turns` 与 `--max-turns` 口径不一致仍在 Agent 路径

| 来源 | 2416 | 说明 |
|---|---|---|
| `--max-turns` 实际下发 | 18 / 2 / 12 / 3 | 工具调用轮 |
| `result.turns` 回报 | 19 / 3 / 13 / 3 | 含 CLI 终止轮 |
| `sdkTurnBudgetUsed` | 38 | 4 次求和 |
| 默认预算 `MAX_TICKET_TURNS` | 24 | |

**38 > 24。** `TicketTurnBudget.charge()` 的截断（`min(reported, offered + 1)`）拦住了单次溢出，但**跨 4 次会话累加后仍能突破总预算**——因为每次 `offer()` 都用 `remaining - 1` 重新分配，而递归重跑拿的是同一个 `budget` 对象，中间没有对总池的二次校验。

---

## 6. P2-E：小问题

- **`parse_candidates[1]` 与 `[2]` 完全重复**（各 36,009 字符）：`AssistantMessage.content` 与 `ResultMessage.result` 都被塞进 `texts`，不丢正确性，但白占 36 KB。
- **Agent-2 未启用 `--json-schema`**：`response.json` 的 `structured_output` 为 `null`，纯靠文本 JSON 解析。这是 10:12:43 那次截断后必须整段重发的原因。Agent-3 有 CLI 强制（`[structured-output-enforce] You MUST call the StructuredOutput tool`），Agent-2 没有。
- **`ITEM` 截断与 thinking 争输出额度**：该轮 `thinking` 45,573 字符，`modelUsage.maxOutputTokens = 32000`，正文只剩几千字符。代价 11 分钟（10:12:43 → 10:23:50 重发）。
- **子模块状态与父仓配置不一致**（历史遗留，非本轮产物）：20 个子模块在 `git submodule status` 显示 `-`（未注册到父仓 `.git/config`），但各有独立 `.git` 目录且 `_repo_root()` 判定为真。`git status` 常驻 20 行 `(new commits)`。

---

## 7. 修复顺序建议

| 优先级 | 问题 | 状态 |
|---|---|---|
| P0 | 子模块基线对齐（§2） | 待定方案 |
| P0 | Agent-2 落盘风暴 + 粘性 `artifact_error`（§3） | ✅ `c208fc3` |
| P0 | recheck 预算耗尽静默丢分析（§2 后果 1.1） | 待修 |
| P1 | recheck 递归复用已有证据而非重跑（§2 后果 1） | 待修 |
| P1 | `apply_fix=true` 时分析轮次不被 18 封顶（§4） | 待修，撞顶率 100% |
| P1 | 改码会话继承分析 session（§4 附） | 待修 |
| P1 | 组内超时检查（§3 附） | 待修 |
| P2 | `num_turns` 口径统一 / 跨会话总预算校验（§5） | 待修 |
| P2 | `texts` 去重 / Agent-2 启用 `--json-schema`（§6） | 待修 |

---

## 8. 待复核

- 第 9、10 票（`BGCM2026091607834`、`BGCM2026091802435`）因超时未进 Agent-2，本轮无结论。
- `BGCM2026091607744`（Excel 报 1011）结论未落盘，需在下一轮确认是否同样已被上游修复——源码 `browserDownload.js:813` 已有 `errorCode === 1016 || (isCloudStorage && errorCode === 1011)` 分支。
- 本轮未提供 `repair_skill`，`verifyStatus` 恒为 `skipped`；`51107c1` 新增的 `blocked` 拦截逻辑本轮未被触发，需单独验证。
- `c208fc3` 只修了流式中间状态。`_atomic_write` 无 `PermissionError` 重试、`write_artifact` 的粘性降级（`cartography.py:428-434`）仍在，需单独验证 `transcript.jsonl` 路径。
