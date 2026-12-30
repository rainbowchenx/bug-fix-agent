# 实测交付包索引

| 批次 | 仓库中的原始交付包 | 关联评估 |
| --- | --- | --- |
| 早期样本 | [缺陷样本及业务分析](../业务缺陷分析.zip) | 历史资料，与下列批次分别使用 |
| 2026-11-16 | ~~`runs-2026-11-16/bugfix-runs-2026-11-16-交付包.zip`~~（**未纳入本仓库**；评测正文仍保留结论） | [三项目评估](agent3/reviews/2026-11-16-three-agent-real-project-assessment.md) |
| 2026-11-17 | ~~`bugfix-runs-2026-11-17-交付包.zip`~~（**未纳入本仓库**；SHA256 见对应评估文） | [三项目评估](agent3/reviews/2026-11-17-three-project-real-run-assessment.md) |
| 2026-12-25 / 2026-12-28 | [LED Tool 运行日志三次运行（已脱敏）](company-pilot/2026-12-28-led-tool-run-logs-desensitized.zip)（1312 KB，SHA256 `b3a6ca8871e2c5e05fef77fca9425a805f50f328a37ef523a0ab1812e6fad3b7`） | 前两次上下文超限未交付；第三次为 2 票 run（含 r1/r2 续跑）。脱敏规则与移除清单见包内 `SANITIZE-README.md` |
| 2026-12-29 | [LED Tool 7 票 run 运行日志（已脱敏）](company-pilot/2026-12-29-led-tool-run-logs-desensitized.zip)（1930 KB，SHA256 `3e1fffce1af323c1cb41daf17bb26023dfa7f9fe3808f0297bcf3cd1aa8954f0`） | 7 票 run r1 与反馈表续跑现场：r2 重算 4 票中 3 票已落盘，第 4 票在改码准备阶段因批次 worktree 残留改动（`Batch worktree has unfinished changes`）整批中断。脱敏规则与移除清单见包内 `SANITIZE-README.md` |

大体积 ZIP 不随 git 分发。需要原始交付包时从当时离线备份取回，并核对评估文中的校验值。书面结论以 `agent3/reviews/` 为准。
脱敏归档只保留日志与结构化产物，原始缺陷包仍不入库。
