# Commented TFL Shell docx

Produce a commented Word copy only after the user explicitly confirms they want it. Offer it in one line after delivering the Excel issue log when the TFL mock shells were supplied as `.docx`.

## Preconditions

- The mock shells were supplied as `.docx`. For PDF or RTF packages, keep the Excel log as the deliverable.
- `python scripts/build_issue_log.py check --input review.json` passes.
- `python-docx` 1.2+ and `lxml` are installed.

## Defaults

- Minimum priority: `all` (includes `Critical`, `Major`, `Minor`, `Editorial`, and `Query`; use `--min-priority Major` to filter).
- Author and initials: `Khalid Yin` (`KY`).
- Style: `sponsor` (natural external prose combining comment, rationale, and recommendation without machine tags). Pass `--style structured` only when internal machine-tagged comments are needed.
- Timestamps: randomly distributed in ascending review order across local `09:00` through the current system time on the generation date (never in the future), stored in UTC on `w:comment/@w:date` and synchronized with `w16cex:commentExtensible/@w16cex:dateUtc` (`word/commentsIds.xml` and `word/commentsExtensible.xml`) so Microsoft Word renders the exact local review time without timezone drift.

## Run

```powershell
python scripts/annotate_docx.py --input review.json --shell SHELLS.docx `
  --out SHELLS_reviewed.docx --confirmed [--min-priority Major] [--author "Khalid Yin"] [--initials KY]
```

The script validates `review.json`, locates each shell block and matching excerpt/cell (falling back to a unique shell heading), collects cross-shell or missing-output comments that cannot anchor to one location into a summary comment on the first paragraph, writes a copy without track changes, and never modifies the original file.
