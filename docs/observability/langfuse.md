# Langfuse 运行日志同步

运行结束后把**日志类**内容上报到内网 Langfuse（`http://10.15.39.105:56588`），
校验通过后删除本地日志文件；交付物（报告、反馈表、缺陷状态、附件）保留在运行机器上。

## 约束

- **不上传任何文件**：不调用 `/api/public/media`；所有日志内容以 JSON 字符串内联进
  observation 属性。截图等二进制产物始终留在本地产物目录。
- **不脱敏**：按约定原样上报（用户名、内网地址、工单号、设备序列号、源码片段）。
- **配置随包固定**：`packaging/build.py platform` 在打包时把 `LANGFUSE_BASE_URL /
  LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY` 写进 zip 根 `.env`，用户无需配置；
  `graph.py` 启动时读取。真实环境变量优先于包内 `.env`。变量缺任一即 Noop（日志留在本地）。
- **失败不丢日志**：上报/校验失败只写 `langfuse-sync.json`（`failed` / `sent_unverified`），
  本地日志不删，可用 CLI 重试。

## 传输

- 协议：OTLP/HTTP protobuf，`POST {LANGFUSE_BASE_URL}/api/public/otel/v1/traces`。
- 认证：实例为 Langfuse Server 3.185.0，OTLP 端点用 **HTTP Basic（public:secret）**；
  v4 文档里的 `Bearer sk + langfuse-project-id` 在 3.185 上返回 401（已实测）。
- 时间戳：span 显式带 `start/end`（epoch 毫秒），trace/span id 由
  `sha256("bugfix:v1:<batchId>:<unit>:<key>")` 确定性生成，重发幂等。
- 依赖：只打包 OpenTelemetry（`opentelemetry-sdk` + `opentelemetry-exporter-otlp-proto-http`，
  `packaging/platform/wheels/` 15 个新增 wheel ≈1.9 MB），不引入 `langfuse` Python SDK。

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
| `tool_use` + `tool_result` | `tool: <ToolName>`（input=完整参数，output=完整结果；图片 base64 换成 `{type:image, path, sha256, bytes}` 本地引用） |
| `system`（init / compact_boundary / status…） | `event: system-init` / `system:<subtype>`（data 全量） |
| `analysis_timing` / `skill_usage` / `error` | `event: timing` / `skill-usage` / `error`（error 同时置 span ERROR） |
| `result`（text/structuredOutput/errors/usage/cost/turns/sessionId） | `agent` observation `output`；另生 `generation: session-usage` 承载会话级 usage/cost（网关只在 ResultMessage 给总量，逐轮 usage 为 0） |
| `detailed` 模式的 `thinking_delta`/`text_delta`/`user` | 不上报（是最终块的增量分片/prompt 回显，不丢信息） |

`TraceRecorder` 在默认 `summary` 档位仍只写可分享的截断摘要 `logs/<name>.jsonl`；
仅在 Langfuse 已配置时额外写全量 `logs/<name>.full.jsonl`（System prompt/prompt/完整
thinking/text/tool 结果/result 全量），span 构建优先读 `.full.jsonl`，旧产物回退读 `.jsonl`。

## 本地文件分类

同步成功（`langfuse-sync.json` 的 `status=synced`）后自动删除：

- `logs/*.jsonl`（含 `.full.jsonl`）
- `agent2/groups/*/attempts/*/{transcript.jsonl, response.json, repair-response.json, parse-result.json, manifest.json}`
- `.bugfix/analysis-responses/*.json`
- `defects/*/attempts/*/checks/**`

始终保留：`analysis-report.json/.md`、`缺陷修复报告*.md`、反馈表 `*.xlsx`、`defect-batch.json`、
`code-knowledge.json`、`agent2/progress.json`、`run-identity.json`、`LATEST`、
`defects/*/latest.json`、`defects/*/attempts/*/{attempt.json, analysis.json}`、
`agent2/groups/*/latest.json`、`attachments/**`、`langfuse-sync.json`。

清理默认关闭失败保护：`status` 不是 `synced` 不删；`BUGFIX_LANGFUSE_PRUNE=0` 可全局关闭自动清理。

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
| `BUGFIX_LANGFUSE` | `0` 关闭上报与清理（默认开） |
| `BUGFIX_LANGFUSE_PRUNE` | `0` 关闭同步后的自动清理 |
| `BUGFIX_LANGFUSE_VERIFY_TIMEOUT` | 同步后轮询校验超时秒数（默认 30） |

## 校验

`ship_run` 发送后通过 legacy 读接口 `GET /api/public/traces/<id>` 轮询确认每条 trace 可读，
通过才写 `synced` 并触发清理；否则写 `sent_unverified`/`failed` 并保留日志。`langfuse-sync.json`
记录 trace id 列表、observation 数、时间与清理掉的文件。
