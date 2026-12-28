> 当前生产契约：code-knowledge **0.4.0**（defect-batch 为 **0.5.0**，见 [README](README.md)）。旧 Agent 产物版本明确拒绝，请重新生成。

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
| `conventions` | `{ fromClaudeMd[], fromRules[] }` | `fromClaudeMd` 是保留字段，恒为空：根部 CLAUDE.md / AGENTS.md 用于判断 `codeGraph` / `frameworkId`，指令由 SDK 原生加载，正文截取不进仓图（文件路径在 `specAtlas.entries`） |
| `boundSkills[]` | string | 本次实际绑定的 cartography skill 名（仓内 / `.bugfix` / `--skills-dir` overlay 在前，包内置在后） |
| `specAtlas` | framework + entries + drDs + bindings | `bindings[]` 可含 `kind=test_module` 的[业务模块线索](../../../packaging/platform/examples/README.md)，仅供导航。 `frameworkId` 封闭集或 `unknown`。磁盘有 `.trellis/spec` 时 `entries[]` 追加 `kind=doc_ref` 的目录或入口索引路径（不抄正文），覆盖 `src/<App>/{frontend,backend}` 与直接位于 `spec/` 下的 frontend、backend、guides、shared；Agent-3 按票 Read 命中的 0～2 条 |
| `capabilities` | `{ codeGraph, runtimeVerify }` | |
| `verifyCommands[]` | 检查命令 | Agent-2 发现的项目编译、lint 和单元测试命令。Agent-3 按实际改动范围筛选。build 不在内。 |
| `defectCodeMatches[]` | per-ticket soft start | **核心交付** |

### verifyCommands[]

| Field | Type | Notes |
|---|---|---|
| `id` | string | 仓根下为 `kind`（`syntax` / `compile` / `lint` / `test`）；子目录或子仓追加 `@<位置>` |
| `kind` | `syntax` \| `compile` \| `lint` \| `test` | |
| `command` | string | 只允许不改文件的命令。带 `--fix` / `--write`、装包、起服务、build、联网下载（`npx`）、写 git、重定向到文件、内联代码的，契约校验直接拒绝 |
| `repoPath` | string | 与 `repoRoots[].path` 同口径 |
| `cwd` | string | 相对仓根的子目录（workspace 子包） |
| `source` | `script` \| `config` \| `claude_md` \| `model` | 程序从 `package.json` 脚本 / 磁盘配置发现，或模型校准 |
| `trial` | `passed` \| `failed` \| `blocked` \| omit | 建图时在源仓试跑一次的结果。`blocked` = 跑不起来（缺工具、超时、命令会改文件）。模型改过的命令重新试跑 |
| `note` | string | 试跑结论、脚本改写的说明 |
| `files` | string | 非空时执行前把仓内匹配该 glob 的文件显式追加到命令末尾。显式列文件是因为工具对不存在的目录会静默成功 |

**发现与执行**

- 业务侧准备好依赖和可执行命令。Agent-2 读取仓根、`package.json` 声明的 workspaces 和 `pnpm-workspace.yaml` 的简单 packages 列表。支持普通子目录和单层通配符，跳过递归 `**`。按 `packageManager`、锁文件选择 npm、pnpm、Yarn 或 Bun。Agent-3 只在涉及的仓和子包执行检查。
- 优先采用项目脚本。Vue CLI 默认会写入的 lint 改用 `vue-cli-service lint --no-fix`。根据现有 TypeScript 配置和依赖选择 `vue-tsc --noEmit` 或 `tsc --noEmit`。Vite 和 Electron 不默认执行打包或启动命令。
- 每个包优先选择 `test:bugfix`、其次 `test:unit`、再选 `test` 中第一条可识别的单次测试。支持 `vitest run`、`jest`、`vue-cli-service test:unit`、`node --test` 及少量参数。跳过带前后置脚本、监听或更新快照的测试。模型无法删除或替换已发现的测试命令。脚本静态筛选不能保证测试代码没有副作用，请使用可信、可重复运行的项目测试。
- 保留或新增的改动文件必须逐一通过语法检查。JS 和 TS 优先使用项目解析器，缺少时可使用 Node 提供的对应解析能力。Vue 按主版本匹配编译器检查脚本与模板。JSON 严格解析，JSONC 和 tsconfig、jsconfig 允许注释和尾逗号。缺少解析器、结果漏文件或模板未检查均阻止提交。

**判定与交付**

Agent-3 使用本票冻结基准确认项目命令是否可用。只有确定的工具启动失败且配置和依赖指纹 `trialFingerprint` 仍匹配时才复用试跑记录。探测、超时或旧记录只作参考。基准上无法执行或没有运行到任何测试用例时，记录 `blocked` 和 `blocking=false`，不重复跑候选侧。有效执行的编译和 lint 对比新增诊断。已有失败用例的单测必须在改动后通过。

发现新增问题会带着日志反馈重修，含语义复核失败在内共最多 3 次编辑。修改前可执行、修改后无法执行的项目命令仍阻止提交。自动提交要求最终语义复核明确通过，基础语法完整通过，至少一项有效检查且所有参与判断的检查通过。其余情况保留已有诊断补丁，不写 `repairShas`。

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
