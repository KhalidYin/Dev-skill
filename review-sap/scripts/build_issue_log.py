#!/usr/bin/env python3
"""Stage, check, and build the review-sap Excel issue log.

The builder serializes review records into a workbook. It validates structure and
cross-references only. It never changes the meaning of a finding or decides
whether a SAP is acceptable.

Usage:
  build_issue_log.py add           --run-dir RUN --type TYPE --json '{...}'
  build_issue_log.py add           --run-dir RUN --type TYPE --json-file record.json
  build_issue_log.py import-bundle --run-dir RUN --input bundle.json
  build_issue_log.py check         --run-dir RUN
  build_issue_log.py build         --run-dir RUN --out issue-log.xlsx
"""

from __future__ import annotations

import argparse
import io
import json
import re
import sys
from datetime import date
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import review_depth as depth
import reconcile as rc
import report_layout

SKILL_ROOT = Path(__file__).resolve().parent.parent
CHECKLIST_PATH = SKILL_ROOT / "assets" / "review-checklist.yaml"
STAGING_NAME = "review-records.jsonl"
MAX_RECORD_BYTES = 64 * 1024

DIMENSIONS = ["STR", "INT", "PRO", "PRG", "MTH"]
FINDING_DIMENSIONS = DIMENSIONS.copy()
DOC_ROLES = list(rc.EXTRA_ROLES) + ["sap", "protocol", "protocol-amendment", "tfl_shells", "crf",
             "dmc_charter", "sponsor_sop", "prior_sap", "other"]
MATCH_VALUES = ["match", "mismatch", "sap-only", "protocol-only", "declared-change", "unclear"]
FINDING_TYPES = ["error", "inconsistency", "omission", "ambiguity", "suggestion", "method-mismatch",
                 "out-of-scope-observation"]
SEVERITIES = ["Critical", "Major", "Minor", "Editorial", "n/a"]
CONFIDENCE = ["high", "medium", "low"]
VERIFICATION = ["self", "independent-confirmed", "independent-disputed"]
COVERAGE_STATUS = ["pass", "finding", "not-applicable", "not-assessable"]
TRACKING_STATUS = ["Open", "Accepted", "Rejected", "Resolved", "Closed"]
REVIEW_MODES = ["full", "focused"]

# field -> (kind, required). kind: str | list | enum:<name> | date | id:<regex>
SCHEMAS = {
    "review": {
        "review_id": (r"id:^RV-\d{3}$", True),
        "title": ("str", True),
        "sap_document_id": (r"id:^DOC-\d{2}$", True),
        "review_date": ("date", True),
        "reviewer": ("str", True),
        "design_tags": ("list", False),
        "dimensions_in_scope": ("list", True),
        "checklist_version": ("str", True),
        "language": ("str", True),
        "review_mode": ("enum:REVIEW_MODES", False),
        "unit_ids": ("list", False),
        "analysis_ids": ("list", False),
        "limitations": ("list", False),
    },
    "document": {
        "document_id": (r"id:^DOC-\d{2}$", True),
        "role": ("enum:DOC_ROLES", True),
        "scope": ("str", False),
        "inventory_gap": ("str", False),
        "title": ("str", True),
        "version": ("str", True),
        "date": ("str", False),
        "file_name": ("str", False),
    },
    "crosswalk": {
        "row_id": (r"id:^XW-\d{3}$", True),
        "group": ("str", True),
        "parameter": ("str", True),
        "sap_value": ("str", False),
        "sap_locator": ("str", False),
        "protocol_value": ("str", False),
        "protocol_locator": ("str", False),
        "match": ("enum:MATCH_VALUES", True),
        "finding_ids": ("list", False),
        "note": ("str", False),
    },
    "finding": {
        "finding_id": (r"id:^F-\d{3}$", True),
        "dimension": ("enum:FINDING_DIMENSIONS", True),
        "checklist_items": ("list", True),
        "type": ("enum:FINDING_TYPES", True),
        "severity": ("enum:SEVERITIES", True),
        "sap_locator": ("str", True),
        "sap_excerpt": ("str", True),
        "comparator_source": ("str", False),
        "comparator_locator": ("str", False),
        "comparator_excerpt": ("str", False),
        "issue": ("str", True),
        "judgment": ("str", False),
        "peer_note": ("str", False),
        "report_module": ("str", False),
        "report_scope": ("str", False),
        "recommendation": ("str", True),
        "rationale": ("str", True),
        "confidence": ("enum:CONFIDENCE", True),
        "verification": ("enum:VERIFICATION", True),
    },
    "coverage": {
        "item_id": ("str", True),
        "status": ("enum:COVERAGE_STATUS", True),
        "finding_ids": ("list", False),
        "note": ("str", True),
    },
}
ID_FIELD = {"review": "review_id", "document": "document_id", "crosswalk": "row_id",
            "finding": "finding_id", "coverage": "item_id"}
ENUMS = {"DOC_ROLES": DOC_ROLES, "MATCH_VALUES": MATCH_VALUES, "FINDING_TYPES": FINDING_TYPES,
         "SEVERITIES": SEVERITIES, "CONFIDENCE": CONFIDENCE, "VERIFICATION": VERIFICATION,
         "COVERAGE_STATUS": COVERAGE_STATUS, "FINDING_DIMENSIONS": FINDING_DIMENSIONS,
         "REVIEW_MODES": REVIEW_MODES}


for name, required, optional in [
    ("inventory", rc.NODE_FIELDS, ["data_use","target","destination"]),
    ("comparison", rc.ROW_FIELDS, ["left","right","searched","searched_doc","destination"]),
    ("passage", ["id","locator","text"], []),
    ("sentence", depth.SENTENCE_FIELDS, ["reading_a", "reading_b","passage_id","term","synopsis","synopsis_locator"]),
    ("peer", depth.PEER_FIELDS, ["study","version","source","locator","setting","fit","search"]),
]:
    SCHEMAS[name] = {key: ("str", True) for key in required}
    SCHEMAS[name].update({key: ("str", False) for key in optional})
    SCHEMAS[name]["finding_ids"] = ("list", False)
    ID_FIELD[name] = "id"


SCHEMAS["inventory"]["attribute_gaps"] = ("records", False)


class RecordError(ValueError):
    """Raised when a single record or the staged set is invalid."""


def load_checklist(path: Path = CHECKLIST_PATH) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["by_id"] = {item["id"]: item for item in data["items"]}
    return data


def staging_path(run_dir: Path) -> Path:
    return run_dir / STAGING_NAME


def read_staged(run_dir: Path) -> list[dict]:
    path = staging_path(run_dir)
    if not path.exists():
        return []
    records = []
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.strip():
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise RecordError(f"Staging file line {line_no} is corrupt: {exc}") from exc
    return records


def normalize_record(record_type: str, value: object, checklist: dict) -> dict:
    """Validate one record's own fields and return a normalized copy."""
    if record_type not in SCHEMAS:
        raise RecordError(f"Unknown record type '{record_type}'. Allowed: {', '.join(SCHEMAS)}")
    if not isinstance(value, dict):
        raise RecordError("Record must be a JSON object.")
    schema = SCHEMAS[record_type]
    unknown = sorted(set(value) - set(schema))
    if unknown:
        raise RecordError(f"{record_type}: unknown field(s) {unknown}. Allowed: {sorted(schema)}")

    out: dict = {}
    for field, (kind, required) in schema.items():
        raw = value.get(field)
        if kind == "records":
            entries = [] if raw is None else raw
            if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
                raise RecordError(f"{record_type}.{field} must be a list of records.")
            out[field] = entries
            continue
        if kind == "list":
            if raw is None:
                raw = []
            if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
                raise RecordError(f"{record_type}.{field} must be a list of strings.")
            items = [x.strip() for x in raw if x.strip()]
            if required and not items and not (record_type == "finding" and field == "checklist_items"):
                raise RecordError(f"{record_type}.{field} must not be empty.")
            out[field] = items
            continue
        if raw is None:
            raw = ""
        if not isinstance(raw, str):
            raise RecordError(f"{record_type}.{field} must be a string.")
        text = raw.strip()
        if required and not text:
            raise RecordError(f"{record_type}.{field} is required.")
        if text and kind.startswith("enum:"):
            allowed = ENUMS[kind[5:]]
            if text not in allowed:
                raise RecordError(f"{record_type}.{field}='{text}' not in {allowed}.")
        elif text and kind.startswith("id:"):
            if not re.match(kind[3:], text):
                raise RecordError(f"{record_type}.{field}='{text}' does not match {kind[3:]}.")
        elif text and kind == "date":
            try:
                date.fromisoformat(text)
            except ValueError as exc:
                raise RecordError(f"{record_type}.{field} must be YYYY-MM-DD.") from exc
        out[field] = text

    _validate_semantics(record_type, out, checklist)
    return out


def _validate_semantics(record_type: str, rec: dict, checklist: dict) -> None:
    if record_type == "review":
        bad_tags = [t for t in rec["design_tags"] if t not in checklist["design_tags"] or t == "all"]
        if bad_tags:
            raise RecordError(f"review.design_tags has unknown or redundant tags {bad_tags}.")
        bad_dims = [d for d in rec["dimensions_in_scope"] if d not in DIMENSIONS]
        if bad_dims:
            raise RecordError(f"review.dimensions_in_scope has unknown dimensions {bad_dims}.")
        if rec["checklist_version"] not in {str(checklist["checklist_version"]), "1.1.0", "1.0.0"}:
            raise RecordError(
                f"review.checklist_version {rec['checklist_version']} != packaged "
                f"{checklist['checklist_version']}.")
    elif record_type == "crosswalk":
        if not rec["sap_value"] and not rec["protocol_value"]:
            raise RecordError("crosswalk needs at least one of sap_value or protocol_value.")
        if rec["match"] not in ("protocol-only", "declared-change") and not rec["sap_value"]:
            raise RecordError("crosswalk.sap_value is required unless match is protocol-only "
                              "or declared-change.")
        if rec["match"] not in ("sap-only", "declared-change") and not rec["protocol_value"]:
            raise RecordError("crosswalk.protocol_value is required unless match is sap-only "
                              "or declared-change.")
    elif record_type == "finding":
        ftype, sev = rec["type"], rec["severity"]
        if ftype == "out-of-scope-observation":
            if sev != "n/a" or rec["dimension"] != "MTH" or rec["checklist_items"]:
                raise RecordError("out-of-scope-observation needs severity n/a, dimension MTH, "
                                  "and checklist_items [].")
        else:
            if sev == "n/a" or (rec["dimension"] == "MTH" and "MTH-01" not in rec["checklist_items"]):
                raise RecordError("Ranked methodology findings require MTH-01 and a severity.")
            if not rec["checklist_items"]:
                raise RecordError("finding.checklist_items must not be empty.")
            unknown = [i for i in rec["checklist_items"] if i not in checklist["by_id"]]
            if unknown:
                raise RecordError(f"finding.checklist_items not in checklist: {unknown}.")
        if ftype == "suggestion" and sev not in ("Minor", "Editorial"):
            raise RecordError("A suggestion can only be Minor or Editorial.")
        if rec["confidence"] == "low" and sev == "Critical":
            raise RecordError("A low-confidence finding cannot be Critical.")
        needs_comparator = (sev == "Critical" or ftype in ("error", "inconsistency", "method-mismatch")
                            or rec["dimension"] == "PRO")
        if needs_comparator:
            missing = [f for f in ("comparator_source", "comparator_locator", "comparator_excerpt")
                       if not rec[f]]
            if missing:
                raise RecordError(f"finding {rec['finding_id']} needs comparator evidence: {missing}.")
    elif record_type == "coverage":
        if rec["item_id"] not in checklist["by_id"]:
            raise RecordError(f"coverage.item_id '{rec['item_id']}' is not a checklist item.")
        if (rec["status"] == "finding") != bool(rec["finding_ids"]):
            raise RecordError("coverage.finding_ids must be non-empty exactly when status is finding.")


def append_record(run_dir: Path, record_type: str, raw_json: str,
                  checklist: dict | None = None) -> dict:
    """Validate one record and append it to staging. Staging is untouched on failure."""
    checklist = checklist or load_checklist()
    if len(raw_json.encode("utf-8")) > MAX_RECORD_BYTES:
        raise RecordError(f"Record exceeds {MAX_RECORD_BYTES} bytes; split the content.")
    try:
        value = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise RecordError(f"Invalid JSON: {exc}") from exc
    rec = normalize_record(record_type, value, checklist)
    existing = read_staged(run_dir)
    id_field = ID_FIELD[record_type]
    if record_type == "review" and any(r["_type"] == "review" for r in existing):
        raise RecordError("A review record is already staged.")
    for r in existing:
        if r["_type"] == record_type and r.get(id_field) == rec[id_field]:
            raise RecordError(f"Duplicate {record_type} id '{rec[id_field]}'.")
    run_dir.mkdir(parents=True, exist_ok=True)
    with staging_path(run_dir).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"_type": record_type, **rec}, ensure_ascii=False) + "\n")
    return rec


BUNDLE_ALIASES = {
    "review": "review",
    "document": "document", "documents": "document",
    "crosswalk": "crosswalk", "crosswalks": "crosswalk",
    "finding": "finding", "findings": "finding",
    "coverage": "coverage", "coverages": "coverage",
    "passage": "passage", "passages": "passage",
    "sentence": "sentence", "sentences": "sentence",
    "peer": "peer", "peers": "peer",
    "inventory": "inventory",
    "comparison": "comparison", "comparisons": "comparison",
}


def import_bundle(run_dir: Path, bundle_path: Path,
                  checklist: dict | None = None) -> dict[str, int]:
    """Validate an entire JSON bundle atomically and append all records to staging."""
    checklist = checklist or load_checklist()
    try:
        payload = json.loads(bundle_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RecordError(f"Could not read bundle JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise RecordError("Bundle must be a JSON object mapping record types to objects/lists.")

    unknown = sorted(k for k in payload if k not in BUNDLE_ALIASES)
    if unknown:
        raise RecordError(f"Unknown bundle key(s) {unknown}.")

    existing = read_staged(run_dir)
    seen: dict[str, set[str]] = {t: set() for t in SCHEMAS}
    has_review = False
    for r in existing:
        rtype = r.get("_type")
        if rtype == "review":
            has_review = True
        if rtype in seen:
            seen[rtype].add(r.get(ID_FIELD[rtype], ""))

    staged_rows: list[dict] = []
    counts: dict[str, int] = {}
    for key, raw_items in payload.items():
        record_type = BUNDLE_ALIASES[key]
        if record_type == "review" and isinstance(raw_items, dict):
            entries = [raw_items]
        elif isinstance(raw_items, list):
            entries = raw_items
        else:
            raise RecordError(f"Bundle key '{key}' must be a list of records (or an object for 'review').")
        for idx, item in enumerate(entries, 1):
            raw_json = json.dumps(item, ensure_ascii=False)
            if len(raw_json.encode("utf-8")) > MAX_RECORD_BYTES:
                raise RecordError(f"{key}[{idx}] exceeds {MAX_RECORD_BYTES} bytes; split the content.")
            try:
                rec = normalize_record(record_type, item, checklist)
            except RecordError as exc:
                raise RecordError(f"{key}[{idx}]: {exc}") from exc
            if record_type == "review":
                if has_review:
                    raise RecordError("A review record is already staged or duplicated in the bundle.")
                has_review = True
            rid = rec[ID_FIELD[record_type]]
            if rid in seen[record_type]:
                raise RecordError(f"Duplicate {record_type} id '{rid}'.")
            seen[record_type].add(rid)
            staged_rows.append({"_type": record_type, **rec})
            counts[record_type] = counts.get(record_type, 0) + 1

    if not staged_rows:
        raise RecordError("Bundle contains no records.")

    run_dir.mkdir(parents=True, exist_ok=True)
    with staging_path(run_dir).open("a", encoding="utf-8") as fh:
        for row in staged_rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return counts


def applicable_items(checklist: dict, review: dict) -> list[dict]:
    tags = set(review["design_tags"]) | {"all"}
    scope = set(review["dimensions_in_scope"])
    version = review["checklist_version"]
    applicable = []
    for item in checklist["items"]:
        if item["dimension"] not in scope:
            continue
        design_tags = set(item["applies_to"])
        if item["id"] == "PRO-03" and version != "1.2.0":
            design_tags = {"rct"}
        if version == "1.0.0" and item["id"] in {"INT-08", "INT-09"}:
            design_tags = {"rct"}
        if tags & design_tags:
            applicable.append(item)
    return applicable


def resolve_mode(review: dict, cli_mode: str | None = None) -> str:
    declared = review.get("review_mode") or ""
    if declared and declared not in REVIEW_MODES:
        raise RecordError(f"review.review_mode='{declared}' not in {REVIEW_MODES}.")
    if cli_mode is not None:
        if cli_mode not in REVIEW_MODES:
            raise RecordError(f"--mode '{cli_mode}' not in {REVIEW_MODES}.")
        if declared and declared != cli_mode:
            raise RecordError(f"review.review_mode ({declared}) disagrees with --mode ({cli_mode}).")
        return cli_mode
    return declared or "full"


def check_records(records: list[dict], checklist: dict, mode: str | None = None) -> tuple[list[str], dict]:
    """Return (errors, grouped records). Empty errors means the set is buildable."""
    errors: list[str] = []
    grouped: dict[str, list[dict]] = {t: [] for t in SCHEMAS}
    for r in records:
        grouped[r["_type"]].append(r)
        if r["_type"] in ("review", "finding"):
            try:
                _validate_semantics(r["_type"], r, checklist)
            except RecordError as exc:
                errors.append(str(exc))

    if len(grouped["review"]) != 1:
        errors.append(f"Exactly one review record is required (found {len(grouped['review'])}).")
        return errors, grouped
    review = grouped["review"][0]
    try:
        effective_mode = resolve_mode(review, mode)
    except RecordError as exc:
        errors.append(str(exc))
        return errors, grouped
    focused = effective_mode == "focused"
    docs = {d["document_id"]: d for d in grouped["document"]}
    roles = {d["role"] for d in docs.values()}
    sap_doc = docs.get(review["sap_document_id"])
    if not sap_doc or sap_doc["role"] != "sap":
        errors.append(f"review.sap_document_id {review['sap_document_id']} is not a defined sap document.")

    findings = {f["finding_id"]: f for f in grouped["finding"]}
    coverage = {}
    for c in grouped["coverage"]:
        if c["item_id"] in coverage:
            errors.append(f"Duplicate coverage for {c['item_id']}.")
        coverage[c["item_id"]] = c

    applicable = {i["id"]: i for i in applicable_items(checklist, review)}
    if not focused:
        for item_id in applicable:
            if item_id not in coverage:
                errors.append(f"Missing coverage for applicable item {item_id}.")
    for item_id, c in coverage.items():
        item = checklist["by_id"][item_id]
        if item_id not in applicable and c["status"] != "not-applicable":
            errors.append(f"{item_id} is not applicable to this review but has status {c['status']}.")
        if c["status"] in ("pass", "finding"):
            has_required = set(item["requires"]) <= roles
            has_alternate = False
            if item_id == "PRG-14":
                if review["checklist_version"] == "1.2.0":
                    has_alternate = bool(roles.intersection(item["alternate_collection_roles"]))
                else:
                    has_alternate = {"sap", "protocol"} <= roles
            if not (has_required or has_alternate):
                missing = sorted(set(item["requires"]) - roles)
                errors.append(f"{item_id} needs {missing} but is marked {c['status']}; "
                              f"use not-assessable.")
        for fid in c["finding_ids"]:
            if fid not in findings:
                errors.append(f"coverage {item_id} references undefined finding {fid}.")
            elif item_id not in findings[fid]["checklist_items"]:
                errors.append(f"coverage {item_id} lists {fid} but that finding does not list {item_id}.")

    referenced = set()
    for c in coverage.values():
        referenced.update(c["finding_ids"])
    for fid, f in findings.items():
        src = f["comparator_source"]
        if src and src != "SAP" and src not in docs:
            errors.append(f"{fid}.comparator_source '{src}' is not a defined document or 'SAP'.")
        if f.get("report_module") and f["report_module"] not in report_layout.MODULES:
            errors.append(f"{fid}: unknown report_module '{f['report_module']}'.")
        if not focused:
            for item_id in f["checklist_items"]:
                c = coverage.get(item_id)
                if not c or c["status"] != "finding" or fid not in c["finding_ids"]:
                    errors.append(f"{fid} lists {item_id} but that item's coverage does not list {fid}.")
            if f["dimension"] != "MTH" and fid not in referenced:
                errors.append(f"{fid} is not referenced by any coverage record.")
    for x in grouped["crosswalk"]:
        for fid in x["finding_ids"]:
            if fid not in findings:
                errors.append(f"crosswalk {x['row_id']} references undefined finding {fid}.")
    if not focused and review["checklist_version"] in {"1.1.0","1.2.0"}:
        try:
            analysis_ids = review.get("analysis_ids", [])
            if not analysis_ids or len(set(analysis_ids)) != len(analysis_ids) or "研究" in analysis_ids:
                raise ValueError("SAP review requires distinct analysis_ids (use a scoped unidentified analysis for an excerpt)")
            if "MTH" not in review["dimensions_in_scope"]:
                raise ValueError("Current SAP review requires MTH coverage")
            units = review.get("unit_ids") or ["研究"]
            if len(set(units)) != len(units) or set(units) & set(analysis_ids):
                raise ValueError("unit_ids and analysis_ids require distinct identifiers")
            depth.validate_depth(grouped["sentence"], grouped["peer"], units, analysis_ids, findings,
                                 grouped["passage"], require_peer_coverage=review["checklist_version"] != "1.2.0")
            if review["checklist_version"]=="1.2.0":
                for f in findings.values():
                    rc.required(f, ["judgment"])
                report_layout.validate_presentation(findings, grouped["sentence"], grouped["peer"], units + analysis_ids)
                rc.validate(grouped["inventory"],grouped["comparison"],docs,findings,"sap",analysis_ids)
                if coverage.get("PRG-14",{}).get("status")=="pass":
                    rc.require_field_support(grouped["inventory"],grouped["comparison"],"sap")

        except ValueError as exc:
            errors.append(str(exc))
    return errors, grouped


# ---------------------------------------------------------------- workbook

def build_workbook(grouped: dict, checklist: dict, out_path: Path, mode: str | None = None) -> None:
    review = grouped["review"][0]
    effective_mode = resolve_mode(review, mode)
    if effective_mode == "focused":
        wb, _ = report_layout.build_focused(grouped, checklist, TRACKING_STATUS)
        with io.BytesIO() as buf:
            wb.save(buf)
            with out_path.open("xb") as target:
                target.write(buf.getbuffer())
        return
    if review["checklist_version"] == "1.2.0":
        wb, _ = report_layout.build(grouped, checklist, TRACKING_STATUS)
        with io.BytesIO() as buf:
            wb.save(buf)
            with out_path.open("xb") as target:
                target.write(buf.getbuffer())
        return
    if review["checklist_version"] == "1.1.0":
        docs = {d["document_id"]: d for d in grouped["document"]}
        overview = [("SAP",review["title"]),("日期",review["review_date"]),("研究设计",", ".join(review["design_tags"])),
                    ("材料范围",depth.join(*review["limitations"]))]
        overview.extend((d["document_id"], depth.join(d["title"], d["version"], d["file_name"])) for d in docs.values())
        comments = []
        for f in grouped["finding"]:
            src = docs.get(f["comparator_source"], {})
            source = depth.join(f["comparator_source"], src.get("title"), src.get("version"), f["comparator_locator"], f["comparator_excerpt"])
            basis = {b["id"]: b for b in checklist["basis_register"]}
            references = [depth.join(basis[b["id"]]["citation"], b["locator"], basis[b["id"]]["url"])
                          for item in f["checklist_items"] for b in checklist["by_id"][item]["basis"]
                          if basis[b["id"]]["url"]]
            source = depth.join(source, *dict.fromkeys(references))
            comments.append((f["finding_id"], f["severity"], depth.join(f["sap_locator"],f["sap_excerpt"]),
                             depth.join(f["issue"],f["rationale"]),f["recommendation"],source or depth.join(docs[review["sap_document_id"]]["title"],f["sap_locator"]),
                             "Open",""))
        extra = [[r["item_id"],"",checklist["by_id"][r["item_id"]]["title"],"","","",r["status"],r["note"],", ".join(r["finding_ids"])]
                 for r in grouped["coverage"]]
        extra.extend([r["row_id"],r["group"],r["parameter"],depth.join(r["sap_locator"],r["sap_value"]),"",
                      depth.join(r["protocol_locator"],r["protocol_value"]),r["match"],r["note"],", ".join(r["finding_ids"])] for r in grouped["crosswalk"])
        wb = depth.workbook(overview,comments,grouped["sentence"],grouped["peer"],extra,TRACKING_STATUS)
        with io.BytesIO() as buf:
            wb.save(buf)
            with out_path.open("xb") as target:
                target.write(buf.getbuffer())
        return
    from openpyxl import Workbook
    from openpyxl.formatting.rule import FormulaRule
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

    review = grouped["review"][0]
    header_fill = PatternFill("solid", fgColor="1F3864")
    header_font = Font(bold=True, color="FFFFFF")
    wrap = Alignment(wrap_text=True, vertical="top")
    sev_fill = {"Critical": "F8CBAD", "Major": "FCE4D6", "Minor": "FFF2CC", "Editorial": "E2EFDA"}

    wb = Workbook()

    def append_text_row(ws, values):
        ws.append(values)
        for cell in ws[ws.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"

    def table(ws, headers, rows, widths):
        ws.append([h for h, _ in headers])
        for col, _ in enumerate(headers, 1):
            cell = ws.cell(row=1, column=col)
            cell.fill, cell.font = header_fill, header_font
            cell.alignment = Alignment(wrap_text=True, vertical="center")
        for row in rows:
            append_text_row(ws, row)
        for col, width in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(col)].width = width
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                cell.alignment = wrap
        ws.row_dimensions[1].height = 32
        ws.freeze_panes = "B2"
        if rows:
            ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{len(rows) + 1}"

    # Read Me
    ws = wb.active
    ws.title = "Read Me"
    lines = [
        ("SAP Review Issue Log / SAP 审阅问题清单", True),
        (review["title"], True),
        ("", False),
        ("Status: AI-assisted review draft. Every finding requires confirmation by a qualified "
         "statistician. This log is not an approval or a regulatory compliance assessment. / "
         "状态：AI 辅助审阅草稿，所有问题须经合格统计师确认；本清单不代表批准或法规合规结论。", False),
        ("", False),
        (f"Review ID: {review['review_id']}", False),
        (f"Review date: {review['review_date']}", False),
        (f"Reviewer: {review['reviewer']}", False),
        (f"Checklist version: {review['checklist_version']}", False),
        (f"Dimensions in scope: {', '.join(review['dimensions_in_scope'])}", False),
        (f"Design tags: {', '.join(review['design_tags']) or '(all only)'}", False),
        ("", False),
        ("Severity / 严重度", True),
        ("Critical: primary or key secondary analysis cannot be done as written, or answers a "
         "different question than the Protocol. / 主要或关键次要分析无法按现文执行，或与方案问题不一致。", False),
        ("Major: likely to change secondary, sensitivity, or safety results, or an important "
         "derivation is ambiguous. / 可能影响次要、敏感性或安全性结果，或重要衍生规则有歧义。", False),
        ("Minor: limited effect on results; clarification needed. / 对结果影响有限，需澄清。", False),
        ("Editorial: wording, formatting, cross-references. / 文字、格式、交叉引用。", False),
        ("n/a: out-of-scope observation (methodology), not ranked in v1. / 范围外观察（方法学），v1 不分级。", False),
        ("", False),
        ("Tracking: update Status, Author Response and Reviewer Follow-up on the Findings sheet; "
         "Summary counts update automatically. / 跟踪：在 Findings 表更新状态与回复，Summary 自动汇总。", False),
        ("", False),
        ("Limitations / 局限", True),
    ] + [(f"- {x}", False) for x in (review["limitations"] or ["None recorded."])]
    for text, bold in lines:
        append_text_row(ws, [text])
        ws.cell(row=ws.max_row, column=1).font = Font(bold=bold, size=12 if bold else 11)
        ws.cell(row=ws.max_row, column=1).alignment = Alignment(wrap_text=True, vertical="top")
    ws.column_dimensions["A"].width = 120

    # Findings
    sev_order = {s: i for i, s in enumerate(SEVERITIES)}
    findings = sorted(grouped["finding"], key=lambda f: (sev_order[f["severity"]], f["finding_id"]))
    docs = {d["document_id"]: d for d in grouped["document"]}

    def source_label(src):
        if src in docs:
            d = docs[src]
            return f"{src} {d['role']} v{d['version']}"
        return src

    f_headers = [
        ("Finding ID\n问题编号", 11), ("Severity\n严重度", 11), ("Dimension\n维度", 10),
        ("Type\n类型", 14), ("Checklist Items\n检查项", 14), ("SAP Locator\nSAP 位置", 16),
        ("SAP Excerpt\nSAP 原文", 40), ("Comparator Source\n对照来源", 16),
        ("Comparator Locator\n对照位置", 16), ("Comparator Excerpt\n对照原文", 40),
        ("Issue\n问题描述", 45), ("Recommendation\n建议", 40), ("Severity Rationale\n分级理由", 30),
        ("Confidence\n置信度", 11), ("Verification\n核验", 14), ("Status\n状态", 11),
        ("Author Response\n作者回复", 30), ("Reviewer Follow-up\n审阅跟进", 30),
        ("Resolved In Version\n解决版本", 14),
    ]
    rows = [[f["finding_id"], f["severity"], f["dimension"], f["type"],
             ", ".join(f["checklist_items"]), f["sap_locator"], f["sap_excerpt"],
             source_label(f["comparator_source"]), f["comparator_locator"],
             f["comparator_excerpt"], f["issue"], f["recommendation"], f["rationale"],
             f["confidence"], f["verification"], "Open", "", "", ""] for f in findings]
    ws = wb.create_sheet("Findings")
    table(ws, f_headers, rows, [w for _, w in f_headers])
    last = max(len(rows) + 1, 2)
    status_dv = DataValidation(type="list", formula1='"' + ",".join(TRACKING_STATUS) + '"',
                               allow_blank=False)
    ws.add_data_validation(status_dv)
    status_dv.add(f"P2:P{max(last, 500)}")
    for sev, color in sev_fill.items():
        ws.conditional_formatting.add(
            f"B2:B{max(last, 500)}",
            FormulaRule(formula=[f'$B2="{sev}"'], fill=PatternFill("solid", fgColor=color)))

    # Summary (formulas so it follows edits on Findings)
    ws = wb.create_sheet("Summary", 1)
    ws.append(["Findings by severity and dimension / 按严重度与维度统计"])
    ws.cell(row=1, column=1).font = Font(bold=True, size=12)
    dims = FINDING_DIMENSIONS
    ws.append(["Severity"] + dims + ["Total", "Open"])
    for col in range(1, len(dims) + 4):
        c = ws.cell(row=2, column=col)
        c.fill, c.font = header_fill, header_font
    for r, sev in enumerate(SEVERITIES, start=3):
        ws.cell(row=r, column=1, value=sev)
        for ci, dim in enumerate(dims, start=2):
            ws.cell(row=r, column=ci,
                    value=f'=COUNTIFS(Findings!$B:$B,"{sev}",Findings!$C:$C,"{dim}")')
        ws.cell(row=r, column=len(dims) + 2, value=f'=COUNTIF(Findings!$B:$B,"{sev}")')
        ws.cell(row=r, column=len(dims) + 3,
                value=f'=COUNTIFS(Findings!$B:$B,"{sev}",Findings!$P:$P,"Open")')
    tot_row = 3 + len(SEVERITIES)
    ws.cell(row=tot_row, column=1, value="Total").font = Font(bold=True)
    for ci in range(2, len(dims) + 4):
        col = get_column_letter(ci)
        ws.cell(row=tot_row, column=ci, value=f"=SUM({col}3:{col}{tot_row - 1})").font = Font(bold=True)

    start = tot_row + 2
    ws.cell(row=start, column=1, value="Checklist coverage / 检查项覆盖").font = Font(bold=True, size=12)
    ws.cell(row=start + 1, column=1, value="Status")
    for ci, dim in enumerate(DIMENSIONS, start=2):
        ws.cell(row=start + 1, column=ci, value=dim)
    ws.cell(row=start + 1, column=len(DIMENSIONS) + 2, value="Total")
    for col in range(1, len(DIMENSIONS) + 3):
        c = ws.cell(row=start + 1, column=col)
        c.fill, c.font = header_fill, header_font
    for r, status in enumerate(COVERAGE_STATUS, start=start + 2):
        ws.cell(row=r, column=1, value=status)
        for ci, dim in enumerate(DIMENSIONS, start=2):
            ws.cell(row=r, column=ci,
                    value=f'=COUNTIFS(\'Checklist Coverage\'!$B:$B,"{dim}",'
                          f'\'Checklist Coverage\'!$E:$E,"{status}")')
        ws.cell(row=r, column=len(DIMENSIONS) + 2,
                value=f'=COUNTIF(\'Checklist Coverage\'!$E:$E,"{status}")')
    ws.column_dimensions["A"].width = 18
    for ci in range(2, len(dims) + 4):
        ws.column_dimensions[get_column_letter(ci)].width = 10

    # Checklist Coverage
    coverage = {c["item_id"]: c for c in grouped["coverage"]}
    applicable = {i["id"] for i in applicable_items(checklist, review)}
    c_headers = [("Item ID\n检查项", 11), ("Dimension\n维度", 10), ("Title\n标题", 30),
                 ("Check\n检查内容", 60), ("Coverage\n结论", 15), ("Finding IDs\n问题编号", 16),
                 ("Note\n说明", 45), ("Basis\n依据", 30), ("Applicable\n适用", 10)]
    rows = []
    for item in checklist["items"]:
        if item["dimension"] not in review["dimensions_in_scope"]:
            continue
        c = coverage.get(item["id"])
        status = c["status"] if c else "not-applicable"
        note = c["note"] if c else "Not applicable to the recorded design tags."
        basis = "; ".join(f"{b['id']} ({b['locator']})" for b in item["basis"])
        rows.append([item["id"], item["dimension"], item["title"], item["check"], status,
                     ", ".join(c["finding_ids"]) if c else "", note, basis,
                     "yes" if item["id"] in applicable else "no"])
    ws = wb.create_sheet("Checklist Coverage")
    table(ws, c_headers, rows, [w for _, w in c_headers])

    # Crosswalk
    x_headers = [("Row ID", 9), ("Group\n类别", 16), ("Parameter\n参数", 24),
                 ("SAP Value\nSAP 值", 32), ("SAP Locator\nSAP 位置", 16),
                 ("Protocol Value\n方案值", 32), ("Protocol Locator\n方案位置", 16),
                 ("Match\n一致性", 14), ("Finding IDs\n问题编号", 14), ("Note\n说明", 36)]
    rows = [[x["row_id"], x["group"], x["parameter"], x["sap_value"], x["sap_locator"],
             x["protocol_value"], x["protocol_locator"], x["match"],
             ", ".join(x["finding_ids"]), x["note"]]
            for x in sorted(grouped["crosswalk"], key=lambda x: x["row_id"])]
    ws = wb.create_sheet("Protocol-SAP Crosswalk")
    table(ws, x_headers, rows, [w for _, w in x_headers])
    for value, color in (("mismatch", "F8CBAD"), ("unclear", "FFF2CC")):
        ws.conditional_formatting.add(
            f"H2:H{max(len(rows) + 1, 2)}",
            FormulaRule(formula=[f'$H2="{value}"'], fill=PatternFill("solid", fgColor=color)))

    # Documents
    d_headers = [("Document ID", 12), ("Role\n角色", 18), ("Title\n标题", 40),
                 ("Version\n版本", 12), ("Date\n日期", 14), ("File\n文件", 36)]
    rows = [[d["document_id"], d["role"], d["title"], d["version"], d["date"], d["file_name"]]
            for d in sorted(grouped["document"], key=lambda d: d["document_id"])]
    ws = wb.create_sheet("Documents")
    table(ws, d_headers, rows, [w for _, w in d_headers])

    # Basis
    b_headers = [("Basis ID", 16), ("Citation\n来源", 70), ("URL", 50), ("Verification\n核验", 30)]
    rows = [[b["id"], b["citation"], b["url"], b["verification"]] for b in checklist["basis_register"]]
    ws = wb.create_sheet("Basis")
    table(ws, b_headers, rows, [w for _, w in b_headers])

    tmp = out_path.with_name(out_path.name + ".tmp")
    wb.save(tmp)
    tmp.replace(out_path)


# ---------------------------------------------------------------- CLI

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_add = sub.add_parser("add")
    p_add.add_argument("--run-dir", required=True, type=Path)
    p_add.add_argument("--type", required=True, choices=list(SCHEMAS))
    src = p_add.add_mutually_exclusive_group(required=True)
    src.add_argument("--json")
    src.add_argument("--json-file", type=Path)
    p_imp = sub.add_parser("import-bundle")
    p_imp.add_argument("--run-dir", required=True, type=Path)
    p_imp.add_argument("--input", required=True, type=Path)
    p_check = sub.add_parser("check")
    p_check.add_argument("--run-dir", required=True, type=Path)
    p_check.add_argument("--mode", choices=REVIEW_MODES, default=None)
    p_build = sub.add_parser("build")
    p_build.add_argument("--run-dir", required=True, type=Path)
    p_build.add_argument("--out", required=True, type=Path)
    p_build.add_argument("--mode", choices=REVIEW_MODES, default=None)
    args = parser.parse_args(argv)

    checklist = load_checklist()
    try:
        if args.cmd == "add":
            raw = args.json if args.json is not None else args.json_file.read_text(encoding="utf-8")
            rec = append_record(args.run_dir, args.type, raw, checklist)
            print(f"OK: staged {args.type} {rec[ID_FIELD[args.type]]}")
            return 0
        if args.cmd == "import-bundle":
            counts = import_bundle(args.run_dir, args.input, checklist)
            print(f"OK: imported {counts}")
            return 0
        records = read_staged(args.run_dir)
        errors, grouped = check_records(records, checklist, mode=args.mode)
        if errors:
            print(f"CHECK FAILED ({len(errors)} problem(s)):")
            for e in errors:
                print(f"  - {e}")
            return 1
        counts = {t: len(v) for t, v in grouped.items()}
        if args.cmd == "check":
            print(f"CHECK OK: {counts}")
            return 0
        if args.out.exists():
            print(f"Refusing to overwrite existing file: {args.out}")
            return 1
        args.out.parent.mkdir(parents=True, exist_ok=True)
        build_workbook(grouped, checklist, args.out, mode=args.mode)
        print(f"BUILT: {args.out} {counts}")
        return 0
    except RecordError as exc:
        print(f"REJECTED: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
