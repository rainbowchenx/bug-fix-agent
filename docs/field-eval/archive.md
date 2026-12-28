# 实测交付包索引

| 批次 | 仓库中的原始交付包 | 关联评估 |
| --- | --- | --- |
| 早期样本 | [缺陷样本及业务分析](../业务缺陷分析.zip) | 历史资料，与下列批次分别使用 |
| 2026-11-16 | ~~`runs-2026-11-16/bugfix-runs-2026-11-16-交付包.zip`~~（**未纳入本仓库**；评测正文仍保留结论） | [三项目评估](agent3/reviews/2026-11-16-three-agent-real-project-assessment.md) |
| 2026-11-17 | ~~`bugfix-runs-2026-11-17-交付包.zip`~~（**未纳入本仓库**；SHA256 见对应评估文） | [三项目评估](agent3/reviews/2026-11-17-three-project-real-run-assessment.md) |
| 2026-12-25 / 2026-12-28 | [LED Tool 两次运行日志（已脱敏）](company-pilot/2026-12-28-led-tool-run-logs-desensitized.zip)（586 KB，SHA256 `e7114fd69c194120bd7440d7cfd2cac118e7b1b9ae9aea8daf2fb76b2d02d4c0`） | 上下文超限致两次运行均未交付；脱敏规则见包内 `SANITIZE-README.md` |

大体积 ZIP 不随 git 分发。需要原始交付包时从当时离线备份取回，并核对评估文中的校验值。书面结论以 `agent3/reviews/` 为准。
脱敏归档只保留日志与结构化产物，原始缺陷包仍不入库。
