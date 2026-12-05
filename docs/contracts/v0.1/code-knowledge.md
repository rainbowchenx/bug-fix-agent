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
| `defectCodeMatches[]` | per-ticket soft start | **核心交付** |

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

`source`: `codegraph` \| `grep` \| `heuristic` \| `claude_md`

默认只为 pool ∈ {strict, locatable_only, needs_info} 写匹配。

## 逐票调查交接

`defectCodeMatches` 逐票保存事实、检索范围、待确认问题和下一步。`investigationStatus=complete` 表示本轮调查已交付可复用的证据、工具观测范围或具体反馈问题。根因由 Agent3 结合当前票面判断。按簇调查时，各组复用先生成的仓库地图。`investigationRuns` 记录各组范围、来源、缓存键、预算和账单。
