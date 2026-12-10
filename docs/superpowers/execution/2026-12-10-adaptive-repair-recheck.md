# F1～F11 修复复验与剩余风险

2026-12-09 至 12-10 · 本地与远端 review/adaptive-repair 均为 `d0eb1ba`。对照[上次审核](2026-12-09-adaptive-repair-head-review.md)和[实施计划](../plans/2026-12-06-adaptive-repair-plan.md)。本次核对代码、执行离线回归和额外反例。未改运行代码，未重新调用业务仓、真实 SDK 或发布包。

## 结论

三次提交都修复了原问题中的具体路径。按原问题范围，F2～F5、F7、F8 的主要反例通过本地回归。F1、F6、F9、F10、F11 仍有缺口。优先修复 F1 和 F10，再按计划复验。默认维持 off。公共解析和评级问题也影响 off，不能靠关闭路由规避。

| 编号 | 复验结果 | 剩余验收 |
|---|---|---|
| F1 部分 | 不同候选、排除项和问题可合并 | 同键补证丢失，非法置信类型可中断归并，单信封重复票另走收尾 |
| F2 本地通过 | 单消息多对象、分条、围栏及截断可枚举 | G1 核对下游引用和下一轮输入 |
| F3 本地通过 | 正常、收尾和降级过滤显式异票 | 无票号仍依赖调用归属，隔离出处随 G1 核对 |
| F4 本地通过 | null 候选隔离、引用重映射和降级决策保护已有回归 | 不代表任意非法类型均安全，见 F1 |
| F5 主要反例通过 | 跨段引用、同 ID 冲突、问题关闭及 Agent2 收尾拒绝工具已有测试 | G1 观察真实工具和重查次数，补同位置增量 |
| F6 部分 | 显式目录、按仓筛选、结构字段已接线。README 示例可识别硬调查和检查命令 | 无定位候选时 routing.py 传 repos=None，绕过按仓筛选。需将未定归属显式记为待确认，避免误认其他仓检查适用 |
| F7 本地通过 | must_investigate 实际进入 fixed/cluster，forbid_l1 单独限制等级 | G2 核对真实组和跳过原因 |
| F8 本地通过 | 1.2 去除文件名伪检查，收紧模块、归属、重复签名及两侧证据 | G2 保留原九票并补真正 L1/L3，观察漏判和误直交 |
| F9 部分 | 分级前仅检查就绪索引，确需调查才补冷初始化 | Agent3 run/attempt 仍可再次 ensure。按仓记录版本、实际 projectPath、命中与等待，验证切换工作区。不能仅凭调用次数断言重复建图 |
| F10 部分 | 显式错目标已拒绝，字典路径能识别旧目标 | 正式对象丢目标摘要，生产调用未传仓和前置基线，评级函数接受异票基线 |
| F11 部分 | Python 显式补查能把请求、目标和限制送到最终提示并区分缓存 | 禁改和额度需核实际执行。补查异常仍可返回原报告，续跑与各入口未统一，G3/G4 查实际 diff 和旁票 |

分提交说明见 [d02b50b 解析](2026-12-09-head-review-fix-f1-f5.md)、[86f4dd8 分级](2026-12-09-head-review-fix-f6-f9.md)、[d0eb1ba 评级与补查](2026-12-09-head-review-fix-f10-f11.md)。这些记录保留当次测试结果。

## 补充反例与修复要求

以下路径相对 platform/bugfix_platform。反例在当前版本函数级复现，不代表已发生真实误提交。可从项目根目录在已安装开发依赖的环境运行。

### P1 · F1 仍会损失可用证据

```python
import json
from bugfix_platform.sdk.match_payload import find_business_envelope

a = dict(defectId="D1", candidates=[dict(path="a.ts")], openQuestions=["A"])
b = dict(defectId="D1", candidates=[dict(path="a.ts", snippet="B", startLine=17)], openQuestions=["B"])

def parse(*groups):
    return find_business_envelope(structured=None, texts=[
        json.dumps(dict(defectCodeMatches=group)) for group in groups
    ])[0]

print(parse([a], [b]))
print(parse([a, b]))
print(parse([dict(a, confidence=[])], [dict(b, confidence="high")]))
```

1. 分段时问题 A/B 都在，但候选只剩路径。sdk/match_payload.py 的 _union_list 以仓、路径、符号判重，同键后段补入的行号和片段丢失。事实仅按 claim 去重也有类似风险。sdk/analyze.py 的 candidate_index 同样优先保留首次候选。
2. 同一信封内的重复 D1 直接返回两项，tickets_needing_closing 会要求收尾。应先做同样的本地归并，只有真实缺口才用模型。
3. 最后一行抛 TypeError，换成空对象也会抛。非法值进入置信度排名字典前未验证类型。应隔离单字段，保留其他有效项及原始出处。

将以上三种输入及顺序互换、同文件不同范围、截断尾段加入正式工作流。下游须能取回每个有效片段，冲突可查，能本地恢复时不追加 SDK 调用。原始日志仍在不能单独算交接成功。

### P1 · F10 正式回执与字典得到不同结果

```python
from bugfix_contracts.repair import VerificationRun
from bugfix_platform.agents.analyst.verification import classify_runs

r = dict(result="passed", command=["pytest"], exitCode=0, coverage="unit",
         candidateDigest="x", targetCoverage=dict(
             criterionId="T1", targetDigest="old", environment="lab"))
for row in (r, VerificationRun.model_validate(r)):
    print(classify_runs([row], targets=["T1"], candidate_digest="x",
                        target_versions={"T1": "new"}).as_dict())

current = dict(r, defectId="D1", repoPath="r1")
foreign = dict(current, defectId="D2", repoPath="r2", result="failed", exitCode=1)
print(classify_runs([current], baseline_runs=[foreign], targets=["T1"],
                    candidate_digest="x", defect_id="D1", repo="r1").as_dict())
```

- 第一组字典正确得到 V0，正式对象得到 V2 且 deliverable=true。agents/analyst/verification.py 的 _row 对对象只提取 criterionId，丢掉嵌套摘要和环境。AttemptRecord.checks 实际使用 VerificationRun，风险进入正式报告。应完整序列化后统一归一化，补契约往返测试。
- 第二组在评级函数得到 V3。_reproduced 对修改前失败缺票仓过滤，未知环境也可能互相匹配。前后两侧都要核对目标、环境和归属。不能把身份缺失当成身份一致。
- agents/analyst/attempt.py 的 _attach_verification_grade 未传 repo 和 baseline_runs，生产路径缺少按仓校验和前败后过的输入。VerificationRun 忽略未知顶层字段。先让生产者和契约保留归属，再接入评级。上述 V3 反例是函数能力缺陷，不能据此声称当前正式入口已误发 V3。

## 测试和下一次决策

- `python -m pytest -q -rs` 全量 1245 通过、6 跳过、0 失败，228.25 秒。缺本地脱敏 CSV 四项、peitao 仓一项、Nexas 一项。
- 八个相关模块单跑 133 通过，包含在全量中。模块为 tests/platform 下的 test_head_review_parsing、test_cartography_sdk、test_adaptive_route、test_batch3_skill_repo_route、test_localize、test_routing_wiring、test_verification_levels、test_followup_request_reaches_prompt。
- 额外反例独立于现有用例。另将 README 示例写入临时 Skill 目录，实际发现 playback，must_investigate 生效并提取检查命令。
- README 两张 Mermaid 图已用本机浏览器实际渲染。使用 hc1-raw.json 组票后，在临时副本对 device-web、micro-frontend、electron-container 分别运行对应画像，两个阶段均用 heuristic，路由 shadow，关闭真实 CodeGraph 和改码。三次均成功生成批次、知识、报告，三个产物均为 0.4.0。此检查只证明命令与产物流转，不计入真实仓 G0～G5。
- 先把 F1、F10 反例固化并修复。改动 7 后重验 G0/G1，改动 10 后按当前策略重跑 G2。HCT、LED 的旧触顶记录和三类旧 L2 样本保留作比较。尚无新版提速、准确率或两轮收益结论。后续 G3～G5 的样本与调整条件以实施计划为准。
