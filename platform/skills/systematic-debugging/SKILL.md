---
name: systematic-debugging
description: Use when investigating failures — reproduce, isolate, hypothesize, verify before coding. Enforces IRON LAW (no fix without evidenced root cause).
---

# Systematic Debugging

Every change must trace to an evidenced root cause. Use the current phase's output contract. In Agent-3 analysis, use `needs_ticket_info` for a decisive missing ticket fact and `unlocalized` when investigation cannot establish the cause.

## Process

1. Reproduce or gather the strongest failure signal (stack, log, failing test).
2. Narrow scope to the smallest suspect module (repo → package → file → symbol).
3. Map to a failure mode: `race_condition` | `nil_propagation` | `state_corruption` | `integration_failure` | `configuration_drift` | `stale_cache` | `logic_error` | `api_contract_mismatch` | `other`.
4. Form **one** explicit hypothesis; gather evidence with reads/searches before editing.
5. **3-strike:** if the same hypothesis fails three checks, stop and re-investigate (do not pile symptom patches).
6. In Agent-3 analysis, name only the intended edits in `proposedFix.targetFiles`.
7. Prefer evidence over speculation.

## BugFix light path

This is defect repair, not greenfield delivery: skip PRD/architecture theater; localize → root cause → minimal solution → verify.

## 适用
analyze 阶段形成假设之前。

## 不适用
已经有失败测试且根因已写明时，不要再扩范围。

## 反例
堆三个互不相关的防御性 if。

## 案例
栈在 `login.ts:formatUser`，证据是 `user` 为 undefined：假设为调用方未等待加载，而不是重写登录模块。
