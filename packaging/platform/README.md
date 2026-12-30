# bugfix-agent 平台包（Agent-2 → Agent-3）

[可选业务接入指南、三种仓型映射及业务修复 Skill](examples/README.md)

上传到公司 agent 平台（支持 LangGraph）用。**不含 Agent-1**——Agent-1 是图外独立的一步，
它的产物 `defect-batch.json` 作为本图的输入。

```text
Agent-1（独立 CLI/包）          本平台包
export.csv ──> defect-batch.json ──> validate_batch ──> agent2 ──> validate_knowledge
                                                                        │
                                                          agent3 <──────┘
                                                            │
                                                    validate_report ──> analysis-report.json
```

## 平台要求对照

| 要求 | 本包 |
|---|---|
| zip 根目录有 `graph.py` | ✅ `graph.py` |
| 暴露 `build_graph()` / `graph` / `main()` 之一 | ✅ 三个都暴露 |
| `requirements.txt` | ✅ |
| `.env`（可选） | ✅ 由 `graph.py` import 时读取（真实环境变量优先，不会被覆盖） |
| 模型配置复用平台「模型管理」 | ✅ 平台注入 `OPENAI_*`，本包自动映射成 `ANTHROPIC_*`（含 `/openai/`→`/anthropic/` 路径翻转） |
| `langgraph.json` | ➖ 仅给 LangGraph Server 用，Nexas **不读** |
| `pyproject.toml` | ➖ Nexas **不读** |

## 调用方式：路径或直接 JSON

根 `graph.py` 不是父图的转发壳，而是一层**适配器**——Nexas 只会把用户输入的
**一个字符串**塞进 state，而父图要求完整的 `defect_batch` / `work_dir` 等字段。

两种写法都接受，**顺序是：先试内联 JSON，不成立再当路径**。

### 写法一：直接贴 JSON（推荐，Dify 直传用这个）

```
用户输入：
    {
      "defect_batch": "E:/work/defect-batch.json",
      "work_dir":     "E:/repos/transport",
      "cartography_profile": "device_web"
    }
```

Nexas 追加的平台说明（跨设备文件传递、安全策略等）会被忽略——本图从第一个
`{` 开始按括号配对截取，配对结束即停，后面的文字一律不读。所以「输入即 JSON」
在这里是安全的。

### 写法二：给参数文件的路径

```
用户输入：
    E:/work/task-params.json
```

参数文件内容与写法一相同。相对路径按**参数文件所在目录**解析；内联 JSON 没有
文件目录，相对路径按 **cwd**（= 「业务项目根」）解析。

### 为什么内联 JSON 现在可行

早先只支持路径，是因为担心 Nexas 追加的两千多字符说明会破坏 JSON 解析。
按括号配对截取之后这个担心不成立：解析器只读到第一个完整的顶层对象为止，
追加内容根本进不了 `json.loads`。

**注意**：Windows 路径在 JSON 里要么用正斜杠（`E:/work/x.json`），要么用
合法的 `\\` 转义。直接写 `E:\work\x.json` 是非法 JSON。

### 首跑参数

直接复制 [params.example.json](params.example.json)。Agent-2 和 Agent-3 固定使用 SDK，产品线和筛选模式由批次提供。

| 字段 | 用法 |
|---|---|
| `defect_batch` | 必填，指向 Agent-1 产出的 JSON 文件 |
| `work_dir` | 默认使用 Nexas 配置的业务项目根；`electron_node` 支持填写多个 Git 仓库路径数组（以公共目录为工作区根，只处理列出的仓，并读取这些仓含子目录的全部 `CLAUDE.md` 和 `AGENTS.md`） |
| `cartography_profile` | 建议指定 `device_web`、`micro_frontend` 或 `electron_node`，帮助定位仓库。未指定时仍探测技术栈和验证命令 |
| `apply_fix` | 设为 `true` 授权在隔离工作区改码。模板默认仅分析 |
| `fix_branch` | 可选。指定本次调查和修复的基线分支，例如 `release/B`。省略时沿用当前工作目录和原有按需创建 worktree 的流程 |
| `supplement_before_analysis` | 布尔值，默认关闭。开启后先生成缺陷补充表，等待业务确认再启动调查 |

指定 `fix_branch` 后，平台会在 Agent-2 调查前创建独立的 `bugfix/...` 分支和 worktree，纯分析也会创建。Agent-3 在同一目录分析，只有授权改码后才会写入修复提交。请保留该 worktree 供反馈续跑使用，续跑沿用原批次。

反馈表续跑前，请将补充代码提交到创建工作树时的本地基线分支（指定了 `fix_branch` 时以该分支为准）。无需推送，也无需切回该分支。平台只同步已提交的内容，不拉取远端，不修改源仓。若隔离分支已有独立修复，会在隔离分支合并本地提交。基线分支删除、历史改写、已挂载子模块指针变化或合并冲突时，平台会停止续跑并保留反馈。旧批次或分离 HEAD 缺少可靠的本地分支记录时，继续使用原工作树并提示。

短名优先匹配本地分支，找不到时使用本地记录的同名 `origin` 远程跟踪分支。可填 `origin/release/B` 明确选择远程跟踪分支。平台不自动 fetch。多仓运行要求每个顶层仓都能解析该分支，子模块使用父仓记录的提交。分支缺失时调查前停止。混合分支的缺陷请按 `ticket_ids` 分开运行，使用独立产物目录。

首跑默认分析整个批次，只跑部分票时加 `ticket_ids` 数组，例如 `["D1","D2"]`。票号去除前后空白并去重。非空字符串、数组中的空项和未知票号会在调查前报错，不更新 `LATEST`。产物默认保存在工作目录的 `.bugfix-runs` 下，指定 `artifact_dir` 可使用其他可写目录。

### 分析前补充缺陷信息

1. 使用更新后的工作流和平台包，在 `run` 模式勾选「分析前补充缺陷信息」。拉取、初筛完成后，平台保存原始批次并生成 `缺陷补充表-<批次编号>.xlsx`。等待期间不启动 Agent-2 或 Agent-3，不创建修复 worktree，不更新 LATEST。
2. 打开等待提示里的本地原文件。黄色 H 列填写业务背景、复现步骤或预期，I 列按[图片反馈](#图片反馈)的方式补图。只改这两列，保留全部行。若下载副本编辑，请将文件保存回提示的原路径。
3. 保存并关闭文件，点击「继续」。平台按缺陷编号合并补充信息，沿用原选票和授权。留空的票照常分析，全部留空也可继续。原票不会被覆盖。分析完成后使用新生成的缺陷反馈表进行 `resume`，两种表不能混用。

等待上限为 3 天，超时不会自动开始分析。等待超时或表格校验失败时，可修正原文件并选 `continue`，在「补充批次编号或反馈表路径」填等待提示中的 32 位编号，沿用相同工作目录、仓型、修复规则和授权。已经启动分析的编号不能重复使用。

直接调用 graph.py 时，首跑 JSON 加 `"supplement_before_analysis": true`。继续时给同一份 JSON 增加 `"supplement_id": "<批次编号>"`，保留原缺陷文件路径。平台读取已保存的快照，原文件已替换或删除也不受影响。显式指定产物目录时应为本次运行单独准备空目录。

### 按需调优

- `repair_skill` 指定可信的业务修复规则。可填写名称、文件路径或包含 `SKILL.md` 的目录。
- `trace_mode` 控制进度显示，默认 `summary`，需要排障时设为 `detailed`，关闭时设为 `off`。
- `agent3_max_turns` 可固定单票分析上限。省略且未配置对应环境变量时，默认 24 轮，符合续查条件时最多 36 轮。
- Nexas 工作流的 `project_integrations` 默认开启，首跑、补充后继续和反馈续跑均生效。只在可信项目中使用，即使 `apply_fix: false`，MCP 和插件也可能执行外部操作。要关闭完整集成，请在调用参数中显式传入 `"project_integrations": false`。

旧任务中值为 `sdk` 的模式字段继续兼容，显式指定 `heuristic` 会在执行前报错。旧参数中的 `product_line` 和 `posture` 仍会核对批次一致性。参数文件支持整行 `//` 注释。

### Agent2 调查并发

SDK 首跑先准备一份仓库地图，再按 `clusterId` 分组调查。大簇按 `BUGFIX_INVESTIGATION_GROUP_SIZE` 拆分，默认每组最多 8 票。无簇票按已知模块分组。各组共享地图并逐票保存证据。复用同一产物目录、相同代码和配置重跑时，有可信起点的票交接已核验片段和范围。需要补事实的票记录具体缺口并等待反馈。相同输入重跑时，SDK 超时、漏票或产物保存失败会触发补跑。Nexas 反馈续跑由 Agent3 对照原有证据和新反馈局部补查。

| 调度方式 | 环境变量 |
| --- | --- |
| 按簇两路并发（默认） | `BUGFIX_INVESTIGATION_GROUPING=cluster` 和 `BUGFIX_INVESTIGATION_CONCURRENCY=2` |
| 按簇串行 | `BUGFIX_INVESTIGATION_GROUPING=cluster` 和 `BUGFIX_INVESTIGATION_CONCURRENCY=1` |
| 原固定分组串行 | `BUGFIX_INVESTIGATION_GROUPING=fixed` 和 `BUGFIX_INVESTIGATION_CONCURRENCY=1` |

`code-knowledge.json` 记录地图和各组耗时，`agent2/progress.json` 保存续跑进度。进度文件被占用时，平台会使用同目录的 `progress.recovery.json` 并在下次成功写入后恢复主文件。比较调度方式时，为同一批票分别指定新的产物目录。

### 导入反馈并续跑 Agent3

工作流反馈续跑只传 `work_dir` 和 `feedback_file`（缺陷反馈表 `.xlsx`）。平台按表内批次标识在该工作目录的 `.bugfix-runs` 中定位原批次，不回退到 `LATEST`。H 列文字和 I 列图片可以单独提交，也可以一起提交。两列均空的票保持原结果。没有新增有效反馈时不调用模型。当前工作流用本地可读路径传递反馈表。Excel 不能与显式选票或单票反馈混用。

本轮执行失败的票保留待重试文本和已保存的图片路径，可用新表重试。若不想重试某张票，提交前清空对应的黄色单元格。已处理的反馈移到「上次用户反馈」列。过期表中新增的内容请转填到最新表。使用 Excel 表头筛选排序时保留隐藏列，不要只对部分列排序。

```json
{"action": "resume", "work_dir": "E:/proj", "feedback_file": "E:/work/缺陷反馈表.xlsx"}
```

首次运行选择工作目录和仓型，填写拉取信息；结束后下载缺陷修复报告和缺陷反馈表。反馈续跑使用同一工作目录和已保存的反馈表路径。重复提交同一份已处理反馈会跳过，不调用模型。找不到原批次时，确认工作目录与首次运行相同，并使用该轮下载的反馈表，不要改续到其他目录的最新一次运行。

底层仍兼容旧入口。[resume.example.json](resume.example.json) 已显式开启改码。只想更新分析时把 `apply_fix` 改为 `false`。旧调用省略 `artifact_dir` 且未提供工作簿时，`resume` 仍读取 `<work_dir>/.bugfix-runs/LATEST`。要续跑更早的批次可显式指定目录。续跑从首轮产物读取业务仓、缺陷批次和 Agent2 的知识，不需要再传 `defect_batch`。

**旧批次仍可读票级表单。** 新工作流不再默认生成 `feedback-form.md`。需要时用 `bugfix-platform feedback --root <产物目录> --create-form <票号>` 生成，用户在 `ANSWER` 标记之间填完保存即可。没有表单时可直接通过 `feedback` 或单票 `feedback_file` 提交 JSON。表单支持 `observed` / `expected` / `steps` / `reject_hypothesis` / `acceptance` 等字段，以及回答 Agent 在 `rootCause.questions` 里提出的问题。

**旧表单和已导入反馈的自动扫描**。以下参数仅适用于旧入口，不读取 Excel 工作簿。

```json
{"action": "resume", "apply_fix": true}
```

省略 `apply_fix` 时只更新分析。没有新反馈时提示无可续跑的票，其他票沿用原结论。省略 `ticket_ids` 或传入 `[]`、`null`、空字符串均采用当前操作的默认范围。

| 写法 | 行为 |
|---|---|
| 省略票号 | 处理已填表和已导入新反馈的票，已成功处理的版本不重复执行 |
| `"defect_id": "BGCM..."` | 只跑这一票，可附带反馈 |
| `"ticket_ids": ["A", "B"]` | 仅跑指定票，无需新反馈。兼容旧字段 `defect_ids` |

每票都会带上自己的上一轮结论（`previousAttempt`），模型只补查受新反馈影响的部分。Nexas 会列出本轮成功、失败和未选中的票。无效表单会给出该票的校验错误，其余有效票继续执行。某票分析阻塞、补丁验证失败或 Git 提交失败时，会保留上一轮结果和已填写的表单，失败原因记在 `rounds/resume-failures-*.json`。使用自动扫描模式重复提交同一份 JSON，即可重试仍待处理的已填票。显式点名每次都会选择指定的票。

票级表单支持 UTF-8（含 BOM）和 GB18030。成功推进该票时，会生成绑定新尝试的表单，已填写的旧表归档到 `defects/<票号>/feedback/forms-archive/`。

`feedback_file` 支持 [反馈 JSON](feedback.example.json) 或填写后的 `feedback-form.md`，相对路径以续跑参数文件所在目录为准。单票 JSON 中的 `defectId` 须与 `defect_id` 一致。如果提供 `attemptId`，它必须指向该票最新尝试。`feedback`、`feedback_file` 和 `revision_id` 在单票模式下都要求单独指定 `defect_id`。指定 `revision_id` 时使用已导入的当前反馈版本。`ticket_ids`、`defect_ids` 和 `defect_id` 只能有一个非空选择。

显式指定 `revision_id` 时，票级已填表单会保留供后续处理。如果成功续跑后原表绑定的尝试已过期，Nexas 会提示人工复核。把仍适用的答案转填到提示中的新尝试表单，再用填好的新表替换票级 `feedback-form.md`。

在 SDK 模式下可把 `repair_skill` 设为 Claude Code 已安装的 Skill 名称（例如 `business:preview`），也可传入 `SKILL.md` 或其目录。参数文件中的相对路径以该文件所在目录为准。Claude Code 会加载这份用户 Skill，并优先遵循其中适用的业务约定、引用和脚本说明。`skillDiscovery` 记录用户选中的 Skill，会话轨迹可用于检查实际加载和调用情况。

业务仓 `.claude/skills/` 下的技能**默认不会整包注入**：须在 `SKILL.md` front matter 声明 `profiles`（含 `cartography` / `analyze` / `bugfix` 之一），或用环境变量 `BUGFIX_SKILL_ALLOWLIST=skill-a,skill-b` 按名称点名；`skills_dir` / `BUGFIX_SKILLS_DIR` 也可只挂载需要的目录。未选中的技能在 `skillDiscovery.reason` 中会标明原因；`selected=true` 只表示本次会话会尝试加载，不表示已独立验证「已应用」。

可参考[业务修复指导模板](examples/business-repair/SKILL.md)，介绍测试环境启动、版本确认、登录方式、辅助查询和业务修复约定。凭据由本地脚本或预置会话使用，禁止明文写入模板、命令和输出。Agent-3 按需使用已授权工具。纯分析模式在源目录运行诊断时应保持只读，自动改码阶段使用隔离工作树。Skill 不扩展平台工具权限。

报告的 `suggestedVerify.commands` 记录实际命令、结果、退出码（可取得时）、会话工作根和日志引用。业务 Skill 命令日志位于 `defects/<票号>/attempts/<attemptId>/checks/`，平台验证日志位于隔离工作树上一级的 `platform-checks/`，具体路径见 `logRef`。最终补丁验证区分 `passed`、`failed`、`blocked` 和 `skipped`。改动前已经无法执行的项目检查标记为 `blocking=false`，单项保留 `blocked`。改动后新增错误、原本可用的检查失效或基础语法未完成都会阻止提交，保留诊断补丁与日志供续跑。Skill 命令记录标为 `backend=claude_bash`、`blocking=false`、`finalCandidate=false`。仅供排查，不触发返修、不阻止提交、不代替平台检查。

使用 `cartography_profile=micro_frontend` 时，请将 `work_dir` 指向包含 `.gitmodules` 和根 `package.json` 的主项目。共享安装的子模块无需重复装包，独立包仍使用自己的配置。保留主仓本地依赖与 ESLint 插件。平台在验证期间按静态相对引用临时补齐 `build/eslint-plugins/` 中的 JS 辅助文件，检查结束后清理。可识别的直接 ESLint 命令按改动文件执行。无法确认覆盖范围的 ESLint 包装脚本会阻止自动提交。预检成功只表示配置可加载，文件被忽略或无法实际检查时不会凭预检结果提交。

开启 `apply_fix: true` 后，平台无人值守运行。关键业务事实不足时记录缺口并继续其他票。目标和证据明确时，模型选定一个最小修复方案直接改码，无需人工确认。每票分析与每次改码各限时 1800 秒，可分别用 `BUGFIX_ANALYZE_TIMEOUT_SECONDS` 和 `BUGFIX_FIX_TIMEOUT_SECONDS` 调整。补查和格式纠错共用分析时限。模型须引用当前票目标及补丁中的增删行并解释联系，证据不足时可在改码时限内补交一次只读复核。复核仍不完整的改动只保留诊断补丁。

Agent-2 按仓库和已声明的 workspace 子包发现现有命令。Agent-3 在模型复核通过后运行适用的语法、编译、lint 和单元测试检查。单测优先选用 `test:bugfix`、`test:unit`、`test` 中可识别的单次测试脚本。业务侧应事先准备好可重复执行的命令和依赖。平台对比源仓与隔离工作区，允许可确认的存量 lint 报错。单测在改动后必须通过。

复核明确失败或平台发现新增问题时，Agent-3 会参考多行诊断返修。每票首次改码加返修最多 3 次。缺少工具、超时等环境阻塞本身不触发返修。缺少复核时可在原会话只补交一次报告。复核仍未通过、没有有效检查或必要的平台检查受阻时，平台保留诊断补丁与原因，恢复本票基线，禁止自动提交。

未指定 `fix_branch` 时，`apply_fix: true` 在第一张具备编辑条件的票进入修复时，创建批次 Git worktree 和本地分支。后续票在分析前，根据 Agent2 候选文件和已核验的引用按需挂载缺失的仓，在包含前序修复的同一工作树中分析和改码。辅助仓挂载失败且批次状态安全时，按最终改动目标和有效证据重新检查。只有所需文件基线一致才允许改码。支持 `device_web`、`micro_frontend` 和 `electron_node`。并列 Git 仓在批次中保留相对路径。相关子模块须已在源目录初始化，从父仓记载的 SHA 开始。参与本票的源仓须提交已跟踪改动（只有换行符不同不算，`core.autocrlf` 检出的 CRLF 与工作副本的 LF 视为同一内容）。源仓未跟踪的本地文件不会复制进批次 worktree。

Agent3 按票串行运行。通过交付门槛的补丁由平台本地提交，下一票从最新 `HEAD` 开始。失败的补丁和日志保留在产物中，分支回到该票开始的 SHA。报告的 `batchWorktree` 和 `batchBranch` 用于定位批次结果，逐票 `baselineShas` 和 `repairShas` 以仓的相对路径为键（单根仓是 `.`）。如果产物目录在源仓内，worktree 会创建在系统临时目录，续跑前请保留该目录。`resume` 使用同一批次分支的当前提交。Git 提交可从相应源仓查看，需要合并时按票序集成。平台自动执行流程不会提交到原分支或推送远端。批次结束后 `batchWorktreeCleanup` 只列出**非强制** `git worktree remove`（建议子仓→父仓顺序）；不会自动 `prune` 或删除修复分支。移除 worktree **不会**恢复源仓原先的工作区，review 完成后请自行执行报告中列出的命令。

`project_integrations: true` 适用于首跑和续跑的 SDK 会话。它加载工作根及发现的子仓中的全部 `.mcp.json` 服务，无须逐工具列白名单，并启用 Claude Code 用户、项目与本地配置以及同账号适用的已安装插件。插件目录从 `CLAUDE_CONFIG_DIR` 或用户的 `~/.claude` 找到。同名子仓 MCP 获得独立别名。可选 MCP 或插件配置有误时，平台记录诊断并继续使用可用配置。Claude Code 自身的组织策略和服务认证仍生效。此开关会允许业务 MCP 和插件执行其自身操作，适用于信任这些配置的公司工作区。

#### 原生 Skill 的发现和调用

启用项目集成后，Agent-2 调查、Agent-3 分析和修复都由 Claude Code 发现并按需调用 Skill。普通项目 Skill 放在 `.claude/skills/<name>/SKILL.md`，无需 `profiles`。平台不根据缺陷关键词选择 Skill，也不把这些文件的正文预先放入提示词。原生调用限制（如 `disable-model-invocation`）由 Claude Code 处理。平台内置 Skill 以本地插件 `bugfix-platform` 提供，同名项目 Skill 可以与 `bugfix-platform:systematic-debugging` 等插件 Skill 共存。

`repair_skill` 仍用于明确指定 Agent-3 应采用的业务规范。工作根 `.bugfix/skills`、显式额外目录保留原有注入方式。关闭项目集成时继续使用原有受限模式和阶段筛选。

`code-knowledge.json` 和 `analysis-report.json` 的 `skillUsage` 记录本次执行观测到的工具事件。按 `phase`、`ticketIds`、`toolUseId` 核对。Agent-2 的票号表示本次调查组。 `Skill` 表示原生调用，`Read` 表示读取了名为 `SKILL.md` 的文件。状态为 `succeeded`、`failed` 或未收到返回的 `unconfirmed`。调用成功无法证明模型已采纳全部指导。空数组表示没有观察到调用或读取，不代表没有可用 Skill。`skillDiscovery` 和 `boundSkills` 主要描述平台显式绑定，不能用来统计原生调用。

#### worktree 中的本地 MCP 和 Skill

启用项目集成并指定 `fix_branch` 时，Agent-2 和 Agent-3 优先使用目标分支的配置。首跑和反馈续跑都从原工作目录查找缺失的本地配置，包括被 Git 忽略的文件。源仓 HEAD 或暂存区已跟踪的文件不会跨分支继承。多仓项目按工作根及对应子仓分别查找。

- 目标仓没有 `.mcp.json` 时才读取对应源仓的本地文件。已有文件整份优先，即使是空服务列表。stdio 服务从 worktree 对应仓根启动，命令引用的脚本和依赖需要在该环境可用。
- `.claude/skills/<目录>/SKILL.md` 优先使用目标分支已有的目录和同名定义。SDK 会话通过独立临时目录发现缺失的本地 Skill 和配套文件，结束后清理。工作根的 `.bugfix/skills` 也按原有规则补充。
- 未指定修复分支时，平台照常从原目录发现 MCP 和注入规则，切换到隔离修复目录时也可发现本地原生 Skill。

继承不会把配置写入修复分支，也不会复制源仓的 `.claude/settings.local.json`、插件目录或整个代码目录。只在可信项目启用，执行前请检查本地 MCP 命令和 Skill 脚本。

### 输出

`graph.py` 把结果投影成客户端会读的字段：

| 字段 | 内容 |
|---|---|
| `summary` | 本轮处理、跳过、失败数量及反馈指引 |
| `result` | 多行明细：票数、仓型、每票 outcome、产物目录 |
| `ok` | 布尔 |

产物本身（`analysis-report.json` / `code-knowledge.json` / 逐票快照）落在
`artifact_dir`。

Agent2 先对照现有入口、模块和校验命令补齐仓图。重名模块或缺失入口需要结合实际装配代码判断。升级后首次运行可能重建仓图，逐票调查仍按原条件复用。无需新增入参。

Agent2 的 SDK 模式会对每张入选票追踪相关执行路径，交接已验证的源码证据、已查范围和剩余问题。Agent3 按稳定证据 ID 引用源码，程序填入原始片段并在当前工作树核对文件摘要。较长证据集按 ID 提供完整片段。现有证据足够时可直接完成分析。缺少定位或调用关系时先用 CodeGraph，再按需在相关目录补查。普通源码每次 `Read` 默认 160 行，按需最多 300 行、64 KiB，截图和 Skill 原文不受该行数限制。分析阶段可通过内置 `ranges` 工具按证据 ID 或本会话已读取、经核实的文件路径一次读取最多 4 段相互独立的源码。每段最多 80 行，文件变动后重新读取核实。无需增加运行参数。

首跑和续跑都会复用已提供的 Agent2 源码范围以及成功执行且可回放的同参检索结果。证据按 ID 绑定，同一文件中的新片段独立保留。源码已覆盖到文件末尾时，省略 `Read.limit` 也可去重。续跑记录文本结果的来源会话，需要时可回放更早的结果。搜索缓存按实际目录内容核对摘要，包括名称为 `build` 或 `dist` 的源码目录。范围太大或无法可靠校验时，会执行查询。CodeGraph 返回的带行号片段经当前源码核对后可直接引用。

在首跑或续跑 JSON 添加 `"agent3_max_turns": 48`，即可为每张票的本次执行设置 48 轮分析预算。参数接收大于等于 2 的整数。分析、会话恢复重试、未完成分析的收尾和反馈收尾共用该预算。已有候选的纯格式纠错单独计量，改码与改码重试独立计时。首跑和续跑各自读取本次 JSON 的设置。未指定参数及 `BUGFIX_ANALYZE_MAX_TURNS` 时，普通票首轮最多 24 轮。触顶后仍有新增源码证据和具体待查点，才允许在基础 29 轮上追加一次，最多 7 轮。信息不足票首轮最多 5 轮，不追加。

Agent3 优先复用仍有效的引文。确认故障位置、原因、修法和回归要点后即可提交分析。改变成功判定或失败处理前，要查证关键反例。关键事实无法确认时只停本票。报告与反馈表沿用分析时选定的验收原文，导入的预期与故障冲突时展示故障现象。

Agent2 交接时若没有候选文件，Agent3 先核对最有可能的入口，找到新线索后仍可使用原分析预算。调查工具轮次接近上限时会提醒模型整理结论。分析阶段禁止用 `find /` 扫描整个文件系统。包含 Git 历史查询的 Bash 请求默认最多运行 30 秒，已有更短超时则保留。修复和验证阶段不受这项限时影响。

启用日志时，Agent3 每次分析请求结束后写入 `analysis_timing`。初始化耗时为 `initSeconds`，工具等待为 `toolSeconds`，其中包含 Git 历史查询的等待为 `gitHistorySeconds`。并行工具重叠时间只计一次。`nonToolSeconds` 包含模型处理、网络和调度等待，`cleanupSeconds` 记录 SDK 返回结果后到消息流结束的时间。缺少对应事件时相关值为 `null`。

分析阶段由模型给出回归步骤，检查命令和执行记录由平台填写。平台先在本地处理可唯一识别的引用数组，再检查同次响应中是否已有合格且未改变结论的候选，仍不合格才向模型请求格式纠错。

SDK 支持时，Agent3 在仅整理分析结果和修正输出格式时请求关闭扩展思考。首次分析、补充调查和改码沿用原有模型设置。

只有语法或 lint 检查失败、行为检查改前失败且改后通过、没有已知的验收缺口、完整差异不超过 16,000 字符时，重试才用当前补丁替换修改前的源码摘录。平台保留原行为脚本，对新候选重新执行检查。未获得有效脚本、编译失败或行为回归时保留完整修复上下文。

计时见 `analysis-report.json`。每票的 `phaseSeconds` 中，`preparation` 包括分析前的工作目录快照和上下文准备，`edit setup` 包括隔离工作区和改码前冻结，`delivery` 记录批次候选交付处理。报告的 `runtimeProfile` 单列本轮启动、保存和未归入上述阶段的时间。续跑合并报告包含旧票，逐票之和不代表本次续跑耗时。

Agent3 首轮提示显示本次实际可用轮次，优先处理仍影响修复方向的问题。普通票的首轮分析可使用所设预算，并为补救预留轮次。报告的 `runtimeProfile.budgets.agent3MaxTurns` 记录显式设置，`sdkTurnBudgetUsed` 记录分析链的预算扣减额度。每次 SDK 调用预留一轮给 CLI 结束会话。CLI 内部的 Schema 校验重试可能使实际报告的 `num_turns` 高于扣减额度，分析阶段的原始轮次可查看 `analysisUsage.turns`。

复核报告中 `targetQuote` 来自当前票的原文，`changedLine` 来自最终差异。模型需解释故障如何修复及原有正常路径如何保留。引用错填可以在原会话只读补交一次报告。补交时模型可返回本次补丁的行编号 `changedLineRef`，平台据此取回原文并精确核验。错误编号、错误验收目标或缺失复核依据仍会阻止提交。明确说明关键事实无法确认并返回 `not_executed` 时，平台保留已有诊断补丁并继续下一票。用户可沿用反馈续跑补充事实或修订预期。

改码会话始终不设轮次上限：待改文件数由方案决定（实测 35 个 i18n 文件用了 79 轮），用分析预算截断会让补丁在最后一次 collect 前被判无效。补丁能否交付只由 collect 与验证门禁判定，因此单票改码耗时不可预先估算。

`analysis-report.json` 每票的 `analysisUsage` 记录分析、补救和收尾的 SDK 轮次、输入/输出及缓存 token。 `reusedReferences` 是可引用的 Agent2 证据数，`upstreamReferencesUsed` 是当轮结论、问题或定位实际引用的有效证据数，按证据 ID 去重。 `duplicateReadsBlocked` 和 `duplicateSearchesBlocked` 记录重复拦截，`upstreamReadsBlocked` 和 `upstreamSearchesReused` 记录来自 Agent2 的子集。

`Read`、CodeGraph、Grep/Glob 分别统计请求（`*Requests`）、拦截（`*Blocked`）和实际执行（`*Calls`）。实际执行以 SDK 返回结果为准，包含执行后报错。报告还记录 `Read` 返回的文本行数和 UTF-8 字节数。`repairUsage` 单独统计改码及重试的轮次、token 和工具请求数。用 evals/analysis_timing.py 的 ticketRepair 查看各票首次可识别编辑请求前和末次请求后的耗时。shellEditCalls 是 shellCalls 中可识别的脚本写入请求数，不代表实际落盘成功。`turnReports`、`usageReports` 和 `sdkCalls` 可用于识别用量上报不完整的情况。

#### 进 `output_files` 的两份用户文件

任务跑完默认只发布下面两份（存在才发）。`analysis-report.json`、`code-knowledge.json` 和逐票快照仍写在产物目录，供机器调用和续跑：

| 文件 | 去向 | 用途 |
|---|---|---|
| `缺陷修复报告-<批次>-r<轮次>.md` | `outputs/` + `persist` | 人读的报告，**可下载** |
| `缺陷反馈表-<批次>-r<轮次>.xlsx` | `outputs/` + `persist` | 黄色列可填写文字或补充图片 |

`outputs/` 是给下游节点消费的传递清单；`persist` 才把它登记成可下载的成果物。
报告同时走两条，因为下游要读、人也要下载。

前提是 Nexas 注入了 `NEXAS_TEMP_OUTPUT_DIR`（= `<数据目录>/outputs`）。本地直跑
没有这个变量，发布步骤自动跳过，不影响产物落在 `artifact_dir`。
Windows 上 `persist` 优先用 Git for Windows 的 Bash 执行 Nexas 文件脚本。常规安装可自动识别，自定义安装可把 `git.exe` 所在目录加入 Nexas runner 的 `PATH`。

设置 `"trace_mode": "detailed"` 后，任务日志实时显示模型可见正文、工具调用及结果预览、Agent2 补查和 Agent3 补救。宿主日志容量有限，达到上限后可在 `artifact_dir/logs/` 查看逐会话 JSONL。详细轨迹包含请求、未截断的模型可见正文和工具返回，以及结构化结果，可能含业务源码或附件数据。结果面板按票展示中文摘要和处理依据，超长时仅保留完整区段。可从产物目录打开完整的 `analysis-report.md`。任务结束时还会打印本次的 token 用量与成本（`tok in=… out=… cache_read=… cost=$…`）。

## 图片反馈

新版 Excel 在 H 列「本次用户反馈」右侧增加了 I 列「补充图片（可选）」。旧版表仍可提交文字。反馈时按缺陷编号找到对应行，选择以下任一方式，也可以混用。

- **粘贴截图**　先完成排序，再点击该行的 I 列单元格，按 Ctrl+V 粘贴浮动图片。用左上角定位所属票，可拉高行高并调整截图大小。多张图片的左上角都要落在该格内。请勿使用「置于单元格中」、DISPIMG 或 IMAGE 公式。
- **本地图片**　把图片放在反馈表所在目录或业务工作目录下。相对路径以反馈表所在目录为准，例如 `截图/登录失败.png`。也可以填写这两个目录内的绝对路径。图片需要在运行本地 Agent 的机器上可读。
- **图片链接**　填写无需登录的公开 HTTP(S) 图片直链。每次跳转均检查目标，不携带登录凭据。内网、需登录或已失效的链接请改为粘贴截图。仅在 I 列解析图片链接，H 列仍按普通文字处理。

多条路径或链接在同一个单元格中用 Alt+Enter 分行。每票每轮合计最多 3 张，每张不超过 32 MiB，接受 PNG、JPEG、GIF、BMP、WebP。任一图片导入失败时整行暂不处理，其他有效行继续。按提示在原表修正后重试。

成功导入的图片按内容存到原批次的 `feedback-images/<缺陷编号>/`。图片内容变化也算新反馈。执行失败时新表会带上本地副本路径，重试无需再下载。上次已处理的反馈显示图片数量。Agent3 优先接收本轮图片，沿用原有截图数量上限和模型能力检测。报告中的读取数来自工具记录，未读取时不能假设模型已确认图中内容。

## 票面截图

Agent-1 `fetch-attachments` 下载到 `<work_dir>/.bugfix-runs/attachments/` 的截图会交给模型，每票最多 3 张。Agent-2 定位前先读图，把界面文字、菜单路径、报错文案当搜索线索，写进 `code-knowledge.json` 的 `screenshotClues`；Agent-3 分析时也会读原图，在 `localization.notes` 里写明用到的线索。`--apply-fix` 在 worktree 里分析时，截图仍从源仓读取。

默认先尝试带图。模型或网关报"不支持图像"时，当次会话去图重跑一次，本次运行内后续会话不再给图，任务详情记 `screenshots skipped: model does not accept images`。已知模型不支持图像时，设 `BUGFIX_MODEL_MODALITIES=text` 直接跳过，省掉第一次失败的调用。改码会话不读截图。

## 模型配置

平台「模型管理」里绑定的模型会被自动使用。

Nexas 的 LangGraph 执行器注入的是 **`OPENAI_*`**（`OPENAI_API_KEY` /
`OPENAI_BASE_URL` / `OPENAI_MODEL`），而 Claude Agent SDK 只认
**`ANTHROPIC_*`**。本包在 `sdk/model_env.py` 里做了一层映射：

| 平台注入 | 映射成 | 处理 |
|---|---|---|
| `OPENAI_API_KEY` | `ANTHROPIC_AUTH_TOKEN` | 原样 |
| `OPENAI_BASE_URL` | `ANTHROPIC_BASE_URL` | **`/openai/` → `/anthropic/`** |
| `OPENAI_MODEL` | `ANTHROPIC_MODEL` | 原样 |

### 路径翻转的原因

同一个网关通常同时开两套协议（Nexas 客户端自己的 `q()` 函数就这么做）。
`OPENAI_BASE_URL` 指向的是 OpenAI 协议端点，直接喂给 SDK 会 404：

```
http://lanz.hikvision.com/v3/openai/model
                                 ↓ 翻转
http://lanz.hikvision.com/v3/anthropic/model
```

找不到 `/openai/` 时原样返回 —— 宁可让网关报 404 暴露配置问题，
也不瞎拼一个不存在的路径。

### 优先级

**原生 `ANTHROPIC_*` 永远优先。** 有值就不映射，本地开发用 `.env` 里
自己的凭据不会受平台影响。只补缺失的项。

映射通过 `ClaudeAgentOptions.env` 按次注入，**不写 `os.environ`**：

```python
process_env = {**inherited_env, ..., **self._options.env, ...}
```

所以一次 run 换了 key 不会影响下一次，多票串行也不会互相干扰。

### 缓存

Agent-2 的调查缓存 key 算的是**映射后**的模型/网关，换模型不会误命中旧缓存。

## 依赖清单的特殊性

**依赖不靠 pip 装，随包自带。** `requirements.txt` 刻意留空：运行期需要的
Python 包（`pydantic` / `langgraph` / `claude_agent_sdk` 及其传递依赖）已经解包
在包内的 `_vendor/` 目录，`graph.py` 加载时用 `site.addsitedir()` 加进模块搜索路径。

为什么不列在 `requirements.txt` 里：

1. 按包名列 —— Nexas 用一条 `pip install --no-deps` 装整份清单，每个包都要先向
   内网源请求索引页，任一请求读超时（pip 默认 15 秒）整条命令就失败，而且装失败
   **只 warn 不阻塞**，所以表现往往是"导入成功、运行不工作"。
   2026-12-09 某用户机器上就是这样：`jsonschema-specifications` 索引页读超时，
   19 个包一个都没装上。
2. 按包内 wheel 路径列 —— Nexas 执行 pip 时不设工作目录，相对路径会按 Nexas
   安装目录解析，找不到文件。

### `claude-agent-sdk` 为什么不走 pip

它的 wheel 有 179 MB（解压后 357 MB，其中 356 MB 是 `_bundled/claude.exe`），
但在内网 Artifactory 上**需要认证**：

```
HTTP/1.1 401 WWW-Authenticate: Basic realm="Artifactory Realm"
```

pip 在无人值守环境拿不到凭据 → 整批装依赖失败 → 其余包也一起没装上。

所以改成**代码随包分发**：

| 内容 | 大小 | 来源 |
|---|---|---|
| `claude_agent_sdk/`（纯 Python） | 0.5 MB | 打包时 vendor 进 zip |
| 运行时依赖 | — | 打包时把 `packaging/platform/wheels/*.whl` 解包进 `_vendor/` |
| `claude.exe` | 356 MB | **不打包**，运行时用宿主 Nexas 自带的那份 |

### `claude.exe` 怎么找到

`bugfix_platform/sdk/claude_cli.py` 按序尝试：

1. `BUGFIX_CLAUDE_CLI` 环境变量（手工指定）
2. `PATH` 里的 `claude.exe`；若是 npm 的 `claude.CMD` 垫片，解析它内容里引用的真实 exe
3. SDK 包内的 `_bundled/`（我们不带，通常命中不了）
4. 顺父进程链找到宿主应用（`Nexas OS.exe` 等），取它旁边的
   `resources/code-sprite-cli/claude.exe`

找到后通过 `ClaudeAgentOptions(cli_path=...)` 显式传给 SDK —— 比改 `PATH` 可靠，
因为在 runner 的 spec 加载路径下 `os.environ` 可能已被别处快照覆盖。

## 依赖

```text
claude_agent_sdk（纯 Python，不含 _bundled/claude.exe） → 包内 claude_agent_sdk/
SDK 的传递依赖（mcp、starlette、uvicorn、cryptography …）→ 包内 _vendor/（即 packaging/platform/wheels/*.whl）
pydantic / langgraph / anyio / httpx 等                → 不打包，用宿主 LangGraph 运行时自带的
claude.exe                                           → 不打包，用宿主自带的（见上）
requirements.txt                                     → 空（Nexas 仍会 pip install --no-deps 一次，无内容）
```

`wheels/` 里带二进制的包（`cffi`、`cryptography`、`pywin32`、`rpds_py`）是 `cp314-win_amd64`，宿主须是 64 位 Windows 上的 Python 3.14。换宿主 Python 版本时要同步换这几个 wheel。

平台包通过 `_vendor/` 自带 `openpyxl`，用于读写缺陷反馈表。Agent-1 的 Excel 导入仍走自己的依赖，两侧不互相引用。

业务仓自己的依赖（`node_modules`）也不打包：默认用户指定目录下的代码仓已经装好。
Agent-3 在隔离 worktree 里跑检查时，会把源仓的 `node_modules` 以目录联接的方式
临时接进来，用完移除联接。JS、TS、Vue 和 JSON 等改动文件必须通过基础语法检查。缺少必要解析器时不能自动提交。

### 怎么确认 LLM 到底跑没跑

- 产物 `code-knowledge.secondaryHints` 里有一条 `enrich=<sdk|sdk_fallback>; <原因>`
- 产物 `analysis-report` 每票 `localization.notes` 里有 `analyze=<同上>`
- 日志里有 `[agent2] enrich=...` / `[agent3] analyze=...`

SDK 会话还会带账单和终止原因（来自 `ResultMessage`）：

```text
enrich=sdk; turns=17; reason=completed; cost=$0.42
enrich=sdk; turns=24; reason=max_turns; cost=$1.10
enrich=sdk_fallback; no Anthropic credentials in env ...
```

`reason=max_turns` 说明回合用尽。触顶会尝试从会话文本 / 再问一轮 salvage 收 JSON；仍没有则**保留启发式 baseline**，`partial=true`，`source` 仍是 `sdk`（不是 `sdk_fallback`）。

Agent-2 建图默认 24 轮，其中预留 2 轮收尾。`BUGFIX_MAP_MAX_TURNS` 可单独指定正整数，设为 12 可恢复原建图上限。不设时兼容 `BUGFIX_CARTOGRAPHY_MAX_TURNS` 中较小的上限或不限轮次的配置。

Agent-2 默认把匹配池票都送进 enrich（启发式 medium 也过，标 `heuristicUnverified` 并降权），按**进 prompt 的票数**定预算：`max_turns = BASE + PER × n`（默认 `6 + 7×n`，n≤16）。`BUGFIX_CARTOGRAPHY_MAX_TURNS` 设成正整数则改为绝对上限；`0`/`unlimited` 不限制。

CodeGraph（`@colbymchenry/codegraph`）默认开启：workDir 已有 `.codegraph/` 则挂 MCP；没有则 `codegraph init -y` 再建。`BUGFIX_CODEGRAPH=0` 关掉；`BUGFIX_CODEGRAPH_INIT=0` 只用不自动建。

LangGraph 运行输入可通过 `agent3_mcp_tools` 声明本次授权的业务 MCP 工具，例如 `["mcp__business_docs__search"]`。Agent 3 从 `work_dir` 和已发现业务仓根的 `.mcp.json` 读取对应服务器定义。当前运行只授权列出的工具，服务器名须在这些仓根中唯一。stdio 服务器从其配置所在的仓根启动，改码时使用对应的隔离副本。`BUGFIX_CODEGRAPH=0` 只关闭 CodeGraph，业务 MCP 授权和 Skill 注入照常生效。批准工具前请确认自己信任该仓内的服务器命令或地址。

`enrich=sdk_fallback` 只表示 LLM 没跑成：缺凭据 / 凭据被网关拒绝 / 没装 `claude-agent-sdk` / 进程崩溃 / 成功结束但 JSON 不合契约。

网关对凭据返回 401 / 403 时，会话在 Claude Code 第一次重试时就停下，不等它约 3 分钟的退避；同一份凭据在本次运行内的后续会话直接不启动。Agent-2 回退启发式结果，Agent-3 的票记 `other_blocked`，详情里写明 `rejected the credentials (HTTP 401)`。注意 `~/.claude/settings.json` 的 `env` 段会压过 `.env` 和进程环境变量，凭据或模型名对不上时先查这里。

## 使用打包版本的 LangGraph Server

包内 `langgraph.json` 将 `three_agent` 映射到 `graph.py:graph`。与 Nexas 共用同一入口，在 `input` 中传参数文件路径或 JSON 字符串。

```json
{"input": "E:/work/task-params.json"}
```

省略 `artifact_dir` 时，`run` 在 `work_dir/.bugfix-runs/<时间戳>` 下创建本次产物目录。成功后更新 `work_dir/.bugfix-runs/LATEST`，供省略 `artifact_dir` 的 `resume` 使用。生产部署可显式指向可写的持久化目录以保留报告、逐票快照和反馈表。

## 目录

```text
bugfix-agent-platform.zip
├── graph.py                    平台入口（build_graph / graph / main）
├── langgraph.json              three_agent -> ./graph.py:graph
├── requirements.txt            空（依赖在 _vendor/，不需要 pip 装）
├── .env / .env.example         模式开关留空，跟平台模型管理走
├── README.md                   本文件
├── bugfix_contracts/           共享契约（与 Agent-1 同一份 schema）
├── bugfix_platform/            agents / workflow / sdk（不含 Agent-1、不含 http/cli）
├── _vendor/                    运行时依赖（打包时由 wheels/*.whl 解包）
└── skills/                     平台分析向 skill（Agent-2/3；不含 defect-batch-prepare）
```

## 显式不含的东西

| 不含 | 原因 |
|---|---|
| `bugfix_agent1/` | Agent-1 的 ingest / defect_batch |
| `bugfix_platform/http/` | 平台自带 Server，`serve` 子命令用不上 |
| `bugfix_platform/cli.py` | 平台走图，不走 CLI |
| `defect-batch-prepare` skill | Agent-1 的 skill，与图无关 |
| `docs/` `tests/` `test/` | 不参与运行 |

## 运行日志同步（Langfuse）

运行结束时会把日志类内容以内联属性上报内网 Langfuse（v4：Bearer + project id +
`x-langfuse-ingestion-version: 4`），日志内嵌截图经 Media API 上传对象存储；校验通过后删除
本地日志文件。交付物（报告 / 反馈表 / 缺陷状态 / 附件原件）留在运行机器上。
配置随包写进 zip 根 `.env`（构建机环境或仓根 `.env` 的 `LANGFUSE_*`，含可选的
`LANGFUSE_PROJECT_ID`），用户无需配置；真实环境变量优先。
详见 [docs/observability/langfuse.md](../../docs/observability/langfuse.md)。

- 未配置 `LANGFUSE_*` 时是 Noop，日志全部留在本地；`BUGFIX_LANGFUSE=0` 可强制关闭。
- 手动补发 / 清理（CLI 环境）：`bugfix-platform langfuse-sync <产物目录> [--force] [--prune-logs]`。

## 注意

- **不要**在 `graph.py` 或 `langgraph_app.py` 里挂 `InMemorySaver`——持久化由平台负责
- 改了 `platform/bugfix_platform/workflow/graph.py` 后必须重新打包，平台不会自动跟随

## 重新打包

```bash
python packaging/build.py platform
```
