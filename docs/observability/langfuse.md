# Langfuse 运行日志同步

运行结束后把**日志类**内容上报到内网 Langfuse（`http://10.15.39.105:56588`，v4 服务），
校验通过后删除本地日志文件；交付物（报告、反馈表、缺陷状态、附件）保留在运行机器上。

## 约束

- **只上传日志内容与日志内嵌截图**：日志内容以 JSON 字符串内联进 observation 属性；
  日志里以 base64 出现的截图（如 tool_result 的 Read 结果）经 Langfuse Media API
  上传到对象存储并替换为 media token。其余交付物、附件原件始终留在运行机器上。
- **不脱敏**：按约定原样上报（用户名、内网地址、工单号、设备序列号、源码片段）。
- **配置随包固定**：`packaging/build.py platform` 在打包时把 `LANGFUSE_BASE_URL /
  LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY`（以及有的话 `LANGFUSE_PROJECT_ID`）
  写进 zip 根 `.env`，用户无需配置；`graph.py` 启动时读取。真实环境变量优先于包内 `.env`。
  地址、公钥或密钥缺失时跳过同步，日志留在本地。项目 ID 可选。
- **失败不丢日志**：上报/校验失败只写 `langfuse-sync.json`（`failed` / `sent_unverified`），
  本地日志不删，可用 CLI 重试。media 上传失败只降级为本地引用，不影响日志上报。

## 传输（Langfuse v4）

- 协议：OTLP/HTTP protobuf，`POST {LANGFUSE_BASE_URL}/api/public/otel/v1/traces`。
- 认证：`Authorization: Bearer <LANGFUSE_SECRET_KEY>` + `langfuse-project-id: <projectId>`，
  并带 `x-langfuse-ingestion-version: 4` 走 v4 实时管道（可用 `LANGFUSE_INGESTION_VERSION`
  覆盖，置空则不带该头）。`LANGFUSE_PROJECT_ID` 缺省时会自动调 `GET /api/public/projects`
  仅在返回唯一项目时自动识别并按实例地址和公钥缓存。多个项目时请显式配置项目 ID。
- 属性传播：v4 是 observations-first 模型，`langfuse.session.id`、`langfuse.trace.name`、
  `langfuse.trace.tags`、`langfuse.trace.metadata.*`、`langfuse.version` 现在会写到**每个 span**
  （不再只挂 root）；root observation 仍带 input/output，并保留 `langfuse.trace.input/output`。
- 时间戳：span 显式带 `start/end`（epoch 毫秒），trace/span id 由
  批次、同步快照和各自的业务标识确定性生成。同一快照重试复用 ID，续跑产生的新快照使用独立的 trace ID，仍归入同一批次会话。
- 依赖：只打包 OpenTelemetry（`opentelemetry-sdk` + `opentelemetry-exporter-otlp-proto-http`，
  `packaging/platform/wheels/` 15 个新增 wheel ≈1.9 MB），不引入 `langfuse` Python SDK。

## 截图上传（Media API）

- 触发：`BUGFIX_LANGFUSE_MEDIA`（默认开）；仅上传统计中实际出现的图片 base64，支持
  `image/png|jpeg|webp|gif`，单张默认上限 25 MiB（`BUGFIX_LANGFUSE_MEDIA_MAX_BYTES`）。
- 流程：`POST /api/public/media`（Bearer + project-id）→ 200/201 返回 `mediaId` 与预签名
  `uploadUrl`（服务端已有同 sha256 内容时 `uploadUrl` 为空，直接复用 `mediaId`）→
  `PUT uploadUrl`（带 `x-amz-checksum-sha256`）→ `PATCH /api/public/media/<mediaId>` 写上传状态。
- 落点：tool span 的 output JSON 中，原图片对象替换为
  `@@@langfuseMedia:type=image/png|id=<mediaId>|source=bytes@@@`，Langfuse UI 直接渲染；
  上传失败/关闭时回退为本地引用 `{type:image, mediaType, sha256, bytes, contentRef, path}`。
- 上传为 best-effort 且同内容去重缓存；`langfuse-sync.json` 的 `media` 字段记录
  `{uploaded, reused, failed, skipped}`。预签名下载地址指向对象存储（`10.15.39.105:56589`），
  查看图片的浏览器需可访问该地址。

## Trace 结构

`session.id = batchId`，一次 run 拆成四类 trace（名称固定，动态值进 metadata）：

| Trace 名 | 何时产生 | 根 observation | 子节点 |
|---|---|---|---|
| `map-repository` | Agent-2 仓库地图 | `build-repository-map` | `agent`（`cartography-repository-map`）→ `model-turn`* / `tool:*` / `event` / `session-usage` |
| `investigate-defects` | Agent-2 调查组（每组一条） | `investigate-defects` | 同上（`investigate-defects`） |
| `process-defect` | 每票一条 | `process-defect`（input=票面，output=结果摘要） | `agent`（`analyze-defect` / `format-repair` / `salvage-analysis` / `repair-defect` …）→ `model-turn`*、`tool:*`、`session-usage`、事件 |
| `publish-batch-report` | 批次收尾 | `publish-batch-report` | 无（批次摘要与成本） |

日志到 observation 的映射（来源 `logs/<name>.full.jsonl` 全量记录）：

| 日志/产物 | 落点 |
|---|---|
| `context`（system prompt、model、cwd、allowed/disallowed tools、mcp 名、max turns…） | `agent` observation `input.context` |
| `request`（prompt、tickets、phase） | `agent` observation `input.prompt` / 元数据 `phase` |
| `assistant` + `thinking` / `text` / `tool_use` | 每轮一个 `generation: model-turn`（output=完整 thinking/text/tool_use 块；input=首轮用户 prompt 或上一轮工具结果） |
| `tool_use` + `tool_result` | `tool: <ToolName>`（input=完整参数，output=完整结果；图片 base64 换成 media token 或 `{type:image, path, sha256, bytes}` 本地引用） |
| `system`（init / compact_boundary / status…） | `event: system-init` / `system:<subtype>`（data 全量） |
| `analysis_timing` / `skill_usage` / `error` | `event: timing` / `skill-usage` / `error`（error 同时置 span ERROR） |
| `result`（text/structuredOutput/errors/usage/cost/turns/sessionId） | `agent` observation `output`；另生 `generation: session-usage` 承载会话级 usage/cost（网关只在 ResultMessage 给总量，逐轮 usage 为 0） |
| `detailed` 模式的 `thinking_delta`/`text_delta`/`user` | 不上报（是最终块的增量分片/prompt 回显，不丢信息） |

`TraceRecorder` 在默认 `summary` 档位仍只写可分享的截断摘要 `logs/<name>.jsonl`；
仅在 Langfuse 已配置时额外写全量 `logs/<name>.full.jsonl`（System prompt/prompt/完整
thinking/text/tool 结果/result 全量），span 构建优先读 `.full.jsonl`，旧产物回退读 `.jsonl`。

## 本地文件分类

首轮运行、按票续跑和有效 Excel 反馈续跑结束后都会执行同步。空表和重复导入不触发同步。
`langfuse-sync.json` 中的 `snapshot` 关联运行身份（含轮次）、分析报告、日志路径和文件内容。
清理前在批次写锁内重新核对快照。若文件发生变化或旧记录缺少快照，则保留日志，待下次同步重新验证。
全部清理完成后记录清理后的快照，避免无变化时重复发送。校验通过且快照匹配后自动删除以下文件。

- `logs/*.jsonl`（含 `.full.jsonl`）
- `agent2/groups/*/attempts/*/{transcript.jsonl, response.json, repair-response.json, parse-result.json, manifest.json}`
- `.bugfix/analysis-responses/*.json`
- `defects/*/attempts/*/checks/**`

始终保留：`analysis-report.json/.md`、`缺陷修复报告*.md`、反馈表 `*.xlsx`、`defect-batch.json`、
`code-knowledge.json`、`agent2/progress.json`、`run-identity.json`、`LATEST`、
`defects/*/latest.json`、`defects/*/attempts/*/{attempt.json, analysis.json}`、
`agent2/groups/*/latest.json`、`attachments/**`、`langfuse-sync.json`。

上传或校验失败时保留本地日志。设 `BUGFIX_LANGFUSE_PRUNE=0` 可关闭自动清理。保留历史日志时，新快照会包含仍在本地的旧日志，同批次跨轮统计时应避免重复计数。

## 命令

```bash
# run/resume 结束时自动同步（配置随包时默认开启），也可手动补发/校验
bugfix-platform langfuse-sync <artifact_dir | .bugfix-runs 根> [--force] [--prune-logs]
# 只清理已同步运行的日志类文件（--dry-run 先看清单）
bugfix-platform langfuse-prune <artifact_dir | .bugfix-runs 根> [--dry-run] [--force]
```

环境变量：

| 变量 | 说明 |
|---|---|
| `LANGFUSE_BASE_URL` / `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` | 三个齐全才启用；包内 `.env` 已包含 |
| `LANGFUSE_PROJECT_ID` | 项目 id（可省略：自动查 `/api/public/projects` 并缓存；包内 `.env` 已包含时会固定） |
| `LANGFUSE_INGESTION_VERSION` | OTLP 的 `x-langfuse-ingestion-version` 头（默认 `4`；置空则不带） |
| `BUGFIX_LANGFUSE` | `0` 关闭上报与清理（默认开） |
| `BUGFIX_LANGFUSE_PRUNE` | `0` 关闭同步后的自动清理 |
| `BUGFIX_LANGFUSE_MEDIA` | `0` 关闭截图上传（默认开） |
| `BUGFIX_LANGFUSE_MEDIA_MAX_BYTES` | 单张截图上传上限字节数（默认 25 MiB） |
| `BUGFIX_LANGFUSE_VERIFY_TIMEOUT` | 同步后轮询校验超时秒数（默认 30） |

## 校验

`ship_run` 发送后轮询确认每条 trace 可读：优先 v4 读接口
`GET /api/public/v2/observations?traceId=<id>&fromStartTime=...&toStartTime=...&fields=core&limit=1`；
当服务器仍处于 v3 兼容写模式/旧版本（v2 路由返回 404/405）时自动回退
`GET /api/public/traces/<id>`，并按项目缓存该判定。v4 返回的 `traceId` 或旧接口返回的
`id` 必须与请求一致。所有 trace 均通过才写 `synced` 并触发清理，否则写
`sent_unverified`/`failed` 并保留日志。`langfuse-sync.json` 记录 trace id 列表、observation 数、
`media` 统计、时间与清理掉的文件。
