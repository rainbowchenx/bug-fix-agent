> 当前生产契约：0.4.0（2026-11-16）。目录保留原文档路径；旧 Agent 产物版本明确拒绝，请重新生成。

# code-knowledge 0.4.0

**Producer:** Agent-2 (cartographer) · **Consumer:** Agent-3 only

| Field | Type | Notes |
|---|---|---|
| `schemaVersion` | string | `"0.4.0"` |
| `productLine` / `workDir` | string | |
| `partial` | boolean | 探测/匹配不完整仍可校验通过 |
| `investigationProgress` | object | SDK 分组调查的阶段计数、停止原因及本次启动和复用票数 |
| `investigationRuns[]` | group records | 本次分组的状态、票数以及原始响应归档所对应的组和调用标识 |
| `generatedAt` | ISO string | |
| `repoRoots[]` | `{ path, gitHead?, fingerprint? }` | 多子仓；`path` 相对 workDir |
| `cartographyProfile` | enum | `electron_node` \| `micro_frontend` \| `device_web` \| `unknown`。由平台入口传入，Agent-2 **不探测** |
| `secondaryHints[]` | string | 含 `enrich=<sdk\|heuristic\|sdk_fallback>; <原因>`，用来判断 Agent-2 到底调用没调用 LLM |
| `techStack` | `{ languages[], frameworks[], notes }` | |
| `architecture` | `{ summary, entryPoints[], modules[] }` | modules: `{ id, path?, role? }` |
| `conventions` | `{ fromClaudeMd[], fromRules[] }` | `fromClaudeMd` 是保留字段，恒为空：CLAUDE.md 只用来判 `codeGraph` / `frameworkId`，正文截取不进产物（文件路径在 `specAtlas.entries`） |
| `boundSkills[]` | string | 本次实际绑定的 cartography skill 名（仓内 / `.bugfix` / `--skills-dir` overlay 在前，包内置在后） |
| `specAtlas` | framework + entries + drDs | `frameworkId` 封闭集或 `unknown`。磁盘有 `.trellis/spec` 时 `entries[]` 追加 `kind=doc_ref` 的目录路径（不抄正文）；Agent-3 按票 Read 命中的 0～2 条 |
| `capabilities` | `{ codeGraph, runtimeVerify }` | |
| `verifyCommands[]` | 检查命令 | 改码后必须通过的语法 / 编译 / lint 命令，由 Agent-2 建图时发现并试跑；Agent-3 交付前在隔离 worktree 上重跑。build 不在内。 |
| `defectCodeMatches[]` | per-ticket soft start | **核心交付** |

### verifyCommands[]

| Field | Type | Notes |
|---|---|---|
| `id` | string | 仓根下为 `kind`（`syntax` / `compile` / `lint`）；子目录或子仓追加 `@<位置>` |
| `kind` | `syntax` \| `compile` \| `lint` | |
| `command` | string | 只允许不改文件的命令。带 `--fix` / `--write`、装包、起服务、build、联网下载（`npx`）、写 git、重定向到文件、内联代码的，契约校验直接拒绝 |
| `repoPath` | string | 与 `repoRoots[].path` 同口径 |
| `cwd` | string | 相对仓根的子目录（workspace 子包） |
| `source` | `script` \| `config` \| `claude_md` \| `model` | 程序从 `package.json` 脚本 / 磁盘配置发现，或模型校准 |
| `trial` | `passed` \| `failed` \| `blocked` \| omit | 建图时在源仓试跑一次的结果。`blocked` = 跑不起来（缺工具、超时、命令会改文件）。模型改过的命令重新试跑 |
| `note` | string | 试跑结论、脚本改写的说明 |
| `files` | string | 非空时执行前把仓内匹配该 glob 的文件显式追加到命令末尾。显式列文件是因为工具对不存在的目录会静默成功 |

判定口径：Agent-3 对改动前 / 改动后各跑一遍，**只有新增的问题才算失败**；比较前去掉行列号，并把输出里源仓 / worktree 各自的仓根路径换成同一占位符（eslint 等打印绝对路径）。两侧都有效执行时，存量 lint 报错可记为通过（备注说明）。失败结果作为复核意见回传给模型重修（与语义复核共用最多 3 轮改码），仍不过则补丁降为诊断补丁、`verifyStatus=failed`。检查跑不起来（缺工具、缺配置、启动失败、超时、非零且无诊断）记为 `blocked`，写进 `suggestedVerify.commands` 和 `suggestedVerify.steps`，**挡自动提交**。子进程 PATH 只临时加入项目 `node_modules/.bin`，不改系统环境、不联网装包。自动提交仅当 `verifyStatus=passed`（至少一项有效检查，且所有适用检查通过或仅有可确认的存量问题）；`blocked` / `skipped` / `failed` 一律保留诊断补丁、不写 `repairShas`。

### defectCodeMatches[]

| Field | Type | Notes |
|---|---|---|
| `defectId` | string | |
| `clusterId` / `title` | ? | |
| `candidates[]` | `{ repoPath, path, symbol?, why, source }` | 可空 |
| `confidence` | high/medium/low | |
| `gap` | `no_path_token_overlap` \| omit | 空候选且票面词与路径无交集时填写；不是分析失败 |
| `investigationDisposition` | `handoff` \| `waiting_feedback` \| omit | 有可交接的起点或已查边界时用 `handoff`。必需的票面事实缺失时用 `waiting_feedback`，同时在 `openQuestions` 写明要补什么。 |
| `investigationRetryable` | boolean \| omit | 由运行时记录。超时后尚未完成、漏票或保存失败时允许在相同输入下自动补跑。 |
| `screenshotClues[]` | string[] | 从票面截图读出的可见线索，形如 `"<截图路径>: <看到了什么>"`（界面文字、菜单路径、报错文案、与预期的差异）。本票截图一张都没读过时，程序清空模型报的线索。Agent-3 会拿到这些线索，但仍要自己读原图核对。 |

`source`: `codegraph` \| `grep` \| `heuristic` \| `claude_md`

默认只为 pool ∈ {strict, locatable_only, needs_info} 写匹配。

## 逐票调查交接

`defectCodeMatches` 逐票保存事实、检索范围、待确认问题和下一步。`investigationStatus=complete` 表示本轮调查已交付可复用的证据、工具观测范围或具体反馈问题。根因由 Agent3 结合当前票面判断。按簇调查时，各组复用先生成的仓库地图。`investigationRuns` 记录各组范围、来源、缓存键、预算和账单。
