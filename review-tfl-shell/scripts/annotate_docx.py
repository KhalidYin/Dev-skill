#!/usr/bin/env python3
"""Insert TFL shell review findings as Word comments into a COPY of the shell .docx.

Run only after the user has explicitly confirmed docx output. The script
requires --confirmed, validates the review JSON bundle first, never modifies
the input file, and refuses to overwrite an existing output file.

Usage:
  annotate_docx.py --input review.json --shell SHELLS.docx --out SHELLS_reviewed.docx --confirmed
      [--min-priority all] [--author "Khalid Yin"] [--initials KY] [--style sponsor]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_issue_log as builder  # noqa: E402

RANK = {"Critical": 0, "Major": 1, "Minor": 2, "Editorial": 3, "Query": 4, "all": 5}
STYLES = ("sponsor", "structured")
OUTPUT_HEADING = re.compile(
    r"^\s*(?:table|figure|listing|表|图|列表)\s*\d+(?:\.\d+)*\b",
    re.IGNORECASE,
)


def _norm(text: str) -> str:
    text = text.replace("“", '"').replace("”", '"').replace("’", "'")
    return re.sub(r"\s+", " ", text).strip().lower()


def _has_cjk(text: str) -> bool:
    return bool(re.search(r"[\u3400-\u9fff]", text))


def iter_paragraphs(container):
    """Yield body paragraphs and table-cell paragraphs in document order."""
    from docx.text.paragraph import Paragraph

    for block in container.iter_inner_content():
        if isinstance(block, Paragraph):
            yield block
            continue
        seen_cells = set()
        for row in block.rows:
            for cell in row.cells:
                if cell._tc not in seen_cells:
                    seen_cells.add(cell._tc)
                    yield from iter_paragraphs(cell)


def _narrow_by_shell(candidates, shell_locator: str):
    """Narrow paragraphs to the block for a uniquely matched shell heading."""
    target = _norm(shell_locator)
    if not target:
        return candidates, None
    starts = [
        index for index, paragraph in enumerate(candidates)
        if len(paragraph.text) < 240 and target in _norm(paragraph.text)
    ]
    if len(starts) != 1:
        return candidates, None
    start = starts[0]
    end = next(
        (index for index in range(start + 1, len(candidates))
         if len(candidates[index].text) < 240
         and OUTPUT_HEADING.match(candidates[index].text)
         and target not in _norm(candidates[index].text)),
        len(candidates),
    )
    return candidates[start:end], candidates[start]


def find_anchor(paragraphs, finding, docs, shells):
    """Return (paragraph, method) for a TFL shell finding, or (None, reason)."""
    candidates = [p for p in paragraphs if p.runs and p.text.strip()]
    shell_evidence = [
        ev for ev in finding.get("evidence", [])
        if docs.get(ev["doc_id"], {}).get("role") == "shell"
    ]
    shell_targets = [shells[tid] for tid in finding.get("target_ids", []) if tid in shells]

    heading = None
    scoped = candidates
    if len(shell_targets) == 1:
        scoped, heading = _narrow_by_shell(candidates, shell_targets[0]["locator"])

    for ev in shell_evidence:
        excerpt = _norm(ev.get("text", ""))
        if not excerpt:
            continue
        matches = [p for p in scoped if excerpt in _norm(p.text)]
        if len(matches) == 1:
            return matches[0], "excerpt"
        if len(matches) > 1:
            return None, "ambiguous-excerpt"

    if heading is not None:
        return heading, "shell-heading"

    for ev in shell_evidence:
        loc = _norm(ev.get("locator", ""))
        if not loc:
            continue
        matches = [p for p in candidates if len(p.text) < 240 and loc in _norm(p.text)]
        if len(matches) == 1:
            return matches[0], "locator"

    return None, "no-match"


def comment_text(f, style: str = "sponsor") -> str:
    comment = f["comment"].strip()
    rationale = f.get("rationale", "").strip()
    recommendation = f.get("recommendation", "").strip()
    reading_a = f.get("reading_a", "").strip()
    reading_b = f.get("reading_b", "").strip()

    if style == "structured":
        targets = ", ".join(f.get("target_ids", []))
        parts = [f"[{f['id']} | {f['priority']} | {f['type']} | {targets}]", comment]
        if reading_a and reading_b:
            parts.append(f"Reading A: {reading_a}\nReading B: {reading_b}")
        if rationale:
            parts.append(f"Rationale: {rationale}")
        if recommendation:
            parts.append(f"Recommendation: {recommendation}")
        return "\n".join(parts)

    parts = [comment]
    if reading_a and reading_b:
        if _has_cjk(comment + rationale):
            parts.append(f"可能理解一：{reading_a}；可能理解二：{reading_b}。")
        else:
            parts.append(f"Reading A: {reading_a}; Reading B: {reading_b}.")
    if rationale and _norm(rationale) not in _norm(comment):
        parts.append(rationale)
    if recommendation and _norm(recommendation) not in _norm("\n".join(parts)):
        parts.append(recommendation)
    return "\n".join(parts)


def annotate(input_path: Path, shell_path: Path, out_path: Path,
             min_priority: str, author: str, initials: str, style: str = "sponsor") -> dict:
    import docx

    checklist = yaml.safe_load(builder.CHECKLIST.read_text(encoding="utf-8"))
    bundle = json.loads(input_path.read_text(encoding="utf-8-sig"))
    checklist = builder.extend_checklist(bundle, checklist)
    _, docs, shells, analyses = builder.intake(bundle, checklist)
    plan = list(builder.plan_checks(docs, shells, analyses, checklist))
    findings_map, _ = builder.validate(bundle, docs, shells, analyses, plan)

    limit = RANK[min_priority]
    selected = sorted(
        (f for f in findings_map.values() if RANK.get(f["priority"], 4) <= limit),
        key=lambda f: (RANK.get(f["priority"], 4), f["id"]),
    )

    doc = docx.Document(str(shell_path))
    paragraphs = list(iter_paragraphs(doc))
    result = {"anchored": [], "unanchored": []}
    for f in selected:
        para, method = find_anchor(paragraphs, f, docs, shells)
        if para is None:
            result["unanchored"].append(f["id"])
            continue
        doc.add_comment(para.runs, text=comment_text(f, style=style), author=author, initials=initials)
        result["anchored"].append((f["id"], method))

    if result["unanchored"]:
        first = next((p for p in paragraphs if p.runs and p.text.strip()), None)
        if first is not None:
            is_zh = any(_has_cjk(f["comment"] + f.get("rationale", "")) for f in selected)
            if is_zh:
                summary = (
                    "以下审阅意见未能自动定位至样表具体位置（含跨表共性问题或缺失输出），请结合审阅台账一并核对："
                    + "、".join(result["unanchored"])
                )
            else:
                summary = (
                    "Comments that could not be anchored to a single shell location (including "
                    "cross-shell or missing-output comments; see the issue log): "
                    + ", ".join(result["unanchored"])
                )
            doc.add_comment(first.runs, text=summary, author=author, initials=initials)

    tmp = out_path.with_name(out_path.name + ".tmp")
    doc.save(str(tmp))
    tmp.replace(out_path)
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--shell", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--confirmed", action="store_true",
                        help="Required: the user explicitly confirmed docx output.")
    parser.add_argument("--min-priority", default="all", choices=list(RANK))
    parser.add_argument("--author", default="Khalid Yin")
    parser.add_argument("--initials", default="KY")
    parser.add_argument("--style", default="sponsor", choices=STYLES)
    args = parser.parse_args(argv)

    if not args.confirmed:
        print("Refusing to run: docx output needs explicit user confirmation (--confirmed).")
        return 2
    if args.shell.suffix.lower() != ".docx":
        print("The TFL shell document must be a .docx file.")
        return 1
    if args.out.resolve() == args.shell.resolve():
        print("Output path must differ from the input shell file.")
        return 1
    if args.out.exists():
        print(f"Refusing to overwrite existing file: {args.out}")
        return 1
    try:
        res = annotate(args.input, args.shell, args.out, args.min_priority,
                       args.author, args.initials, style=args.style)
    except (ValueError, OSError) as exc:
        print(f"REJECTED: {exc}")
        return 1
    print(f"WROTE: {args.out}")
    print(f"  anchored: {len(res['anchored'])} {res['anchored']}")
    print(f"  unanchored: {len(res['unanchored'])} {res['unanchored']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
