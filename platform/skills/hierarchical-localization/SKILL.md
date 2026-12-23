---
name: hierarchical-localization
description: Use to locate bug sites — repo → package → file → symbol → line.
---

# Hierarchical Localization

1. Start from stack frames / error messages / page routes.
2. Map to package or feature folder.
3. Grep for unique symbols; open 2–5 candidate files.
4. Identify the earliest incorrect assumption, not only the crash line.
5. Cite the relevant source in the current phase's output format. For Agent-3 analysis, separate evidence in `localization.candidates` from intended edits in `proposedFix.targetFiles`.

## 适用
analyze，产出 localization。

## 不适用
已经给出精确文件和符号时不要再全仓扫描。

## 步骤
仓库 → 包 → 文件 → 符号 → 行。

## 反例
把整个 `src/` 列为修改目标。

## 案例
若栈顶 `formatUser` 在 `src/login.ts`，先核实调用方传入的值，再确定需要修改的文件。
