> 当前生产契约：defect-batch **0.5.0**（2026-12-10；其余产物仍为 0.4.0）。0.5.0 删掉了下游不读的字段与 `clusters[]`；旧版本产物明确拒绝，请重新生成。

# defect-batch 阅读说明

> 落盘文件名通常是 `defect-batch.json`。  
> 代码 SSOT：`contracts/bugfix_contracts/defect_batch.py`。样例：[`samples/defect-batch.sample.json`](samples/defect-batch.sample.json)。

读这份产物时：**只信 JSON + 校验结果**，不要回查缺陷平台，也不要假设上游会话上下文。

---

## 1. 总体说明

上游把平台原始缺陷（CSV / JSON / 预置 `raw-defects`）做成一份**已筛选、已蒸馏、部分已分簇**的批次包，交给后续步骤。

```text
raw-defects  ──►  defect-batch.json  ──► 后续步骤
                      │
                      ├─ funnel     各池计数
                      └─ tickets[]  全量票（含被筛掉的）
```

三件事要先记住：

1. **`tickets[]` 是全量**。每张原始单都会出现，用 `pool` 表示筛到哪一层。
2. **簇只在票上**。只有 `pool=strict` 的票带 `clusterId`；同簇 = `clusterId` 相同。其它池的 `clusterId` 为 `null`。
3. **默认工作对象是匹配池**：`strict` ∪ `locatable_only` ∪ `needs_info`。  
   `hard_reject` / `security` / `excluded` / `duplicate` **默认不匹配、不分析**。

后续步骤用匹配池票做代码定位或分析报告。旁路池仍留在 `tickets[]` 里，便于统计和人工抽查，不要当可修队列。

---

## 2. 怎么读（建议顺序）

1. 看 `schemaVersion`（当前 `"0.5.0"`）和 `productLine` / `posture`。
   `posture=beta` 表示非 Open/New 已被打进 `excluded`；`alpha` 则状态门更松。
2. 看 `funnel`：先知道这批有多少进了主池、多少被扔掉。
3. 按票工作：遍历 `tickets[]`，用 `is_match_pool(pool)`（或手写三池判断）过滤。
4. 需要「同类缺陷」时，按 `clusterId` 相同把票归在一起。
5. 定位或分析时优先用蒸馏切片 `observed` / `expected` / `steps` 和 `titleTag` / `testModule` / `intent`，不要把整段原始描述当检索词。

---

## 3. 契约字段表

后续步骤以本节 + Pydantic 为准。

**用途：** 缺陷批次产物，供代码定位、分析及更后面的步骤消费。

| Field | Type | Notes |
|---|---|---|
| `schemaVersion` | string | `"0.5.0"` |
| `productLine` | string | 线别 / 批次命名空间 |
| `posture` | `alpha` \| `beta` | beta = 仅 Open/New 进功能漏斗 |
| `generatedAt` | ISO string | |
| `funnel` | `Record<string, number>` | total / strict / locatable_only / needs_info / hard_reject / security / excluded / duplicate |
| `tickets[]` | ticket | **全量**票（含各 pool），按 strict → locatable_only → 其它、再按 expectQuality 排序 |

`clusterId` 完整形态：

```text
{productLine}::{testModule}::{titleTag}::{intent}[::{tokenBucket}]
```

末段 `tokenBucket` 只在簇过肥被再切时出现。

### tickets[]

| Field | Type | Notes |
|---|---|---|
| `defectId` / `title` | string | 必填 |
| `pool` | enum | 见漏斗 |
| `clusterId` | string? | 仅 strict 有 |
| `testModule` / `titleTag` / `intent` | ? | L1/L2/L3 |
| `intentRationale` | string? | 意图理由（见 4.2） |
| `expectQuality` | enum | explicit/inferred/ambiguous/absent |
| `observed` / `expected` / `steps` | string? | 蒸馏切片 |
| `attachmentRefs` | string[]? | 票面截图；`fetch-attachments` 后为 work_dir 相对路径（见 4.5） |
| `sourceDocument` | object? | 原始描述全文与业务列，防复核篡改的原文依据（见 4.6） |
| `inputQuality` | object | 输入质量复核，缺省 `absent` / `uncertain` / `[]`（见 4.6） |
| `reasonCode` / `reasonDetail` | string? | 非 strict 时常有 |
| `status` / `severity` | string? | 透传 |
| `revisionId` | string? | 指向 InputRevision，规则层写 `<defectId>:v0` |

0.5.0 删除的字段（下游不读或与其它字段重复）：`clusters[]`、`intentSource`、`intentConfidence`、`fieldType`、`createdAt`、`duplicate`、`semanticFree`、`priority`、`sourceObserved` / `sourceExpected` / `sourceSteps`、`acceptanceCriteria` / `searchHints` / `hintReasons`。

**禁止字段：** `所属模块` 等闭环字段不得进入契约。

---

## 4. 字段语义补全

### 4.1 `pool`（漏斗）

| Pool | 含义 | 后续步骤默认 |
|---|---|---|
| `strict` | 可修且预期明确（`expectQuality` ∈ explicit / inferred） | **匹配 + 分析**；有簇 |
| `locatable_only` | 可修但预期不唯一 | **匹配 + 分析**；无簇 |
| `needs_info` | 信息缺口（过薄、设计未定、附件缺失等） | **匹配 + 分析**（常走补信息结局） |
| `hard_reject` | 非代码 / SCA+CVE 等硬淘汰 | 跳过 |
| `security` | 标题 `[安全]` 或扫描器语料 | 跳过 |
| `excluded` | 作废 / 不是缺陷；或 beta 下非 Open/New | 跳过 |
| `duplicate` | 重复单 | 跳过 |

### 4.2 L1 / L2 / L3

| 字段 | 层 | 来源 | 缺省 |
|---|---|---|---|
| `testModule` | L1 | 规则归一「测试模块」（剥版本/回归/端别） | `_unmoduled`；语义空模块为 `misc/…` |
| `titleTag` | L2 | 标题 `【】` / `[]` | `_untagged`；`问题描述:` 开头为 `_code_review` |
| `intent` | L3 | 规则层先用启发式关键词；复核后可为 AI 理解 | 仅 strict（及可选 locatable / 复核过的票）有值；否则 `null` |

`intent` 封闭枚举：`ui_layout` · `i18n` · `logic` · `data_wrong` · `perf` · `compat` · `config` · `security_scan` · `crash` · `unclear`。

伴随字段：`intentRationale`。规则管线写下命中的关键词理由；复核改过意图时为复核理由。

缺 `titleTag` / `testModule` / `intent` 时，代码匹配置信度应封顶 **medium**。

> **平台导出上 L1 与 L2 通常就是同一个值。** 标题前缀 `[模块名]` 与「测试模块」列同源，实测五份导出里 `titleTag == testModule` 的比例是 5/5、21/26、19/19、36/37、54/56（96–100%）。因此 `clusterId` 的 `module::tag::intent` 实际是 `module::module::intent`，分辨率只来自 `intent` 这一维。读产物时**不要把 L1/L2 当成两个互相印证的独立证据**；只有括号名与模块列不同时（例如 `[WEB]` 而模块列是 `WEB基础组(正式批)`）L2 才携带额外信息。


### 4.3 `expectQuality`

| 值 | 含义 |
|---|---|
| `explicit` | 有可对照的预期或基线 |
| `inferred` | 标题/预期里能读出「应该怎样」 |
| `ambiguous` | 有对象/现象但预期不唯一 |
| `absent` | 几乎没有可用预期 |

`strict` 只收 explicit / inferred；其余可修票进 `locatable_only`。

### 4.4 蒸馏切片与透传

- `observed` / `expected` / `steps`：从描述模板拆出；可能为空。检索代码时用这些短切片，不要把整份 `sourceDocument.description` 当检索词。
- `status` / `severity`：透传，供姿态与报告；不要当模块路径。
- `reasonCode` / `reasonDetail`：非 strict 时常说明为什么被分流。**复核改池后会被清空**（旧筛因已过期；复核理由记在 review.json，不写在票上）。

### 4.5 `attachmentRefs`（票面截图）

- 来源：`prepare-batch` 从「缺陷描述」里按出现顺序、去重收集图片链接；`blob:hik://` 取不到文件，不收。
- `fetch-attachments --work-dir <dir>` 把图片存到 `<dir>/.bugfix-runs/attachments/<defectId>/NN-<url摘要>.<ext>`，并把对应项改写成 **work_dir 相对路径**（例如 `.bugfix-runs/attachments/PJ-1/01-3f9a2c1d.png`）。
- 下载失败的项**保持 URL**，所以同一票里可能两种形态并存。只有相对路径能读；URL 一律视为未取得的证据，不要描述它的内容。
- 读取时拼 `<work_dir>/<ref>`；下游 `bugfix-platform run --work-dir` 必须指向同一个目录，否则截图会被记成不可用。
- 截图的角色不固定：可能是复现过程、错误的 UI、报错、正确 UI 的对照或设计稿，只能确定它是帮助定位的材料。Agent-1 复核时必须读，但不把对图片的解读写进批次；后续步骤按 `attachmentRefs` 自行读原图。
- 下游怎么用：每票最多 3 张本地截图交给模型。Agent-2 定位前先读图，把界面文字、菜单路径、报错文案当搜索线索，记进 `code-knowledge.defectCodeMatches[].screenshotClues`；Agent-3 分析时同样先读原图，在 `localization.notes` 写明用到了哪张图的什么线索。模型不支持图像时，第一次报错后去图重跑，本次运行内后续会话不再给图，详情里记 `screenshots skipped: model does not accept images`。

### 4.6 `sourceDocument` 与 `inputQuality`

`sourceDocument` 保存原文，供复核和下游对照，不参与漏斗规则。它是蒸馏切片唯一的原文依据：`observed` / `expected` / `steps` 由规则从 `description` 确定性拆出，复核（`apply-review`）不能改这些字段，也不能改 `sourceDocument`。

| Field | Notes |
|---|---|
| `recordId` | 原始记录 id |
| `fieldName` | 原文所在字段，默认 `description` |
| `description` | 原始描述全文，空白原样保留 |
| `sha256` | `description` 的 UTF-8 SHA256 |
| `fields` | 业务列（不默认注入人员字段） |
| `sections[]` | `name` / `start` / `end` / `text`；start/end 为 Unicode 码点，左闭右开 |

`inputQuality` 由复核写入（`review.json` 的 `inputQuality`），规则管线只给缺省值：

| Field | 取值 | 含义 |
|---|---|---|
| `expectedOrigin` | `explicit` / `inferred` / `absent` | 预期结果是原文写明、推断得出，还是没有 |
| `expectedRelevance` | `consistent` / `conflicting` / `uncertain` | 预期与观察到的缺陷是否对得上 |
| `issues` | string[] | 具体问题，例如「描述只说兼容有问题，未说明期望表现」 |

`uncertain` 表示证据不足，不等于一致。

---

## 5. 后续步骤该做什么 / 不该做什么

| 做 | 不做 |
|---|---|
| 先 `validate_defect_batch` 再消费 | 带病 JSON 往下传 |
| 默认只处理匹配池三档 | 把 `hard_reject` / `security` / `excluded` 当可修队列 |
| 用 `testModule` + `titleTag` + `intent` + 蒸馏切片做软定位 | 发明文件路径；用 `所属模块` |
| 空候选可以 `confidence=low` 交出去 | 要求每张票都必须有代码命中 |
| 信息不足时仍给出完整结论（分类阻断即可） | 因旁路池票缺失而失败整批 |

过滤匹配池可用 `is_match_pool(pool)`（`bugfix_contracts`）。

---

## 6. 校验

进出都必须过 Pydantic：`validate_defect_batch`。失败则硬停该步，不得把半成品交给下一步。
