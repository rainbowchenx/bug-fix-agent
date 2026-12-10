# L1 / L3 可达性诊断（2026-12-09）

> 本文保留当次版本的结论。当前修复状态见[逐项复验](2026-12-10-adaptive-repair-recheck.md)和[实施计划](../plans/2026-12-06-adaptive-repair-plan.md)。

接口：`evals/l1_reachability.py`（只读、零模型调用、建图走生产同一个 `map_architecture`）

```bash
python -P evals/l1_reachability.py --repo led --repo hct --json /tmp/l1.json
```

## 1. L1 现在的判定场景

`adaptive_route._local_fast_check` 要求**七条同时成立**：

| # | 条件 | 代码来源 |
|---|---|---|
| 1 | `located=True`（必须有代码级片段，路径词/注释不算） | `localize.LocalizationResult.located` |
| 2 | 候选路径去重后**恰好 1 个** | `_local_fast_check` |
| 3 | 物理仓集合**恰好 1 个**（只认 `repoPath`） | `_physical_repos` |
| 4 | **无共享消费者** | `_scope_from_architecture` |
| 5 | 有具体检查：Skill `required_check` / 票面 `steps+expected` / `entry-verify` | `_concrete_checks` |
| 6 | Skill 没写 `force_l2` | overlay |
| 7 | architecture 无 `profile-unknown` / `boundaries-unverified` 缺口 | `map_architecture` |

典型形态：单文件、单仓、不共享、有可执行检查的局部缺陷（例如某个 i18n 键、某个页面的空值判断）。

## 2. 实测：50 张真实票一张都进不去

| 仓 | 票 | 按字面规则 L1 | 阻断项分布 |
|---|---|---|---|
| led（electron_node，2 个物理仓） | 40 | **0** | `multiple_candidates` 40、`shared_consumer` 39、`no_concrete_check` 3、`multiple_repos` 2、`not_located(read_budget)` 1 |
| hct（micro_frontend） | 10 | **0** | `multiple_candidates` 10、`not_located(read_budget)` 8、`shared_consumer` 8、`no_concrete_check` 2 |

## 3. 真因（按影响排序）

### R1　`localize` 让入口文件吃满候选位（最致命）

| 仓 | 现象 |
|---|---|
| led | **36/40 票的候选完全相同**：`calibrationtool/electron/electron/preload/index.ts`、`calibrationtool/web/src/main.ts`、`calibrationtool/electron/dist-electron/main/index.js` |
| hct | 3 票共享同一组 `src/Common/libs/**/*.min.js` |

这些命中在 `localize` 里带 `why=entry+content`，因此算**强证据**，直接满足 `located`，同时把
`candidates` 顶到 3 个（`DEFAULT_MAX_CANDIDATES=3`），于是条件 2 永远不成立。

它们不是"竞争入口"，是**入口证据被当成了业务落点候选**。36 张完全不同的缺陷共享同一组
候选，本身就是噪声签名（`match.SHARED_SIGNATURE_MIN_TICKETS=3` 只用于提示"假 medium"，
没有用来否决候选）。

### R2　`consumer` 被当成共享消费者

`_scope_from_architecture` 里这段：

```python
consumer = getattr(module, "consumer", None)
if consumer:
    shared.append(str(consumer))
```

`consumer` 的契约注释是「实际消费者（宿主、preload、device_bridge）」，描述**归属/路由**，
不是「这段被改的代码还被别的子应用复用」。后果：

- hct：21 个 micro_app 的 `consumer` 全是 `hct:shell` → 只要候选落在任何子应用，就判"有共享消费者"。
- led：`preload`/`renderer`/`web` 三个模块的 `consumer` 分别是 `main`/`preload`/`preload` → 候选一碰入口文件就判共享。

实测「仅因 consumer 被判 shared」的票：**led 39/40、hct 8/10**。这也解释了 G2 里 hct 三票
全部带 `shared_consumers_unknown_scope` + `needs_agent2_followup`，以及 led 大量票带着
`needs_agent2_followup`（每次都要追加一轮 Agent-2 调查，直接推高成本）。

### R3　票面 token 同质

同 `testModule` / `titleTag` 的票 token 相同（例如 `[LED Tool-校验流程]` 一组），
`localize` 因此给出同质候选。这与 R1 叠加，使"候选集完全相同"成为常态。

## 4. 即使修掉 R1 + R2，L1 仍然只有 2 张，而且是假阳性

假设「入口文件不占业务候选位」+「consumer 不算 shared」：

| 仓 | 假设可达 L1 | 票 → 候选 |
|---|---|---|
| led | 2 | BGCM2026051102234 → `calibration-subsystem/src/controllers/boxManage/featureLearn.ts`；BGCM2026051305582 → **同一个文件** |
| hct | 0 | — |

这两张票的真实落点已由 G2 的真实 SDK 复核否掉（2234 是 `calibrationtool/web/src/i18n/zh_CN/projectDetail.json`
的文案；5582 是 `web/src/views/config/CameraAdjust.vue` + `PicturePreview.vue` 的定位校验）。
两张不同缺陷指向同一个 `featureLearn.ts`，又是 R3 的同质噪声。

所以还缺第 4 条判据：**唯一候选必须与票面有区分度**——不能是跨票通用命中。

## 5. 真跨边界票：0 张

L3 的 `cross_repo_evidence` 要求候选真的分布在多个物理仓。实测：

| 仓 | 物理仓 | 真跨 2 仓候选的票 |
|---|---|---|
| led | `calibrationtool` + `calibration-subsystem` | **0** |
| hct | `hct`（单仓，多子应用） | **0** |

这与 G2 §9 的真实 SDK 复核一致：led 历史上那 3 张 L3 的跨仓候选是关键词噪声（候选指向
`calibration-subsystem/src/controllers/LED/index.ts`，实际是 LED 屏列表接口，`grep camera|定位|标定|覆盖` 命中 0）。

结论：**L3 在现有冻结样本里找不到真票**。要验 L3，只能
①取真正跨宿主↔子仓的缺陷（例如标定算法在 subsystem、交互在 tool 的联调缺陷），
②或在 hct 用 host↔micro_app 跨边界缺陷，③暂记"未验证"。

## 6. 判断与建议

1. **L1 不可达不是"缺样本"，是候选质量 + 共享语义两个实现缺陷**。不修这两条，换票也没用。
2. 修复顺序（都是小改动、可先写失败样例）：
   - **R2 先修**：`_scope_from_architecture` 不再把 `consumer` 塞进 `shared`；共享只认
     模块自身 `shared=True` / `boundary=="shared"` / `role∈{shared_kernel,mixin}`。
     影响面：所有票的 `shared_consumers_unknown_scope` 与 `needs_agent2_followup`，直接省钱。
   - **R1 再修**：入口文件（architecture `entryPoints`/`entry_points`）只作"入口已核实"证据，
     不占业务候选位；候选集与其它票完全相同的组（`SHARED_SIGNATURE_MIN_TICKETS`）在路由侧
     降级为"未定位"，不再当唯一落点。
   - **重测可达性**：`python -P evals/l1_reachability.py --repo led --repo hct`，看 L1 是否
     出现**有区分度**的票。
3. 修完后若 L1 仍不可达，再讨论「L1 就是极少数场景」，而不是现在这样在噪声上做判断。
4. L3 维持「待补真票」，不得据现有样本放行多仓联合调查。

## 7. 与 G2 的关系

G2（[执行记录](2026-12-09-adaptive-repair-g2.md)）的结论「L1 未见证、L3 未见证」在这里得到
机理解释：不是分级规则太严，是**喂给规则的两类证据（候选、共享消费者）被两个实现缺陷污染**。
G2 的人工复核（9 票最小范围都落在单一进程边界内）依然成立；受影响的只是"候选数量/共享标记"
这两个字段的可信度。

## 8. 修复回执（R2 → R1）

| 项 | 落点 | 行为 |
|---|---|---|
| R2 | `adaptive_route._scope_from_architecture` | 不再把模块 `consumer` 塞进 `shared`；共享只认 `shared` / `boundary==shared` / `role∈{shared_kernel,mixin}` |
| R1 入口 | `localize._rank_business_first` | 有业务强证据时，`entryPoints` / `entry+content` 不占 `max_candidates`，改入 `alternatives` |
| R1 同签名 | `route_from_knowledge` | ≥`SHARED_SIGNATURE_MIN_TICKETS` 张票同候选集 → `located=False`、`shared_candidate_signature` |
| 策略版本 | `POLICY_VERSION` | `adaptive-route/1` → `adaptive-route/1.1` |

回归：`tests/platform/test_l1_evidence_quality.py` + 既有 adaptive/localize/batch3 路由用例。

**仍未放行**：不得据此固定「跳过调查」或开放 L3 多仓联合；需用真仓 +（可选）`l1_reachability.py` 重测后再论 G2 签收。L3 仍待真跨仓票。
