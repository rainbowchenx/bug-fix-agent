# Examples

Commands are written `agent1 <subcommand>`. In this packaged skill that is
`scripts\agent1.exe <subcommand>`; in a repo checkout it is
`bugfix-agent <subcommand>`, or
`bugfix-agent <subcommand>` when the package is installed. Flags are identical.

## CSV export → batch → screenshots → intent review

```bash
agent1 preflight --source 缺陷拉取/脱敏/export.csv

agent1 prepare-batch \
  --product-line hc \
  --source 缺陷拉取/脱敏/export.csv \
  --posture beta \
  --out defect-batch.json

agent1 fetch-attachments \
  --batch defect-batch.json \
  --work-dir path/to/downstream/work-dir

# reread originals and open every <work-dir>/<attachmentRef> before writing review.json

agent1 apply-review \
  --batch defect-batch.json \
  --overrides review.json \
  --out defect-batch.json

agent1 validate --batch defect-batch.json
```

Only the final `defect-batch.json` goes downstream; keep `review.json` as the review record. `review.json` lists only adjustments. Do not include hard-reject / security / excluded / duplicate tickets. Promoting into `strict` needs `expectQuality`.

## Screenshots

```bash
agent1 fetch-attachments \
  --batch defect-batch.json \
  --work-dir path/to/downstream/work-dir
```

`--work-dir` is what `bugfix-platform run --work-dir` will point at, and it must exist. Images land in
`{work_dir}/.bugfix-runs/attachments/{defectId}/` and `attachmentRefs` is rewritten to those
work_dir-relative paths; exit code `1` means at least one link failed (see the `failed` list).
Re-running reuses what is already stored; add `--force` to download again.

## Excel export

```bash
agent1 xlsx-to-raw \
  --xlsx path/to/缺陷列表.xlsx \
  --product-line hc \
  --out raw-defects.json
```

Then `agent1 prepare-batch --source raw-defects.json`. Spreadsheets drop rows in ways CSVs do not
(merged cells, blank IDs, a second worksheet), so count again.

## Historical batch

`--posture` defaults to `beta`; leave it. `alpha` keeps closed tickets in the functional funnel —
use it to see how a past export *would* have been sorted, never to decide today’s queue (closed
tickets carry the resolver and root cause, so they leak the answer).

```bash
agent1 prepare-batch --source old-export.csv --posture alpha --out historical.json
```

## Python API (repo checkout only)

The executable exposes no Python API. From a checkout with the package installed:

```python
from bugfix_agent1 import run_defect_batch_prepare

batch = run_defect_batch_prepare(product_line="demo", posture="beta", source="./raw-defects.json")
print(batch.funnel, len({t.clusterId for t in batch.tickets if t.clusterId}))
```
