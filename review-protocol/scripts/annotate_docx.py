#!/usr/bin/env python3
"""Insert protocol review findings as Word comments into a COPY of the protocol .docx.

Run only after the user has explicitly confirmed docx output. The script
requires --confirmed, validates the review JSON bundle first, never modifies
the input protocol, and refuses to overwrite an existing output file.

Usage:
  annotate_docx.py --input review.json --protocol PROTOCOL.docx --out PROTOCOL_reviewed.docx --confirmed
      [--min-severity all] [--author "Khalid Yin"] [--initials KY] [--style sponsor]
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

RANK = {"Critical": 0, "Major": 1, "Minor": 2, "Editorial": 3, "all": 4}
STYLES = ("sponsor", "structured")
SECTION_LOCATOR = re.compile(
    r"^\s*(?:protocol\s+|方案\s*)?(?:sec(?:tion)?\.?\s*|§\s*|第\s*)?(\d+(?:\.\d+)*)(?=$|[\s,:，：节]|\.(?!\d))",
    re.IGNORECASE,
)
NUMBERED_HEADING = re.compile(r"^\s*(\d+(?:\.\d+)*)(?:[.、])?(?:\s+\S|$)")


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


def find_anchor(paragraphs, finding):
    """Return (paragraph, method) for a protocol finding, or (None, reason)."""
    excerpt = _norm(finding.get("evidence", ""))
    candidates = [p for p in paragraphs if p.runs and p.text.strip()]
    heading = None
    locator = SECTION_LOCATOR.match(finding.get("locator", ""))
    if locator:
        number = locator.group(1)
        headings = []
        for index, paragraph in enumerate(candidates):
            match = NUMBERED_HEADING.match(paragraph.text)
            if match and len(paragraph.text) < 200:
                headings.append((index, match.group(1)))
        starts = [index for index, section in headings if section == number]
        if len(starts) > 1:
            return None, "ambiguous-section"
        if starts:
            start = starts[0]
            end = next((index for index, section in headings
                        if index > start and not section.startswith(number + ".")),
                       len(candidates))
            heading = candidates[start]
            candidates = candidates[start:end]

    if excerpt:
        matches = [p for p in candidates if excerpt in _norm(p.text)]
        if len(matches) == 1:
            return matches[0], "excerpt"
        if matches:
            return None, "ambiguous-excerpt"
    if heading is not None:
        return heading, "section-heading"
    return None, "no-match"


def comment_text(f, style: str = "sponsor") -> str:
    comment = f["comment"].strip()
    rationale = f.get("rationale", "").strip()
    reading_a = f.get("reading_a", "").strip()
    reading_b = f.get("reading_b", "").strip()

    if style == "structured":
        sev = f.get("severity") or "Statistician review"
        items = ", ".join(f.get("item_ids", [])) or "unlinked"
        parts = [f"[{f['id']} | {sev} | {f['unit_id']} | {f['type']} | {items}]", comment]
        if reading_a and reading_b:
            parts.append(f"Reading A: {reading_a}\nReading B: {reading_b}")
        if rationale:
            parts.append(f"Rationale: {rationale}")
        if f.get("other_locator"):
            parts.append(f"Comparator: {f['other_locator']}")
        return "\n".join(parts)

    parts = [comment]
    if reading_a and reading_b:
        if _has_cjk(comment + rationale):
            parts.append(f"可能理解一：{reading_a}；可能理解二：{reading_b}。")
        else:
            parts.append(f"Reading A: {reading_a}; Reading B: {reading_b}.")
    if rationale and _norm(rationale) not in _norm(comment):
        parts.append(rationale)
    other_loc = f.get("other_locator", "").strip()
    if other_loc and _norm(other_loc) not in _norm("\n".join(parts)):
        prefix = "对照位置：" if _has_cjk("\n".join(parts)) else "Cross-reference: "
        parts.append(f"{prefix}{other_loc}")
    return "\n".join(parts)


def annotate(input_path: Path, protocol_path: Path, out_path: Path,
             min_severity: str, author: str, initials: str, style: str = "sponsor") -> dict:
    import docx

    checklist = yaml.safe_load(builder.CHECKLIST.read_text(encoding="utf-8"))
    bundle = json.loads(input_path.read_text(encoding="utf-8-sig"))
    _, docs, units = builder.get_scope(bundle, checklist)
    plan = list(builder.plan_checks(units, docs, checklist))
    _, findings_map, _, _ = builder.validate(bundle, checklist, docs, units, plan)

    limit = RANK[min_severity]
    selected = sorted(
        (f for f in findings_map.values() if RANK.get(f.get("severity") or "all", 4) <= limit),
        key=lambda f: (RANK.get(f.get("severity") or "all", 4), f["id"]),
    )

    doc = docx.Document(str(protocol_path))
    paragraphs = list(iter_paragraphs(doc))
    result = {"anchored": [], "unanchored": []}
    for f in selected:
        para, method = find_anchor(paragraphs, f)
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
                    "以下审阅意见未能自动定位至正文具体段落，请结合审阅台账对应位置一并核对："
                    + "、".join(result["unanchored"])
                )
            else:
                summary = (
                    "Comments that could not be anchored to specific protocol text (see the issue "
                    "log for locators): " + ", ".join(result["unanchored"])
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
    parser.add_argument("--protocol", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--confirmed", action="store_true",
                        help="Required: the user explicitly confirmed docx output.")
    parser.add_argument("--min-severity", default="all", choices=list(RANK))
    parser.add_argument("--author", default="Khalid Yin")
    parser.add_argument("--initials", default="KY")
    parser.add_argument("--style", default="sponsor", choices=STYLES)
    args = parser.parse_args(argv)

    if not args.confirmed:
        print("Refusing to run: docx output needs explicit user confirmation (--confirmed).")
        return 2
    if args.protocol.suffix.lower() != ".docx":
        print("The protocol must be a .docx file.")
        return 1
    if args.out.resolve() == args.protocol.resolve():
        print("Output path must differ from the input protocol.")
        return 1
    if args.out.exists():
        print(f"Refusing to overwrite existing file: {args.out}")
        return 1
    try:
        res = annotate(args.input, args.protocol, args.out, args.min_severity,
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
