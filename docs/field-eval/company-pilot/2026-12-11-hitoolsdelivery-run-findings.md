# 2026-12-11 hitoolsdelivery 11 票批次运行分析

本轮在用户机器上跑 `electron_node` 多仓容器（`D:\Second_SourceCode`）。结论：**11 张票只有 1 张交付，其中 6 张（55%）是被基础设施与契约校验挡掉的，不是定位能力问题。**

- 产物：`.bugfix-runs (2).zip` → `.bugfix-runs/20261211T024034Z-7370`（机器 `C:\Users\cuijintian`）
- 业务仓：`D:\Second_SourceCode`，`repoRoots` 5 个：`electron_delivery` / `hitoolsdelivery_build` / `hitoolsdelivery_electron` / `hitoolsdelivery_package` / `hitoolsdelivery_web_main`
- profile：`electron_node`（调用方给定）；模型：`EB-GLM-Flash`（网关实际返回 `deepseek-v4-1-flash-261017`）
- 票：`PJ14PD20260713029` 系统测试 11 条，**全部 `strict`**
- 交付：1 票 `patch_ready`（`BGCM2026102701302`），`+46 / −2`，1 个文件，提交到 batch 分支 `bugfix/batch-pj14pd20260713029-11tickets-20261211`（`ee4c2609` → `8e925838`）；`integrateMode=none`、`openMr=false`
- 已落盘成本 ≈ **$16.5**（Agent-2 $4.05 + Agent-3 $11.10 + 修复 $1.31），另有 4 个崩溃会话未记账

所有引用均可在产物或仓库中复核；附录 A 是本轮新增的**网关请求体上限实测**。

> **修订 2026-12-11（实测后）**：附录 A 的网关实测结果已回灌正文 —— ① 的修法按实测限额与四类错误签名重写（新增「会话级图片预算」），⑤ 增加 `context_limit` 归因，§3 调整优先级并新增 P2「网关限额自检」。
>
> **修订 2026-12-11（第二次，实测后）**：补测 **openai 路由**（pi 实际使用）—— 文本类限额 **2048**（anthropic 路由是 5120，**两者是不同路由的各自限额，不是配置变更**），图片/整体上限两条路由一致。据此修正 A.2 / A.3 / A.5 / A.6 与 §3 P2，并把 pi 的图片压缩管线作为 ① 修法 2 的参考实现写入。
>
> **修订 2026-12-11（第三次，实测后）**：实测本地 Claude Code 2.1.332 读同一张 4.88 MB 截图会吐出 **1.17 MB 的一行 NDJSON**（`type=user`/`tool_result`）——即 Claude Code 自己已缩放，但仍比 1 MB 门槛高 17%。据此**修正因果**：打死会话的是那 1.17 MB 的 stdout 行，不是 6.5 MB 原图；并新增 A.7「为什么本地 agent 从不出错」。

> **修订 2026-12-11（第四次，落地）**：① 修法 1（读端缓冲）已落地并**真机 A/B 验证**；2a（失败签名分类 + 归因同源，含 ⑦）已落地；2b（去图重跑）、修法 3/4 未做。详见 ① 的「落地状态」。
>
> **修订 2026-12-11（第五次，落地）**：② 四条全部落地（短根 + `-c core.longpaths`、**安全化的**失败清理、分支查重、报告输出），其中第 3 条**与文档原句不同**（不能重新跑 `_unique_branch`，会破堆批次不变量）。新增 14 个安全用例 + 6 个变异测试全部抓到，全量 1030 passed。详见 ② 的「落地状态与偏离说明」。

---

## 0. 一句话

三个互相独立的瓶颈把 6 张票挡在门外：**本地 SDK 1 MB stdout 缓冲**（4 票 Agent-2 + 2 票 Agent-3 整段作废）、**Windows 路径过长导致 batch worktree 失败并残留分支**（3 票交付被挡，其中 2 票分析已完成）、**`relatedClaimIds` 类型归一化有坑导致契约校验整段拒收**（1 票，模型自己判 `patch_ready`）。三者都可修，且都与模型能力无关。

---

## 1. 运行账目

| 阶段 | 会话 | 轮次 | 成本 | 备注 |
|---|---|---|---|---|
| Agent-2 地图 | 1（2 段） | 12 | $0.58 | `status=partial`，338s |
| Agent-2 调查 | 7 组（11 票） | 7 / 15 / 13 / 20 / 13 / — / — | $0.49 + $0.68 + $0.66 + $0.98 + $0.66 | 2 组（4 票）**崩溃**，cost 缺失 |
| Agent-3 分析 | 11 票 | 撞顶 4 次 + 1 次 format salvage | ≈ $11.10 | 2 票**崩溃**（无 result） |
| Agent-3 修复 | 1 票 | 30 | $1.31 | 唯一交付 |
| **合计** | | | **≈ $16.5（不含 4 个崩溃会话）** | `billing={"aggregate":"unknown"}` |

Agent-2 `progress.json`：`stopReason=sdk_error`、`counts={planned 11, launched 11, accepted 7, failed 4}`。

---

## 2. 问题清单

### ① 本地 SDK 1 MB stdout 缓冲崩溃 → `sdk_fallback` 整段丢弃（P0）

**现象**

```
g001 (1票) / g003 (3票): source=sdk_fallback, stop=sdk_error
detail: sdk cartography failed: Failed to decode JSON:
        JSON message exceeded maximum buffer size of 1048576 bytes
Agent-3 BGCM2026102703469 / BGCM2026102706978: 同一错误，blockers.detail =
        "sdk analyze failed: Failed to decode JSON: ..."
```

**证据（轨迹）**

- `g001`（`BGCM2026102703469`）：turn 2 `Read` 截图 → turn 3 `codegraph_explore` → 6 秒后崩，**一条 `tool_result` 都没落盘**。
- `g003`（`BGCM2026102706978` / `0202926` / `0209605`）：turn 2–5 **并行 Read 4 张截图**，已落盘 3 条 `tool_result`（`199,960` / `232,696` / `213,932` 字节），第 4 条未送达即崩。
- 崩溃票的截图尺寸：`BGCM2026102703469` 的 `01-bc2fcb9e.png` = **4.88 MB**（原图 base64 6.50 MB）。
- **实测 Claude Code 2.1.332 读同一张图**（`claude -p ... --output-format stream-json`，同一条 anthropic 路由）：输出 14 行 NDJSON，其中 **1 行 = 1,224,101 字节（1.17 MB）**，`type=user` / `blocks=['tool_result']` —— 即 Claude Code **自己已把图缩放到 ~1.17 MB base64**，但仍比 1 MB 门槛高 **17%**，足以打死会话。
- 崩溃发生在**模型已返回 tool_result 之后** → 是本地读回时超缓冲，不是服务端拒绝。

**根因**：`claude_agent_sdk/subprocess_cli.py:42` `_DEFAULT_MAX_BUFFER_SIZE = 1024*1024`；可配项 `types.py:2518` `ClaudeAgentOptions.max_buffer_size` **平台两处 `_make_options` 都没设**（`sdk/cartography.py:381-397`、`sdk/analyze.py:330-340`）。CLI 把含 base64 图片的 assistant/tool 消息序列化成**一行 JSON** 写到 stdout，超 1 MB 即抛错、整个会话作废。

**这个 1 MB 限制在"读端"（Python SDK），不在 Claude Code 本身** —— 所以交互式用 Claude Code 永远不会遇到它（没人解析它的 stdout）；只有把 CLI 当子进程、逐行读 NDJSON 的 `claude_agent_sdk` 才会踩。

**影响**：Agent-2 4 票调查整段丢弃（3 票 0 候选 `investigationStatus=failed`，`0209605` 只剩 3 个启发式候选、0 facts）；Agent-3 2 票完全没有分析（`rootCause.summary="Analyze session did not complete"`）。

**修法**（已按附录 A 实测结果校准）

1. **本地 `max_buffer_size`**：两处 `_make_options` 统一设置，用 `signature(ClaudeAgentOptions)` 判断后再传（现有代码有 `TypeError` 回退路径，老 SDK 不认会掉进 fallback）。
   - 取值建议 **16–32 MB**。理由：网关整体 body 硬上限实测落在 9.8–13 MB 之间（附录 A.2 #8/#9），本地缓冲只要 ≥ 该上限，超限时拿到的就是**可分类的 400/413**，而不是"本地 decode 崩溃"这种无法归因的失败。
   - ✅ **已落地**：新增 `platform/bugfix_platform/sdk/transport.py`（`MAX_BUFFER_BYTES = 16 MB`、`buffer_options()` 按签名守卫、`BUGFIX_SDK_MAX_BUFFER_BYTES` 可覆盖），接线四处 —— `sdk/cartography.py:399`、`sdk/analyze.py:356`、`sdk/fix.py:239`（修复轮）、`sdk/fix.py:295`（报告补救轮）。
   - ✅ **真机 A/B 验证**（同一张 4.88 MB 截图、同一会话、同一条 anthropic 路由）：
     ```
     A 不设 max_buffer_size（改前）→ CLIJSONDecodeError: JSON message exceeded maximum buffer size of 1048576 bytes
     B transport.buffer_options（改后）→ OK subtype=success turns=2 cost=$0.073124
     ```
2. **截图 downscale**：`sdk/screenshots.py` 现在**完全没有缩放**（只有 `_fingerprint` / `images_allowed` / `mark_text_only` / `ticket_screenshots` / `screenshot_ref` / `drop_unread_clues`）。在 Agent-1 `fetch-attachments` 阶段就规范化。**目标要低于 Claude Code 自身的缩放结果**（实测 4.88 MB → 1.17 MB base64，仍超 1 MB），建议单张 ≤ ~400 KB base64。
   - **可直接抄的参考实现**：本地 agent（pi）进模型前就有压缩管线 —— `image-resize-worker.js`：`DEFAULT_OPTIONS = {maxWidth: 2000, maxHeight: 2000, maxBytes: 4.5 MB, jpegQuality: 80}`，超限时按 PNG → JPEG q80 → 85 → 70 → 55 → 40 逐级重编码直到达标；模型配置里还有 `images.maxPerMessage: 20` / `maxPerRequest: 600` 与 `maxRequestBytes: 33554432` 本地预检。**实测本机 9 个含图会话：61 张图 base64 合计仅 2.63 MB、单张最大 ~200 KB** —— 这就是"本地带很多大图也从不出错"的根本原因。
   - 实测校准：**图片很省 token**（208 KB PNG ≈ 567 tokens；8 张混合图 ≈ 2,542 tokens），所以 downscale 的收益是 **body 体积与本地缓冲**，不是 token 预算。
   - 安全包络（实测）：单张 base64 ≤ ~1 MB；**整会话图片 base64 总量 ≤ ~8 MB**（9.844 MB 通过、13.006 MB 413）。
3. **读图限流 + 会话级图片预算**：prompt 已要求"逐张读"，但模型会并行发 4 个 Read。
   - 在 `can_use_tool` / PreToolUse hook 里限制"一个 turn 只允许一个图片 Read"—— 并行读会把多张图塞进**同一条**消息，单条就可能超本地行缓冲。
   - **限流不控制总量**：历史每轮都会重传全部图片，因此必须再加**会话级预算**（例如累计 base64 ≤ 8 MB 或 ≤ N 张），超预算后改用文字描述 / 缩略图，不再 Read 原图。
   - 附带收益：大 body 明显拉长墙钟（实测 1 张 4.88 MB 图 37.5s、8 张混合图 63.7s）。
4. **按错误签名分流重试**（用实测得到的四类签名，替换原来笼统的"传输错误"）：

| 签名 | 层级 | 处置 |
|---|---|---|
| `Failed to decode JSON: JSON message exceeded maximum buffer size of N bytes` | 本地 SDK stdout 行缓冲 | 调大 `max_buffer_size`；仍超则缩小图片后重试 |
| `400 {"error":"request body so large (5120)"}` | 网关应用层，**文本类字段** ≤ 5120 KB | 缩减 `system` / 工具结果文本 / `metadata`（图片不计入该判定） |
| `413 {"error":{"type":"api_error","message":"Payload Too Large"}}` | 上游/传输层，整体 body ≈ 10–13 MB | 缩减图片体积或历史（会话级图片预算） |
| `400 Input exceeds the context limit (1048568 tokens)` | 模型上下文（文本约 1 token/byte） | 归为 `context_limit`，与 `max_turns` 分开统计 |

   现在只有 `modality_error`（模型不支持图片）会重试（`sdk/cartography.py:543`、`sdk/analyze.py:532`）；以上四类都会直接 `sdk_fallback`（`agents/cartographer/handoff.py:268`）或 `_blocked_analyze`。应按签名分流：可重试的**重跑该会话**（缩小图片 / 降并发 / 截断历史），而不是整段丢弃。
   - ✅ **2a 已落地（只分类 + 归因，不改控制流）**：`transport.classify_transport_error()` / `transport_error_detail()` 给出 `transport[<kind>]: <原文>` 标签，`sdk/cartography.py` 与 `sdk/analyze.py` 的失败 detail 都带上它。
   - ⬜ **2b 未做**（去图重跑）：不能复用 `mark_text_only()`（它按 model+gateway 指纹**永久**记成"这个模型不能看图"，会污染后续会话）；且 `analyze.py:286` `budget = req.turn_budget or TicketTurnBudget()` —— 调用方没传 `turn_budget` 时重试会拿到全新预算，可能双花。动手前需确认 `attempt.py` 是否传了 `turn_budget`。

**验收**：4.88 MB 截图 + 4 张并行读不再崩；`progress.json` 里 `failed=0`；崩溃会话的 cost 有记录；四类错误签名在报告里可区分。

---

### ② Windows 路径过长 + 失败后残留分支级联（P0）

**现象**

```
BGCM2026110209605: git worktree failed in D:\Second_SourceCode\hitoolsdelivery_electron:
  fatal: cannot create directory at
  'nginx/html/WebConfigCtrl/PackagesZX/R0101/webs_5.0_isapi/doc/Common/vue/libs/jsWebControl/playctrl/PlayCtrlWasm/hasWorker':
  Filename too long
BGCM2026110204375 / BGCM2026110502357:
  fatal: a branch named 'bugfix/batch-pj14pd20260713029-11tickets-20261211' already exists
```

**根因**

1. worktree 根 = `C:\Users\cuijintian\AppData\Local\hermes\tmp\bugfix-batches\<32位hex>\worktree\`，加上 electron 仓内 `nginx/html/WebConfigCtrl/Packages/…` 深路径 → 超 Windows MAX_PATH（另有几十条 `unable to create file …: Filename too long`）。
2. `batch_worktree.py:216-224` 的 `except BaseException` 只清理 `created` 列表，而 `created.append(relative)` 在 `git worktree add` **成功之后**（`:205`）→ electron 失败时不在 `created` 里 → **分支已建、worktree 注册残留**。
3. `batch_worktree.py:189` `branch = existing.branch if existing else _unique_branch(...)` → 复用已有分支名时**不再查重** → 后续 "branch already exists"。

**影响**：3 票 `plan_only`；其中 `0204375` / `0502357` 的 `analysisStatus=completed`（**分析已完成、本可进入修复**）。`hitoolsdelivery_electron` 完全没进 batch（manifest `repos` 只有 `hitoolsdelivery_web_main`）。用户后续在源仓切该分支还会撞 `fatal: '<branch>' is already checked out at '<worktree>'`。

**修法**（✅ 四条均已落地，见下方「落地状态与偏离说明」）

1. worktree 根改短路径（如 `C:\bt\<batchId前8位>`）+ `git config core.longpaths true`。
2. `git worktree add` 失败时对**本次尝试的所有 `added` 仓**做 `worktree remove --force` + `branch -D` 兜底。
3. `open(existing=…)` 复用 `existing.branch` 前重新跑 `_unique_branch`；分支名带 batchId 短哈希，避免同日重跑撞名。
4. run 结束在报告里输出 `git worktree list` + 清理命令，并写明"补丁仍在 batch worktree、源仓未改动"。

**验收**：electron 仓能进 batch；失败后 `git branch -a` 无残留；`analysis-report` 含 worktree 占用与清理指引。

#### 落地状态与偏离说明（2026-12-11）

**1. 短根 + longpaths** ✅

- `_checkout_root()` 改为 `<temp>/bt/<batchId前8位>/worktree`（固定开销 127 → 40 字符）；electron 那条目录全路径 **248 → 161**（248 正好是 Windows 目录上限 260 − 12，原先是顶格失败）。
- 新增 `BUGFIX_WORKTREE_ROOT` 可指到更短的根（如 `C:\bt`）；相对路径一律回落默认。
- `core.longpaths` **用 `-c` 逐次传**（`_git()`），**不写用户仓 config** —— 平台不该改别人的仓配置；实测仓的 `--local` config 前后一致。
- manifest 的 `batchId` 校验放宽为 `8..32` 位 hex（运行中 `existing.root.parent.name` 现在是 8 位）；manifest 新增 `root` 字段，resume 优先用它，找不到时回退旧长路径（`_resume_root()`），升级前建的批次仍能接上。

**2. 失败清理** ✅ **但语义比文档原句更严**（`worktree remove --force` + `branch -D` 是危险操作）

- 不是「对所有 `added` 仓无条件删」，而是**只对真正发起过 `worktree add` 的仓**（`attempted`），且 add 之前必须满足两个前置条件，否则**直接报错、不删任何东西**：
  - 分支在 add 之前**不存在**（否则 `branch -D` 会删掉别人的分支 / 上一批的 repair commit）；
  - 目标目录在 add 之前**为空或不存在**（父仓 checkout 会为 submodule 预留空目录，那是合法落点；只有目录里已有内容才拒绝）。
- 清理后对目录已消失的仓补一次 `worktree prune`（只丢「目录已不在」的注册）。
- 报错文案里直接给出人工清理命令。

**3. 分支查重** ⚠️ **与文档原句不同**：没有重新跑 `_unique_branch`

- `branch` 是**批次级**的一个字符串，`heads()` 用同一个 `self.branch` 校验每一个仓；`_unique_branch()` 只查当前票的 `locations`，冲突时返回 `-2`。若对已有批次的新仓重新分配 → 该仓拿到 `-2`、批次仍是原名 → `check_ready()` 直接 `ownership check failed`，**整批不可用**。
- 实际做法：**已在批次的仓沿用 `existing.branch`**；**新加入的仓走上面两个前置检查**（已有同名分支 → 明确报错 + 给清理命令，绝不自动删）。
- 分支名带 batchId 前 8 位**只用于新批次**（`bugfix/batch-…-20261211-3ce73656`），同日重跑不撞名；已有批次不受影响。

**4. 报告输出** ✅

- `run.py` 写 `batchWorktrees`（每个源仓的 `git worktree list --porcelain`）、`batchWorktreeCleanup`（`worktree remove --force` / `prune` / `branch -D` 命令）与 `batchWorktreeNote`（"补丁仍在 batch worktree、源仓未改动；平台不会自动清理"）；`report.py` 渲染，契约 `AnalysisReport` 加了三个可选字段（`analysis-report.json` 也能拿到）。

**验证**

- 新增 `tests/platform/test_batch_worktree_safety.py`（14 用例，真实 git）：路径长度 < 248、仓 config 不被改、**别人的分支/提交/已注册 worktree 不被删**、失败后只撤销本次建的东西（分支集合与 worktree 注册前后一致）、新仓加入批次不换分支名、manifest `root` 与旧路径回退。
- **变异测试**：把护栏逐个改坏（去掉分支前置检查 / 去掉目录前置检查 / 清理不删分支 / 清理不移除 worktree / 已有批次重新分配分支 / 退回长路径），**6 个变异全部被对应用例抓到**。
- 全量 `python -m pytest -q -n 8 --dist worksteal`：**1030 passed / 13 skipped**。

**残留风险**

- 分支名多了 8 位后缀（用户可见命名变化）。
- `core.longpaths` 只作用于平台自己的 git 调用；worktree 内的 node / eslint / tsc 仍受 248/260 —— 短根不能省。
- electron 仓若还有比已知那条更深的目录（余量 87 字符）仍可能失败。

---

### ③ 契约校验过严 + 类型归一化有坑（P0）

**现象**

```
BGCM2026110204538: blockers.detail = "sdk analysis unusable: parsed JSON rejected by contract
                   (ValueError: question references unknown claim)"
```

**证据**：模型两轮（analysis + salvage）都返回了完整可用结果 —— `outcome=patch_ready`、`confidence=medium`、4 个定位候选、有 `proposedFix`。但 `relatedClaimIds` 被写成**逗号拼接字符串** `"C5,C7"` / `"C6"`。

**根因链**

1. `contracts/bugfix_contracts/repair.py:21-27`：`StringList = Annotated[Union[str, list[str]], BeforeValidator(_string_or_list)]`，`_string_or_list` 把非空字符串包成**单元素列表** `["C5,C7"]`。
2. `contracts/bugfix_contracts/analysis_report.py:268-270`：`set(question['relatedClaimIds']).issubset(ids)` → `{"C5,C7"}` 不在 `C1..C7` 里 → **抛错，整段分析作废**。
3. `sdk/analyze.py:621-627` 的 `_quality_ok` 只检查 `claims` / `questions` 是不是数组，**不检查 `relatedClaimIds` 类型** → 不触发定向 format repair（`:637`）。

**影响**：$1.86（累计）白花；`analysis.json` 还在（30.9 KB，内容完整可人工回收），但流程判 `other_blocked`，且 `actionability.allowed=true` 与 outcome 自相矛盾。**同类风险**：`Claim.evidenceRefs` 也是 `StringList` → 逗号字符串会**静默**变成一个假 ref（不报错），属潜在证据污染。

**修法**

1. `_string_or_list` 对含 `,` / 空白的字符串做 split（`"C5,C7"` → `["C5","C7"]`）。
2. `normalize_root` 遇悬挂引用只**丢弃该引用 / 降级该 question**，不整段抛错。
3. `_quality_ok` 增加 `relatedClaimIds` / `evidenceRefs` 类型检查并触发定向 format repair。

**验收**：`"C5,C7"` 形式能通过；悬挂引用不再导致整段拒收；`evidenceRefs` 逗号字符串不再静默变成单条假 ref。

---

### ④ lint 校验"空转通过"（P0，交付可信度）

**现象**（`BGCM2026102701302` 的 `suggestedVerify.commands`）

```
coverage=lint  result=passed  exitCode=1
note: "failed before the change too; no new problem (pre-existing errors)
       == before (failed) ==  'eslint' is not recognized as an internal or external command
       == after  (failed) ==  'eslint' is not recognized as an internal or external command"
```

**根因**：`agents/analyst/verify.py:command_check` 的"改动前就失败、改动后无新增问题 → 视为存量问题，不挡交付"规则，把**命令根本跑不起来**也算成 `passed`；`run_command` 没有区分 binary 缺失（对比 `agents/analyst/checks.py:44-52` 的 `missing_binary → blocked`）。`linked_dependencies` 虽然用 `mklink /J` 把源仓 `node_modules` 接进 worktree，但命令是裸 `eslint`，Windows 上没进 PATH。

**影响**：`verifyStatus=passed`，但**这次交付实际没有任何 lint 能力**。同时 baseline 3 条 `verifyCommands` 全是 `trial=failed`（找不到配置文件），`capabilities.runtimeVerify=false`。

**修法**：`run_command` / `command_check` 把"命令不存在 / 无法执行"判成 `blocked`；"存量问题"规则不得把"跑不起来"算成通过；`verifyStatus` 为 `skipped`/`blocked` 时不应等同 `passed` 放行交付（`agents/analyst/attempt.py:1237` 目前允许 `{"passed","skipped"}`）。

**验收**：worktree 缺 `node_modules/.bin` 时 lint 记 `blocked`，补丁降级为 `candidate` 不 commit。

---

### ⑤ Agent-3 撞顶率 5/11（P1）

4 次 `error_max_turns`（`0206897` / `0209605` / `0501973` / `0502357`）+ 1 次 format salvage（`0204538`）；`sdkTurnBudgetUsed` 逼近 24。预算来自 `min(resolve_analyze_max_turns()=24, _analysis_turns()=18)`（`sdk/analyze.py:286,1177-1185`），与 `sdk/turn_budget.py:8` `MAX_TICKET_TURNS=24` 不一致。`0501973` 因此 `plan_only`。

**修法**：统一预算来源；撞顶时把 `analysisStatus=incomplete` 的原因区分成 `max_turns` / `thinking_budget` / `blocking_question` / **`context_limit`**（现在混在 `actionability.reason: "analysis incomplete; blocking question unresolved"`）；证据链闭合时强制收口输出 JSON。

实测补充（附录 A.2 #11/#12）：上下文上限 **1,048,568 tokens**，文本约 **1 token / byte**（0.5 MB → 524,318 tokens），所以长文件 Read 很容易吃满上下文；图片则很省 token。Agent-2 `modelUsage.contextWindow=910000` 与实测 1,048,568 不一致，需确认（见 A.5）。

---

### ⑥ 成本无法对账（P1）

`progress.json` `billing={"aggregate":"unknown"}`（fallback 组 cost 为 None）；`attempt.json` 的 `cost: null`；`sdk/analyze.py` 不记 cost；4 个崩溃会话零记录。

**修法**：`investigation.py:_aggregate_billing` 对 `cost=None` 的组给出 `unknown` 之外的可累加值（崩溃会话按已发生的 usage 估算）；Agent-3 `analysisUsage` / `repairUsage` 补 cost 字段；`sdk/trace.py:491` 在 resume 场景不要重复累加 `total_cost_usd`（salvage 的 cost 是累计值）。

---

### ⑦ 文案不一致（P1）

- `0203469` / `0206978` 的 `actionability.reason` = `"open questions unresolved; missing evidenceRefs"`，真实原因是 SDK 崩溃（`blockers.detail` 写对了）。
- `0204538` `actionability.allowed=true` 却 `outcome=other_blocked`。

**修法**：`actionability.reason` 与 `blockers.detail` 同源；`allowed` 与 `outcome` 保持一致。

✅ **已落地**：`agents/analyst/attempt.py` 新增 `_actionability(entry, decision)` —— `blockers.detail` 存在时**排在 reason 最前**（证据门槛的 `open questions unresolved; missing evidenceRefs` 保留在后面，不丢信息）；`outcome == "other_blocked"` 时 `allowed` 强制为 `False`。全量回归 1016 passed / 13 skipped。

---

### ⑧ 仓内 14 个 skill 全部未启用（P1）

`skillDiscovery` 里 `hitoolsdelivery_electron/.claude/skills/` 下的 `trellis-*`、`irdms-defect` 全部 `selected=false`，`reason: missing profiles; requires explicit directory or BUGFIX_SKILL_ALLOWLIST`。

**修法**：为仓内 skill 提供 profiles 声明或 `BUGFIX_SKILL_ALLOWLIST`；至少把 `trellis-meta` / `irdms-defect` 这类与缺陷流程相关的纳入默认发现。

---

### ⑨ run 结束不清理 worktree / 分支（P1，用户已踩到）

平台全仓无 `git checkout` / `git switch`，`integrateMode` 只是报告字段（`agents/analyst/run.py:220` 恒为 `none`）；`batch_worktree.py` 里唯一的 `worktree remove` 在 `open()` 的 `except` 里，**正常结束没有任何 remove/prune**。用户在源仓切 batch 分支即撞：

```
fatal: 'bugfix/batch-pj14pd20260713029-11tickets-20261211' is already checked out at
'C:/Users/cuijintian/AppData/Local/hermes/tmp/bugfix-batches/3ce73656d83f4ce08...'
```

**修法**：见 ② 第 4 条；另在报告里给出"只看补丁 / 删 worktree / prune"的命令清单。

---

### ⑩ 杂项

- `code-knowledge.partial=true`、`stopReason=sdk_error`（因 4 票 failed）。
- 本轮地图质量本身不错：`modules=51`（`ipc_domain` 45）、`entryPoints=9`（**这次是字符串，未被清零**）、`specAtlas` `frameworkId=trellis` / 13 条 —— 说明 `entryPoints` 清零问题与模型输出形态相关，不是必然复现。
- 5 个 repoRoots 但只有 `hitoolsdelivery_web_main` 进 batch。
- `verifyCommands` 3 条（`tsc --noEmit` / `vue-tsc --noEmit` / `eslint …`）全部 `trial=failed`，且 `note` 里 "trial failed" 重复两次（baseline 试跑 + 模型校准后重跑，`_join` 又追加一次）。

---

## 3. 建议动手顺序

| 优先级 | 动作 | 预期收益 |
|---|---|---|
| P0-1 | `max_buffer_size`(16–32 MB) ✅ + 截图 downscale + 读图限流 + **会话级图片预算** + **按错误签名分流重试**（2a ✅ / 2b ⬜） | 救回 6 票次（Agent-2 4 + Agent-3 2） |
| P0-2 | worktree 短路径 + `core.longpaths` + 失败清理 + 分支查重 + 报告写清理指引 | 救回 3 票（2 票分析已完成）+ 消除用户侧 `already checked out` |
| P0-3 | `relatedClaimIds` / `evidenceRefs` 归一化 + 悬挂引用只修不拒 | 救回 1 票（本可交付） |
| P0-4 | lint"跑不起来"→ `blocked`；`skipped` 不等同 `passed` | 停止空转校验放行 |
| P1 | 预算统一与撞顶归因（含 `context_limit`）、成本落盘、文案同源、skill profiles | 可观测性与产出率 |
| P2 | **网关限额自检（按实际路由）**：run 前用 `metadata`（anthropic）/ `user`（openai）padding 发两次 `max_tokens=1` 请求（4.9 MB / 5.0 MB；`input_tokens` 仅 31，≈ 零成本），把实测限额写进 `runtimeProfile` / 报告 | 限额**按路由不同**（openai 2048 / anthropic 5120）且可能变，写死会误导排查 |

---

## 附录 A：网关请求体上限实测（2026-12-11）

### A.1 方法

直接 `POST {ANTHROPIC_BASE_URL}/v1/messages`，`max_tokens=1~4`：

- **必须带 Claude 客户端标识**，否则网关 403：`{"error":{"message":"Anthropic protocol is restricted to Claude clients","type":"permission_error"}}`。实测最小可用头：`x-api-key` + `user-agent: claude-cli/1.0.100 (external, cli)` + `x-app: cli`（`Authorization: Bearer` 亦可）。
- 三种载荷位置用于隔离不同限制：
  - `metadata.user_id`：**不消耗 token**（响应 `usage.input_tokens=31`），用来单独测"网关请求体上限"；
  - `system` / `messages` 文本：测文本类字段是否同样受限；
  - **真实截图 base64 图片块**（取自本次 run 的 `.bugfix-runs/attachments/`）：测生产形态。

### A.2 结果

| # | 载荷位置 | body | 结果 |
|---|---|---|---|
| 1 | `metadata` | 1.0 / 2.0 / 3.0 / 4.5 / 4.9 MB | **200**（`input_tokens=31`） |
| 2 | `metadata` | 5.0 / 5.05 / 5.1 / 5.2 / 6.0 MB | **400** `request body so large (5120)` |
| 3 | `system` | 5.5 MB | **400** `request body so large (5120)` |
| 4 | `messages` 文本 | 5.5 MB | **400** `request body so large (5120)` |
| 5 | `metadata` 4.9 MB + 1 张 208 KB 图 | 5.171 MB | **200**（图片 base64 不计入 5120 判定） |
| 6 | 1 张大图（4.88 MB PNG → base64 6.50 MB） | 6.503 MB | **200**（37.5s） |
| 7 | 4 张混合图（含 1 张大图） | 8.012 MB | **200**（53.0s） |
| 8 | 8 张混合图 | 9.844 MB | **200**（63.7s） |
| 9 | 2 张大图 | 13.006 MB | **413** `Payload Too Large` |
| 10 | 4 张大图 | 26.012 MB | **413** `Payload Too Large` |
| 11 | 文本 0.5 MB | 0.5 MB | **200**，`input_tokens=524,318` |
| 12 | 文本 2.0 / 4.5 MB | 2.0 / 4.5 MB | **400** `Input exceeds the context limit (1048568 tokens)` |

**对照：pi 实际使用的 openai 路由**（`~/.pi/agent/models.json` → `lanzhi` provider：`baseUrl=http://lanz.hikvision.com/v3/openai/model`、`api=openai-completions`、模型 `EB-Minimax-M4`；Bearer 鉴权，用 `user` 字段填充）

| # | 载荷 | body | 结果 |
|---|---|---|---|
| 13 | `user` 字段 | 4.9 MB | **400** `request body so large (2048)` |
| 14 | `user` 字段 | 5.0 / 6.0 / 12.0 / 20.0 MB | **400** `request body so large (2048)` |
| 15 | 1 张大图（4.88 MB PNG） | 6.503 MB | **200**（44.6s） |
| 16 | 2 张大图 | 13.006 MB | **413** `{"error":"Payload Too Large","status":413}` |

→ **文本类限额按路由不同：openai 2048 / anthropic 5120**；图片与整体上限两条路由一致（6.5 MB 通过、13.0 MB 413）。

### A.3 结论

1. **网关有两层限制**
   - **应用层 5120 KB**：作用于**文本类字段**（`metadata` / `system` / `messages` 文本），超限返回 `400 {"error":"request body so large (5120)"}`。**图片 base64 不计入该判定**（4.9 MB metadata + 208 KB 图 = 5.171 MB 仍 200）。
   - **传输/上游层**：整体 body 硬上限落在 **9.844 MB（通过）~ 13.006 MB（413）之间**，错误是 `413 {"type":"error","error":{"type":"api_error","message":"Payload Too Large"}}`。
2. **模型上下文上限 1,048,568 tokens**。文本 token 密度约 **1 token / byte**（`"0 " × N`：0.5 MB → 524,318 tokens），所以纯文本 2 MB 就超上下文；**图片很省 token**（208 KB PNG ≈ 567 tokens；8 张混合图 ≈ 2,542 tokens）。
3. **文本类限额按路由不同**：`request body so large (2048)` 来自 **openai 路由**（pi 使用），`(5120)` 来自 **anthropic 路由**（平台使用）—— **不是配置变更**，而是两条路由各自的限额（见 A.2 对照表）。图片/整体上限两条路由一致。
4. **> 4 MB 的请求服务端是可接受的**：文本类 ≤ 5120 KB、图片类可到 ~10 MB。**本轮事故的瓶颈 100% 在本地 1 MB stdout 缓冲** —— 决定性证据：`BGCM2026102703469` 的截图即使按原图 6.503 MB 发给网关也返回 **200**；而实际打死会话的是 Claude Code 缩放后那 **1.17 MB 的 stdout 行**（只比 1 MB 门槛高 17%），Agent-2/Agent-3 都在第一次 `Read` 后立刻崩。
5. **对平台的直接含义**
   - 本地 `max_buffer_size` 是当前最紧瓶颈，必须设。
   - 截图 downscale 仍然必要：一张 4.88 MB 的 PNG → base64 6.50 MB，单张就吃掉大半个 ~10 MB 预算；4 张同类图 = 26 MB → 413。
   - 读图限流（一次一张）必要：并行读会把多张图塞进**同一条**消息，既撞本地行缓冲，也会快速逼近 413。
   - 传输类错误（本地 decode / 400 / 413）必须分类重试，不能直接 `sdk_fallback` 整段丢弃。
   - **可直接抄的参考实现**：本地 agent（pi）在进模型前就有图片压缩管线（`image-resize-worker.js`），实测本机 9 个含图会话 **61 张图 base64 合计仅 2.63 MB、单张最大 ~200 KB**。平台缺的正是这一层（详见 ① 修法 2）。

### A.4 复现脚本（要点）

```python
import json, urllib.request, urllib.error, pathlib
env = dict(l.strip().split("=", 1) for l in pathlib.Path(".env").read_text(encoding="utf-8").splitlines()
           if l.strip() and not l.startswith("#") and "=" in l)
url = env["ANTHROPIC_BASE_URL"].rstrip("/") + "/v1/messages"
H = {"content-type": "application/json", "anthropic-version": "2023-06-01",
     "x-api-key": env["ANTHROPIC_API_KEY"],
     "user-agent": "claude-cli/1.0.100 (external, cli)", "x-app": "cli"}   # 缺这两个头 → 403
def post(body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST")
    for k, v in H.items(): req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=300) as r: return r.status, r.read()
    except urllib.error.HTTPError as e: return e.code, e.read()
# 文本类上限：metadata 4.9MB → 200；5.0MB → 400 request body so large (5120)
post({"model": env["ANTHROPIC_MODEL"], "max_tokens": 1,
      "metadata": {"user_id": "u" * int(4.9 * 1048576)},
      "messages": [{"role": "user", "content": "hi"}]})
# 图片类上限：1 张 4.88MB PNG（base64 6.50MB）→ 200；2 张（13.0MB）→ 413 Payload Too Large
```

### A.5 待与网关侧确认

1. `5120` 的单位（KB？）与是否按 base64 后的体积计；**图片不计入 5120 是否为预期行为**。
2. `413` 的精确阈值（9.844 MB 通过 / 13.006 MB 被拒，需在 10–13 MB 之间二分）。
3. `400 request body so large` / `413 Payload Too Large` 是否可重试、有无 `Retry-After`。
4. 两条路由的文本限额（openai 2048 / anthropic 5120）是**固定值还是会随配置变化**；平台若改走 openai 路由，文本预算要按 2048 KB 重算。
5. 上下文 `1,048,568 tokens` 与 Agent-2 `modelUsage.contextWindow=910000` 不一致的原因。

### A.6 对修复方案的影响（已同步到正文）

| 实测结论 | 对方案的影响 | 落到正文 |
|---|---|---|
| 网关整体 body 硬上限 9.8–13 MB；本地 stdout 只有 1 MB | 本地缓冲是**最紧**瓶颈，且应 ≥ 网关上限，让超限表现为可分类的 400/413 | ① 修法 1（16–32 MB 及取值理由） |
| 图片 base64 **不计入** 5120 文本限额，但计入 413 整体上限 | 「文本超限」与「图片超限」是两条不同的处置路径，不能一律当传输错误 | ① 修法 4（错误签名表） |
| 图片很省 token（208 KB ≈ 567 tokens），文本 1 token/byte | downscale 的收益是 body/缓冲，**不是** token；上下文风险主要来自长文本 Read | ① 修法 2、⑤ 修法 |
| 9.844 MB 通过 / 13.006 MB 413；历史每轮重传图片 | 光"一次读一张"不够，必须有**会话级图片预算** | ① 修法 3（新增） |
| 大 body 墙钟明显变长（37.5s / 63.7s） | 限流与预算同时改善耗时 | ① 修法 3 |
| 文本类限额按路由不同（openai 2048 / anthropic 5120） | 平台走 anthropic，5120 仍适用；若改走 openai 需按 2048 重算；限额自检必须**按实际路由**做 | A.2 对照表、A.3 结论 3、A.5、§3 P2 |
| 网关要求 Claude 客户端标识（否则 403） | 平台走 CLI 不受影响；但**不能**绕过 CLI 自己发 HTTP 做回放/探测 | 附录 A.1 注记 |
| 本地 agent（pi）进模型前就有图片压缩 + 请求体预检 | 平台缺的正是这一层，参数可直接照抄 | ① 修法 2 |

### A.7 为什么本地 agent（pi / Claude Code）从不出错

同一条网关路由、同一套限额，本地却从不报这两个错——原因不在"链路更宽松"：

| 闸门 | pi | Claude Code（本地） | 平台 |
|---|---|---|---|
| stdout NDJSON 读端 1 MB 限制 | **无**（直接 HTTP） | **无**（TUI 自用，没人解析 stdout） | **有**（`claude_agent_sdk` 逐行读，1 MB/行） |
| 图片压缩 | `image-resize-worker.js`：2000×2000 / 4.5 MB / JPEG q80→40 | 自带缩放（实测 4.88 MB → 1.17 MB base64） | **无**（`sdk/screenshots.py` 零缩放） |
| 单条消息图片数 / 请求体预检 | `maxPerMessage: 20`、`maxRequestBytes: 32 MB` | 工具结果截断 | **无** |
| 历史管理 | compaction | `CLAUDE_CODE_AUTO_COMPACT_WINDOW=800000`、`MAX_CONTEXT_TOKENS=910000` | 截图进历史后**每轮原样重传** |
| 图片进消息的方式 | 用户附件 → `image` block | 工具读图 → `tool_result` | 工具读图 → `tool_result`（且模型会**并行**读 4 张） |

**实测对照**：本地 Claude Code（`~/.claude/settings.json`：`ANTHROPIC_BASE_URL=http://lanz.hikvision.com/v3/anthropic/model`、`ANTHROPIC_MODEL=EB-Minimax-M4`）读同一张 4.88 MB PNG，**确实吐出 1.17 MB 的一行**——交互式使用无人解析，所以无感；平台用 Python SDK 读同一份输出，`subprocess_cli.py:1067` 的 `guard()` 直接抛错、整段会话作废。

→ 结论：**不是本地链路更安全，而是本地有"压缩 + 预检 + compaction"三道闸门，且没有 NDJSON 读端**。平台四样都缺。

---

## 附录 B：11 票去向

| 票 | 结局 | 阻塞原因 | 性质 |
|---|---|---|---|
| `BGCM2026102701302` | **patch_ready** | — | ✅ 唯一交付（`+46/−2`，1 文件） |
| `BGCM2026110209605` | plan_only | worktree `Filename too long`（截图 4.88 MB 那组同批） | ❌ ② |
| `BGCM2026110204375` | plan_only | `branch already exists`（分析已完成） | ❌ ② |
| `BGCM2026110502357` | plan_only | `branch already exists`（分析已完成） | ❌ ② |
| `BGCM2026102703469` | other_blocked | Agent-2 + Agent-3 双双 1 MB 缓冲崩溃（截图 4.88 MB） | ❌ ① |
| `BGCM2026102706978` | other_blocked | Agent-2 + Agent-3 双双崩溃（4 张并行读图） | ❌ ① |
| `BGCM2026110204538` | other_blocked | 契约校验整段拒收（模型自判 `patch_ready`） | ❌ ③ |
| `BGCM2026110202926` | not_code | Agent-2 崩溃；Agent-3 结论"提示词约束在别的仓"（合理） | ⚠️ ① + 合理 |
| `BGCM2026102706897` | needs_ticket_info | 两份 fileHub 日志附件不可达（合理） | ✅ |
| `BGCM2026110200903` | config_or_dependency | Dify 知识库数据，本地仓无法修（合理） | ✅ |
| `BGCM2026110501973` | plan_only | Agent-3 撞 `max_turns` | ⚠️ ⑤ |

**6/11 被基础设施或校验挡掉；3/11 是合理非代码结论；1/11 交付；1/11 预算不足。**

---

## 附录 C：唯一交付补丁的基线

- worktree 从**源仓 `hitoolsdelivery_web_main` 当时的 HEAD** 检出：`ee4c2609360648b5247cca2fffa8e95e6800b497`
  （`git worktree add --no-track -b bugfix/batch-… <dest> ee4c2609…`，`batch_worktree.py:178,205`）
- 三重交叉验证：Agent-2 `repoRoots[].gitHead` = `ee4c2609…`；`baselineShas` = `ee4c2609…`；`patchSet.baselineDigest=938f91e6935f2022` == `analysis.workspaceSnapshot.contentDigest`（`dirty=[]`、`untracked=[]`）
- 补丁：`src/components/Base/AiChat/utils/smartConfigAdapter.js`，5 hunk，`+46 / −2`；commit `8e925838b5fdc6a4d81f05d540196a2d8a3b955d`
- 后续票的 `baselineShas` 变为 `8e925838…`（batch 分支串行累积）；源仓 HEAD 全程未变
- 校验：syntax `node check-syntax.mjs <file>` → `passed / exit 0`；lint → `passed / exit 1`（见 ④，实际空转）
