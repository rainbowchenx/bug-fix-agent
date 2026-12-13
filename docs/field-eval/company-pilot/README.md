# 公司业务缺陷实测试点

以部署时锁定的工具提交号为准。本指南按 **`main@e1bdb48`**（含 hitoolsdelivery P0/P1 修复）的正式入口整理；更早试点记录仍保留在同目录 findings 文中。先跑只读批次，再选经人工确认的票验证反馈、补丁和本地提交。

- [Claude Code 执行手册](runbook.md)
- [数据准备与验收清单](data-and-acceptance.md)
- [2026-12-04 hct 运行问题分析](2026-12-04-hct-run-findings.md) — 子模块基线错位、Agent-2 落盘风暴、分析轮次封顶
- [2026-12-04 transport 运行问题分析](2026-12-04-transport-run-findings.md) — 改码状态词表致 3 票重跑、预算预留算错致 2 票 blocked、305 个 MCP 工具只用到 1 个
- [2026-12-11 hitoolsdelivery 运行问题分析](2026-12-11-hitoolsdelivery-run-findings.md) — 本地 1 MB stdout 缓冲致 6 票次整段丢弃、Windows 路径过长致 worktree 失败并残留分支、`relatedClaimIds` 归一化致契约整段拒收；附录 A 含网关请求体上限实测（5120 KB 文本 / ~10 MB 图片）
- [2026-12-12 hitoolsdelivery P0 / P1 问题与修复验收方案](2026-12-12-hitoolsdelivery-p0-p1-repair-plan.md) — 契约纠错与独立计数、自动提交条件、批次隔离及成本核对
- [仓库验收状态](../../architecture.md#验收状态)
