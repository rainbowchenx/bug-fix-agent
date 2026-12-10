---
name: defect-batch-prepare
description: Turns an exported defect list (平台 CSV / Excel / JSON) into a validated defect-batch.json by running the rule funnel in code, then rereading the original ticket text to correct intent and match-pool placement. Use this skill whenever the user asks to 筛选, 分簇, 分类, 复核, or 整理缺陷单; convert a 缺陷列表 or 平台导出; run prepare-batch; build or validate defect-batch; or check whether tickets landed in the right pool or intent — even if they never name this skill, never say "defect-batch", and just paste a CSV path and ask 帮我看下这批缺陷.
compatibility: Needs only the bundled `agent1` CLI — the packaged `scripts/agent1.exe` runs on Windows with no Python, no pip and no network. Python source is not shipped; the executable is the interface. In a repo checkout the same subcommands are served by `bugfix-agent`.
metadata:
  profiles: defect-batch
---

# Defect Batch Prepare

Turn an exported defect list into a validated `defect-batch.json`.

Screening and the L1/L2 grouping keys run in code, so the same export always yields the same funnel. Ticket prose is too irregular for those rules, so after the script finishes you reread the original text and correct intent and match-pool mistakes.

```text
export → preflight → prepare-batch → defect-batch.json
       → fetch-attachments → reread originals + open screenshots
       → review.json → apply-review → defect-batch.json
```

## Invoking `agent1`

Every command below is written `agent1 <subcommand>`. Pick the form that exists on your machine —
they take identical flags and produce identical bytes:

| Where | Invoke as |
|---|---|
| This packaged skill | `scripts\agent1.exe <subcommand>` |
| Repo checkout / installed package | `bugfix-agent <subcommand>` |

Subcommands: `preflight` · `prepare-batch` · `fetch-attachments` · `apply-review` · `validate` · `xlsx-to-raw` · `self-check`.

`agent1 --help` lists them; `agent1 self-check` prints the committed source revision the
executable was built from, which is what you quote when a result is questioned.

## Why the split exists

The funnel has to be reproducible. If two people run the same export they must get the same pools, otherwise nobody can argue about a ticket's fate. That is why R0–R3 and L1/L2 live in `agent1/bugfix_agent1/defect_batch/*` and you must not re-derive them in chat — a one-off rewrite drifts from the contract, and the next run will disagree with yours.

Intent (L3) is the opposite problem: it needs to understand what a human meant by 「按钮偏了」, which keyword matching cannot do. So L3 starts as a heuristic and you are the correction layer.

## Step 0 — Preflight before trusting anything

Run this first, every time:

```bash
agent1 preflight --source path/to/export.csv
```

The **first line is the build identity** — `build : <commit> · vendor N files · frozen|dev`. Quote it in the hand-off when a result is questioned; without it nobody can tell two runs apart from the log, and "which version produced this" has cost real re-runs.

It then prints the source row count, which column fed each contract field, which columns it could not place, how many descriptions are unfilled templates, whether the module column mapped, and what share of those modules carry no product semantics.

Read the output before running the funnel:

- **rows mappable < rows in file** → an ID or title column spelling is unknown. Fix the mapping first; see [references/column-aliases.md](references/column-aliases.md).
- **testModule MISS** → every cluster collapses into `_unmoduled` and the L1 dimension is dead. Say so, and say that clustering quality is limited by the export rather than by the analysis.
- **testModule semantic-free ≥ 30%** → the column is present, so the funnel will look healthy, but those are case-set / 【公共】/ checklist names, not code areas. Expect mostly singleton clusters; say the cluster view is of limited value instead of presenting it as a grouping.
- **description is an unfilled template** → for those tickets there is nothing to name. They belong in `needs_info`; do not fabricate intent for them.

The failure this prevents is silent: an unrecognised ID column used to make `prepare-batch` return `{"ok": true, "tickets": 0}`. `ok: true` means the rules ran, not that the data was read. It now raises instead, but preflight tells you *which column* before you get there.

## Step 1 — Rule funnel

```bash
agent1 prepare-batch \
  --source path/to/export.csv \
  --out defect-batch.json
```

**Nothing here needs asking.** Both optional flags resolve deterministically; pass them only to override.

`--product-line` is a **batch namespace**, not a column in the export and not a repo type — repo type
is Agent-2's `cartographyProfile`, unrelated. It becomes the `clusterId` prefix, so the only
requirement is that it stays stable across batches of the same project. Omitted, it resolves in
this order: `--product-line` → `BUGFIX_PRODUCT_LINE` → `productLine` inside raw-defects → the
project code in the source file name (`PJ01PM20260711040-….csv`) → else `unspecified` with a
stderr warning. The resolved value and its provenance print as
`productLine: <value> (via filename)` — quote that line when a cluster id looks odd.

`--posture` defaults to `beta` and should stay there: resolved / closed tickets are not ours to
work on, so `beta` gates them into `excluded`. Pass `alpha` only when the ask is explicitly
"replay history and show where closed tickets would have landed" — never to build a fix queue,
because closed tickets carry the resolver and root cause. On an all-`Open`/`New` export (the
usual daily export) `alpha` and `beta` produce identical tickets and only the `posture` field
differs, so there is nothing to decide.

Cluster size has a **ceiling**: a group holding more than 25% of the `strict` tickets (and more than 4 tickets) is re-split by title token. So on a small batch the shape is forced — with 4 strict tickets a cluster of 3 is 75%, above the line, and the earlier behaviour split it into 4 singletons. Do not read a wall of singleton clusters as "the grouping failed": say the batch is small, quote the ceilings, and move on. Conversely, do not expect tickets you just gave the same intent to merge — they only merge if the group stays under the threshold. Note also that `testModule` and `titleTag` are usually the same string (the title prefix `[模块名]` *is* the module column), so the cluster key is effectively module + intent — do not present the two as independent corroboration.

**Check the count before you read the pools.** `tickets` must equal the source row count from preflight. If it does not, say how many rows were dropped and why — never report a funnel built on a partial read, because the percentage breakdown looks perfectly healthy either way.

Pool meanings, posture behaviour and platform quirks: [references/reference.md](references/reference.md).

For `.xlsx`, convert first — the executable carries `openpyxl` itself, nothing to install:

```bash
agent1 xlsx-to-raw \
  --xlsx path/to/export.xlsx --out raw-defects.json
```

Then run `prepare-batch --source raw-defects.json` and count again — spreadsheets drop rows in ways CSVs do not (merged cells, blank IDs, a second worksheet).

mcp/crawler ingest is still stubbed inside the executable; export the list to a file first with whatever tool has platform access (for example the `irdms-defect` skill), then run the steps above on that file.

## Step 2 — Screenshots

Screenshots the reporter pasted into the description arrive as image links inside the 缺陷描述 column. `prepare-batch` copies them, in order and without duplicates, into each ticket's `attachmentRefs`; the links stay in the description as well and are kept out of `observed` / `expected` / `steps`.

Download them with the executable — do not curl them by hand, and do not skip the step:

```bash
agent1 fetch-attachments \
  --batch defect-batch.json \
  --work-dir path/to/downstream/work-dir
```

`--work-dir` is the directory Agent-2/Agent-3 will be pointed at (`bugfix-platform run --work-dir`) and it must already exist. The command creates `{work_dir}/.bugfix-runs/` — the platform's own directory, with the `.gitignore` that keeps it out of git and out of code search — and stores each ticket's images in `{work_dir}/.bugfix-runs/attachments/{defectId}/`, named `01-<url digest>.png` in link order (the digest means a re-run reuses only the same link, never a screenshot left over from a different one). It then rewrites `attachmentRefs` in the batch to those work_dir-relative paths, which is the form Agent-3 can actually read: a URL there resolves to nothing.

It prints `{"ok": …, "downloaded": N, "existing": N, "failed": [...]}` and exits `1` when any link failed. Re-running is cheap — stored screenshots are reused (`existing`); `--force` downloads again.

It does not judge the images. That is your job in Step 3:

- **Open every stored screenshot with the Read tool before you settle that ticket's intent.** A screenshot is often the only direct evidence of where the defect is, and it can contradict the text: on a real export one ticket said 「不填被访人会被提示必填，无法预约」 while its screenshot showed a booking that succeeded with no host selected. Reading the text alone would have filed that as "validation too strict".
- `attachmentRefs` entries are relative to `--work-dir`, not to your shell's directory. Open `<work-dir>/<ref>` — reading the bare ref fails, and a failed read is not evidence that the image is empty.
- A link still sitting in `attachmentRefs` as a URL means the download failed. Read it from the `failed` list, say so, and do not describe what that image shows.
- `blob:hik://` references never reach `attachmentRefs` — the funnel drops them because no file can be fetched from them.

### Reading screenshots is mandatory; their role is not fixed

All a screenshot is guaranteed to be is material the reporter attached to help locate the defect. It may be a reproduction step, the wrong UI the code produces, an error message, the correct UI to compare against, a design mock, or something else. Do not assume one role for every image; work out each image's role from the image itself and the ticket text, and when you cannot tell, say it is unclear instead of picking one.

What you must do:

- Open every stored screenshot before settling that ticket's intent and pool. The requirement is that you read it — not that it changes anything.
- Use what it shows alongside the text when you settle intent and pool: the page or module it is on, any error text, the area that is marked or visibly wrong.
- You do not need to transcribe or interpret the images into the batch. `attachmentRefs` already hands the files to Agent-2/Agent-3, which read them themselves; your reading of an image whose role is uncertain would only anchor them. When you change a ticket's intent or pool, write the reason in `intentRationale` as usual — mentioning the screenshot only if it is the reason.

## Step 3 — Intent review

Do not keep a copy of the rule output by default. Nothing downstream reads one, and the rules are deterministic: running `prepare-batch` again on the same export with the same flags reproduces it. Save it only when the user asks for before/after files, and then name it `defect-batch.rules-snapshot.json`.

The rules work from `observed` / `expected` / `steps`, and when the template did not parse those are empty for reasons that have nothing to do with the reporter. The full original text is kept per ticket in `sourceDocument.description` (with its `sha256`), and you cannot change it or the distilled fields through `apply-review` — that is what keeps a review from rewriting what the reporter said.

So reread the original (`sourceDocument.description`, or the export itself) next to the distilled fields. Treat `unclear`, low confidence, `locatable_only` and `needs_info` as *suspicions*, not conclusions: they often mean "the template did not parse", not "the reporter said nothing".

For every ticket you change, be able to state: what the reporter actually meant → which closed intent that is → whether it still belongs in the current pool.

Closed intent set: `ui_layout` · `i18n` · `logic` · `data_wrong` · `perf` · `compat` · `config` · `security_scan` · `crash` · `unclear`

Safe to change: `intent` and `pool` among `strict` / `locatable_only` / `needs_info`. Promoting into `strict` requires `expectQuality` of `explicit` or `inferred` — a ticket with no checkable expected result cannot be clustered for code localization however clear its intent is.

**Give the intent too when you promote.** `apply-review` accepts a pool change with no intent, but the ticket then lands in an `::unclear` cluster and the grouping you just fixed is wasted.

Leave `hard_reject` / `security` / `excluded` / `duplicate` alone in both directions. Those are safety and status gates, not language judgements — a CVE ticket you "rescue" into `strict` because its prose reads like a normal bug is exactly the failure that boundary exists to prevent.

Leave `testModule` / `titleTag` alone *in the batch* — do not hand-edit them, and never derive a module from `所属模块`-style fields by rewriting a ticket. Fixing the source column mapping upstream is a different thing and is encouraged; that is what preflight is for. Do not hand-edit `clusterId` / `funnel` either; `apply-review` rebuilds them so the file still validates.

Write only the tickets you are changing:

```json
{
  "adjustments": [
    {
      "defectId": "PJ-123",
      "intent": "ui_layout",
      "intentRationale": "标题与实际结果都是按钮偏移/遮挡，不是逻辑错误",
      "pool": "strict",
      "expectQuality": "inferred"
    }
  ]
}
```

```bash
agent1 apply-review \
  --batch defect-batch.json \
  --overrides review.json \
  --out defect-batch.json
```

### `review.json` accepts exactly these fields

`apply-review` validates every adjustment against a closed schema. One unknown key inside an adjustment fails the whole command — a real run lost a round to `intentConfidenceNote`, which does not exist. `intentConfidence` is gone too as of schema 0.5.0; sending it fails the same way.

| Field | Values | Notes |
|---|---|---|
| `defectId` | ticket id | required |
| `intent` | `ui_layout` · `i18n` · `logic` · `data_wrong` · `perf` · `compat` · `config` · `security_scan` · `crash` · `unclear` | |
| `intentRationale` | free text | the place for any extra prose you want to keep |
| `pool` | `strict` · `locatable_only` · `needs_info` | protected pools cannot be moved in or out |
| `expectQuality` | `explicit` · `inferred` · `ambiguous` · `absent` | `strict` requires `explicit` or `inferred` |
| `inputQuality` | `{"expectedOrigin": explicit·inferred·absent, "expectedRelevance": consistent·conflicting·uncertain, "issues": [str]}` | source-quality review |

What the validator enforces:

- At least one of `intent` / `pool` / `expectQuality` / `inputQuality` must be present; `intentRationale` on its own is rejected.
- No other key is allowed inside an adjustment. Unknown keys at the top level of the file are ignored — do not rely on that.
- The command raises on an unknown `defectId`, on a ticket in a protected pool, and on a `strict` promotion without a checkable expected result.

If nothing should change, skip `apply-review` and hand off the rule output, saying why nothing needed changing. An empty `adjustments` list is a legitimate result; inventing edits to look busy corrupts a file the rules already got right.

## Step 4 — Hand off honestly

The only deliverable is the final `defect-batch.json`; Agent-2/Agent-3 read nothing else. Keep `review.json` next to it as the record of what the review changed — it is the one artifact that cannot be regenerated, and it is where the reason for a pool move lives once `apply-review` clears the old `reasonCode`.

Report: total tickets, the funnel, how many tickets you changed and in which direction, and the final file path. Also quote `fetch-attachments` (`downloaded` / `existing` / `failed`) and say how many of the stored screenshots you actually opened — a review that opened none has to say so. If the batch is materially degraded — most modules unknown, most descriptions empty, a large share still `unclear` — say that in the same breath. The next step (code localization) inherits whatever you paper over, and it cannot tell a real `unclear` from one you created.

**Quote numbers, do not count them.** `prepare-batch` and `apply-review` both print a `clusters` object (`total` / `singleton` / `largest`) next to the funnel. Copy those figures; hand-counting cluster or singleton totals is where wrong numbers in hand-off reports come from. The same goes for naming a rule: if you say why a heuristic label was wrong, describe the symptom you saw, do not guess at the keyword rule behind it.

`apply-review` also prints a `review` block that sorts your own edits by where they came from:

```text
"review": {"changedIntent": 36, "fromUnclear": 18, "fromHeuristic": 18,
           "fromNone": 0, "keptHeuristic": 8, "changedPool": 0}
```

`fromUnclear` is filling a gap (the previous intent was `unclear`), `fromHeuristic` is replacing a label that was already set — report them as two numbers, never one. A run where these were merged claimed "36 tickets rescued from unclear, 3 heuristic misjudgments" when the truth was 18 + 18. `changedPool` counts pool moves separately because "I changed 40 tickets" hides whether any of them changed bucket.

Before handing off, run `agent1 validate --batch <file>`. It re-checks the JSON against the contract and prints the same summary; exit code 2 with an `error` field means the artifact is broken and must not be passed on.

Command variants: [references/examples.md](references/examples.md). Output artifact shape:
`references/defect-batch-guide.md` (repo: `docs/contracts/v0.1/defect-batch-guide.md`).

### Source quality review

Review `sourceDocument` alongside distilled fields. Nonempty expected text is not proof that it applies to the observed defect. In the existing intent review, optionally emit `inputQuality` with expectedOrigin (explicit/inferred/absent), expectedRelevance (consistent/conflicting/uncertain), and issues. Preserve uncertain when evidence is insufficient; do not promote every needs_info ticket. Never replace the source text.
