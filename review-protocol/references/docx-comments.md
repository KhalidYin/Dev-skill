# Commented Protocol docx

Produce a commented Word copy only after the user explicitly confirms they want it. Offer it in one line after delivering the Excel issue log when the protocol was supplied as `.docx`.

## Preconditions

- The protocol was supplied as `.docx`. For a PDF, explain that comments require a Word file and keep the Excel log as the deliverable.
- `python scripts/build_issue_log.py check --input review.json` passes.
- `python-docx` 1.2+ is installed.

## Defaults

- Minimum severity: `all` (includes ranked findings and `statistician-review` items; use `--min-severity Major` to filter).
- Author and initials: `Khalid Yin` (`KY`).
- Style: `sponsor` (natural external prose combining comment, rationale, and cross-reference without machine tags). Pass `--style structured` only if machine-tagged internal audit comments are requested.

## Run

```powershell
python scripts/annotate_docx.py --input review.json --protocol PROTOCOL.docx `
  --out PROTOCOL_reviewed.docx --confirmed [--min-severity Major] [--author "Khalid Yin"] [--initials KY]
```

The script validates `review.json`, anchors each comment to a unique matching paragraph/table cell using `locator` and `evidence` (falling back to a unique section heading), summarizes any unanchored findings in one comment on the first paragraph, writes a copy without track changes, and never modifies the original protocol.
