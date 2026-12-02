#!/usr/bin/env python3
"""Deterministic corpus indexing, evidence validation, graph building, and query execution."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import unicodedata
from collections import Counter, defaultdict, deque
from pathlib import Path
from xml.etree import ElementTree as ET

SCHEMA_VERSION = "1.0"
TEXT_KEYS = ("text", "content", "paragraph_text", "body", "plain_text", "passage", "paragraph")
ID_KEYS = ("paragraph_id", "paragraphId", "para_id", "pid", "jats_id", "xml_id", "p_id", "id")
SOURCE_KEYS = ("source_id", "sourceId", "paper_id", "document_id", "doc_id", "sid")
SECTION_KEYS = ("section", "section_title", "sectionTitle", "heading", "head")
AUTHORS_KEYS = ("authors", "author", "creator", "creators")
TITLE_KEYS = ("title", "article_title", "articleTitle")
DOI_KEYS = ("doi", "DOI", "article_doi")
LICENSE_KEYS = ("license", "licence", "rights", "copyright")
NON_MATERIAL_NAMES = {
    "case.json", "corpus-manifest.json", "manifest.json", "material.json",
    "task.md", "readme.md", "readme.txt", "resources.yaml", "result.json",
    "graph.json", "extraction.json", "queries.json", "validation-report.json",
    "interface-example.json",
}
ENTITY_TYPES = {
    "researcher", "material", "material_instance", "method", "model_instance",
    "task", "metric", "dataset", "conclusion",
}
SCOPES = {"generic_concept", "study_specific", "instance"}
CLAIM_STATUSES = {"own_result", "reported_by_others", "hypothesis"}
STRENGTHS = {"direct", "indirect", "inferred"}
POLARITIES = {"positive", "negative"}
PREDICATES = {
    "uses", "investigates", "evaluates", "synthesized_from", "measured_on",
    "reports_value", "compares", "outperforms", "supports", "contradicts",
    "predicts", "based_on", "calibrated_on", "has_condition",
}
NEGATION_RE = re.compile(r"\b(?:not|no|never|without|cannot|can't|didn't|doesn't|rather than)\b", re.I)
FALLBACK_KEYWORDS = {
    "entities": "nodes", "nodes": "nodes", "knowledge_graph": "graph",
    "relations": "edges", "edges": "edges", "aliases": "alignment_decisions",
    "alias_decisions": "alignment_decisions", "merge_log": "alignment_decisions",
    "queries": "queries", "query_results": "queries", "claims": "claims",
    "evidence": "evidence_index", "evidence_index": "evidence_index",
    "coverage": "coverage", "status": "status", "uncertainties": "uncertainties",
    "uncertainty": "uncertainties", "conflicts": "conflicts",
    "conflict_log": "conflicts", "changes": "changes", "sources": "sources",
    "graph": "graph", "validation": "validation", "summary": "summary",
    "case_identifiers": "case_identifiers", "case_id": "case_id",
}


def now_utc() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(value, ensure_ascii=False, indent=2, sort_keys=False) + "\n"
    path.write_text(payload, encoding="utf-8", newline="\n")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def norm(value) -> str:
    text = unicodedata.normalize("NFKC", str(value or ""))
    return re.sub(r"\s+", " ", text).strip()


def folded(value) -> str:
    text = norm(value)
    replacements = {
        "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
        "\u2013": "-", "\u2014": "-", "\u2212": "-", "\u00a0": " ",
    }
    for source, target in replacements.items():
        text = text.replace(source, target)
    return re.sub(r"\s+", " ", text).strip()


def lookup_key(value) -> str:
    return re.sub(r"[^0-9a-zA-Z\u3400-\u9fff]+", "", folded(value)).casefold()


def normalized_doi(value) -> str:
    text = norm(value).casefold()
    text = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", text)
    text = re.sub(r"^doi:\s*", "", text)
    return text.strip()


def issue(code: str, message: str, item_id: str = "", severity: str = "error"):
    return {"code": code, "message": message, "item_id": item_id, "severity": severity}


def deep_find(value, keys, max_depth: int = 8, depth: int = 0):
    if depth > max_depth:
        return None
    if isinstance(value, dict):
        for key in keys:
            if key in value and value[key] not in (None, "", [], {}):
                return value[key]
        for item in value.values():
            found = deep_find(item, keys, max_depth, depth + 1)
            if found is not None:
                return found
    elif isinstance(value, list):
        for item in value:
            found = deep_find(item, keys, max_depth, depth + 1)
            if found is not None:
                return found
    return None


def first_value(mapping, keys):
    if not isinstance(mapping, dict):
        return None
    for key in keys:
        if key in mapping and mapping[key] not in (None, "", [], {}):
            return mapping[key]
    return None


def contract_raw_fields(case: dict) -> dict:
    contract = case.get("output_contract") or case.get("outputContract") or {}
    if isinstance(contract, dict) and isinstance(contract.get("properties"), dict):
        fields = dict(contract["properties"])
        for name in contract.get("required", []) if isinstance(contract.get("required"), list) else []:
            fields.setdefault(name, "")
        return fields
    if isinstance(contract, dict):
        for key in ("fields", "required_fields", "required"):
            if isinstance(contract.get(key), dict):
                return contract[key]
            if isinstance(contract.get(key), list):
                return {str(item.get("name", item.get("path", item))) if isinstance(item, dict) else str(item): "" for item in contract[key]}
        reserved = {"type", "title", "description", "$schema", "additionalProperties"}
        return {key: value for key, value in contract.items() if key not in reserved}
    if isinstance(contract, list):
        return {str(item.get("name", item.get("path", item))) if isinstance(item, dict) else str(item): "" for item in contract}
    return {}


def contract_fields(case: dict) -> list[str]:
    return [field for field in contract_raw_fields(case) if field]


def case_identifier(case: dict) -> str:
    return str(first_value(case, ("case_id", "caseId", "id", "case")) or "unknown")


def identifiers_from(case: dict, manifest: dict | None = None, sources: list[dict] | None = None) -> dict:
    identifiers = {}
    for key in ("case_id", "caseId", "id", "corpus_id", "material_version", "version"):
        value = first_value(case, (key,))
        if value is None and manifest:
            value = first_value(manifest, (key,))
        if value is not None:
            identifiers["case_id" if key == "caseId" else key] = value
    identifiers.setdefault("case_id", case_identifier(case))
    if sources:
        identifiers["source_ids"] = [source.get("source_id") for source in sources]
    return identifiers


def present(value) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict)):
        return True
    return True


def nested_get(value, path):
    current = value
    for part in str(path).split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def nested_set(value: dict, path: str, item) -> None:
    parts = str(path).split(".")
    current = value
    for part in parts[:-1]:
        child = current.get(part)
        if not isinstance(child, dict):
            child = {}
            current[part] = child
        current = child
    current[parts[-1]] = item


def source_key_for_filename(name: str) -> str:
    lower = name.casefold()
    if "secondary" in lower:
        return "P2"
    if "primary" in lower:
        return "P1"
    return "P?"


def file_kind(path: Path) -> str:
    suffix = path.suffix.casefold()
    if suffix == ".json":
        return "json"
    if suffix in {".xml", ".jats", ".nxml"}:
        return "xml"
    if suffix == ".pdf":
        return "pdf"
    if suffix in {".md", ".txt", ".text"}:
        return "text"
    head = path.read_bytes()[:256] if path.is_file() else b""
    if head.startswith(b"%PDF"):
        return "pdf"
    stripped = head.decode("utf-8", "replace").lstrip()
    if stripped.startswith("<"):
        return "xml"
    if stripped.startswith("{") or stripped.startswith("["):
        return "json"
    return "text"


def manifest_records(manifest) -> list[dict]:
    if not isinstance(manifest, dict):
        return []
    for key in ("documents", "papers", "sources", "items"):
        value = manifest.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
        if isinstance(value, dict):
            rows = []
            for source_id, item in value.items():
                if isinstance(item, dict):
                    row = dict(item)
                    row.setdefault("source_id", source_id)
                    rows.append(row)
            return rows
    return []


def select_material_files(input_dir: Path, manifest_docs: list[dict]):
    primary = input_dir / "primary-material.json"
    secondary = input_dir / "secondary-material.json"
    if primary.is_file() and secondary.is_file():
        return [(primary, "primary"), (secondary, "secondary")]
    aggregate = input_dir / "material.json"
    if aggregate.is_file():
        return [(aggregate, "aggregate")]
    candidates = []
    for path in sorted(input_dir.iterdir()):
        if not path.is_file() or path.name.casefold() in NON_MATERIAL_NAMES:
            continue
        if path.name.startswith("."):
            continue
        lower = path.name.casefold()
        if "material" in lower or "paper" in lower or "paragraph" in lower or "fulltext" in lower:
            candidates.append(path)
    return [(path, "discovered") for path in candidates[:4]]


def root_metadata(document, role: str):
    metadata = {}
    if not isinstance(document, dict):
        return metadata
    metadata["source_id"] = first_value(document, SOURCE_KEYS)
    metadata["doi"] = first_value(document, DOI_KEYS)
    metadata["title"] = first_value(document, TITLE_KEYS)
    metadata["authors"] = first_value(document, AUTHORS_KEYS)
    metadata["license"] = first_value(document, LICENSE_KEYS)
    metadata["role"] = document.get("role") or role
    for key in ("journal", "year", "publisher", "url", "corpus_id", "material_version"):
        if document.get(key) is not None:
            metadata[key] = document[key]
    if not metadata.get("source_id"):
        metadata["source_id"] = source_key_for_filename(str(document.get("_filename", "")))
    return metadata


def walk_paragraphs(value, inherited_source=None, inherited_section="", depth=0):
    if depth > 20:
        return []
    if isinstance(value, list):
        rows = []
        for item in value:
            rows.extend(walk_paragraphs(item, inherited_source, inherited_section, depth + 1))
        return rows
    if not isinstance(value, dict):
        return []
    source_id = str(first_value(value, SOURCE_KEYS) or inherited_source or "")
    section = str(first_value(value, SECTION_KEYS) or inherited_section or "")
    text = first_value(value, TEXT_KEYS)
    paragraph_id = first_value(value, ID_KEYS)
    rows = []
    if isinstance(text, str) and norm(text):
        row = {
            "source_id": source_id,
            "paragraph_id": str(paragraph_id) if paragraph_id not in (None, "") else None,
            "section": section,
            "text": text,
            "id_derived": bool(value.get("id_derived", False)),
        }
        if not row["paragraph_id"]:
            row["_missing_id"] = True
        rows.append(row)
        return rows
    for key, child in value.items():
        if key in TEXT_KEYS or key in ID_KEYS:
            continue
        rows.extend(walk_paragraphs(child, source_id or inherited_source, section or inherited_section, depth + 1))
    return rows


def xml_local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].split(":")[-1].casefold()


def parse_xml_material(path: Path, role: str, fallback_source: str):
    root = ET.fromstring(path.read_text(encoding="utf-8", errors="replace"))
    doi = None
    title = None
    authors = []
    paragraphs = []
    section_stack = []
    for element in root.iter():
        local = xml_local_name(element.tag)
        if local == "article-id" and element.get("pub-id-type", "").casefold() == "doi" and element.text:
            doi = norm(element.text)
        elif local == "article-title" and element.text:
            title = norm("".join(element.itertext()))
        elif local == "surname" and element.text:
            authors.append(norm(element.text))
        if local in {"sec", "section"}:
            label = next((child for child in element if xml_local_name(child.tag) in {"title", "label"}), None)
            if label is not None:
                section_stack = [norm("".join(label.itertext()))]
        if local == "p":
            paragraph_id = next((element.get(key) for key in ("id", "pid", "xml:id") if element.get(key)), None)
            text = norm("".join(element.itertext()))
            if text:
                paragraphs.append({
                    "source_id": fallback_source,
                    "paragraph_id": str(paragraph_id) if paragraph_id else None,
                    "section": section_stack[-1] if section_stack else "",
                    "text": text,
                    "id_derived": False,
                })
    metadata = {
        "source_id": fallback_source,
        "doi": doi,
        "title": title,
        "authors": authors or None,
        "role": role,
        "license": None,
    }
    return metadata, paragraphs


def parse_pdf_material(path: Path, role: str, fallback_source: str):
    executable = shutil.which("pdftotext")
    if not executable:
        return {"source_id": fallback_source, "role": role}, [], [issue(
            "pdf_text_tool_unavailable",
            "PDF supplied but pdftotext is unavailable; no stable paragraph IDs can be produced.",
            path.name,
            "warning",
        )]
    completed = subprocess.run([executable, "-layout", "-enc", "UTF-8", str(path), "-"], capture_output=True, text=True, timeout=60)
    if completed.returncode != 0:
        return {"source_id": fallback_source, "role": role}, [], [issue(
            "pdf_parse_failed", completed.stderr.strip() or "pdftotext failed", path.name
        )]
    blocks = [norm(block) for block in re.split(r"\n\s*\n", completed.stdout) if norm(block)]
    rows = [{
        "source_id": fallback_source,
        "paragraph_id": None,
        "section": "",
        "text": block,
        "id_derived": False,
    } for block in blocks]
    return {"source_id": fallback_source, "role": role}, rows, [issue(
        "paragraph_ids_unavailable",
        "PDF text was extracted, but no source-native paragraph IDs were supplied. Paragraphs will be skipped instead of assigned invented IDs.",
        path.name,
        "warning",
    )]


def manifest_match(records: list[dict], filename: str, source_id: str | None, role: str):
    for record in records:
        if str(record.get("file") or record.get("filename") or record.get("path") or "") == filename:
            return record
    for record in records:
        if source_id and str(record.get("source_id") or "") == source_id:
            return record
    for record in records:
        if str(record.get("role") or "").casefold() == role.casefold():
            return record
    return None


def inspect_corpus(input_dir: Path, work: Path, output: Path) -> dict:
    started = time.perf_counter()
    work.mkdir(parents=True, exist_ok=True)
    output.mkdir(parents=True, exist_ok=True)
    case_path = input_dir / "case.json"
    task_path = input_dir / "task.md"
    diagnostics = []
    case = {}
    if case_path.is_file():
        try:
            case = read_json(case_path)
        except Exception as exc:
            diagnostics.append(issue("case_parse_error", str(exc), "case.json"))
    else:
        diagnostics.append(issue("case_missing", "Required /input/case.json is missing", "case.json"))
    task_text = ""
    if task_path.is_file():
        task_text = task_path.read_text(encoding="utf-8-sig")
    else:
        diagnostics.append(issue("task_missing", "Required /input/task.md is missing", "task.md"))
    manifest = {}
    manifest_path = input_dir / "corpus-manifest.json"
    if manifest_path.is_file():
        try:
            manifest = read_json(manifest_path)
        except Exception as exc:
            diagnostics.append(issue("manifest_parse_error", str(exc), "corpus-manifest.json"))
    else:
        diagnostics.append(issue("manifest_missing", "corpus-manifest.json is required for the two-paper case", "corpus-manifest.json", "warning"))
    records = manifest_records(manifest)
    material_files = select_material_files(input_dir, records)
    if not material_files:
        diagnostics.append(issue("materials_missing", "No primary/secondary or aggregate material file was found", "input"))
    sources = []
    paragraphs = []
    skipped = []
    seen_source_files = set()
    for path, role in material_files:
        if path in seen_source_files or not path.is_file():
            continue
        seen_source_files.add(path)
        kind = file_kind(path)
        fallback_source = "P1" if role == "primary" else ("P2" if role == "secondary" else path.stem)
        metadata = {"source_id": fallback_source, "role": role}
        file_rows = []
        try:
            if kind == "json":
                document = read_json(path)
                document["_filename"] = path.name
                metadata.update(root_metadata(document, role))
                file_rows = walk_paragraphs(document, metadata.get("source_id") or fallback_source)
            elif kind == "xml":
                metadata, file_rows = parse_xml_material(path, role, fallback_source)
            elif kind == "pdf":
                metadata, file_rows, extra = parse_pdf_material(path, role, fallback_source)
                diagnostics.extend(extra)
            else:
                diagnostics.append(issue("unsupported_material_format", "Only JSON, JATS/XML, and PDF materials can be indexed", path.name))
                continue
        except Exception as exc:
            diagnostics.append(issue("source_parse_error", f"{path.name}: {exc}", path.name))
            continue
        material_sha = sha256_file(path)
        metadata["material_file"] = path.name
        metadata["material_sha256"] = material_sha
        metadata["sha256"] = material_sha
        metadata["paragraph_count"] = len([row for row in file_rows if row.get("paragraph_id")])
        metadata["skipped_paragraph_count"] = len([row for row in file_rows if not row.get("paragraph_id")])
        record = manifest_match(records, path.name, metadata.get("source_id"), role)
        if record:
            for key in ("source_id", "doi", "title", "authors", "license", "journal", "year", "role"):
                if record.get(key) not in (None, "", [], {}) and metadata.get(key) in (None, "", [], {}):
                    metadata[key] = record[key]
            if record.get("source_id") and metadata.get("source_id") in (None, "", fallback_source):
                metadata["source_id"] = record["source_id"]
            if record.get("doi") and metadata.get("doi") and normalized_doi(record["doi"]) != normalized_doi(metadata["doi"]):
                diagnostics.append(issue("manifest_doi_mismatch", "Manifest DOI differs from the paper root", str(metadata.get("source_id"))))
            metadata["declared_source_hash"] = record.get("source_hash") or record.get("source_sha256")
            metadata["source_hash_verified"] = None
            ref_name = record.get("hash_file") or record.get("source_file") or record.get("source_path")
            if metadata["declared_source_hash"] and ref_name:
                reference = input_dir / str(ref_name)
                if reference.is_file():
                    metadata["source_hash_verified"] = sha256_file(reference).casefold() == str(metadata["declared_source_hash"]).casefold()
                    if not metadata["source_hash_verified"]:
                        diagnostics.append(issue("source_hash_mismatch", "Declared source hash differs from referenced file", str(metadata.get("source_id"))))
            if not metadata.get("license"):
                diagnostics.append(issue("manifest_license_missing", "Redistribution license is not declared", str(metadata.get("source_id")), "warning"))
        elif role != "aggregate":
            diagnostics.append(issue("manifest_source_missing", "Paper is not declared in corpus-manifest.json", path.name, "warning"))
        for row in file_rows:
            row["source_id"] = str(row.get("source_id") or metadata.get("source_id") or fallback_source)
            if not row.get("paragraph_id"):
                skipped.append({
                    "source_id": row["source_id"], "source_file": path.name,
                    "section": row.get("section", ""), "reason": "missing_explicit_paragraph_id",
                    "message": "Skipped because no source-native paragraph ID was supplied.",
                })
                continue
            paragraphs.append({
                "source_id": row["source_id"],
                "paragraph_id": str(row["paragraph_id"]),
                "section": row.get("section", ""),
                "text": row.get("text", ""),
                "source_file": path.name,
                "id_derived": bool(row.get("id_derived", False)),
            })
        if role != "aggregate" and metadata.get("source_id"):
            sources.append(metadata)
    if material_files and any(role == "aggregate" for _, role in material_files):
        grouped = {}
        for row in paragraphs:
            grouped.setdefault(row["source_id"], []).append(row)
        sources = []
        for source_id, rows in sorted(grouped.items()):
            record = next((item for item in records if str(item.get("source_id")) == source_id), {})
            metadata = {
                "source_id": source_id, "doi": record.get("doi"), "title": record.get("title"),
                "authors": record.get("authors"), "license": record.get("license"),
                "role": record.get("role"), "journal": record.get("journal"), "year": record.get("year"),
                "material_file": "material.json", "material_sha256": sha256_file(input_dir / "material.json"),
                "sha256": sha256_file(input_dir / "material.json"), "paragraph_count": len(rows),
                "skipped_paragraph_count": sum(1 for item in skipped if item["source_id"] == source_id),
            }
            sources.append(metadata)
    source_ids = [str(source.get("source_id")) for source in sources]
    if len(source_ids) != len(set(source_ids)):
        diagnostics.append(issue("duplicate_source_id", "Each independent paper needs a distinct source_id"))
    if len(sources) != 2:
        diagnostics.append(issue("two_sources_required", f"Expected two independent papers, found {len(sources)}", severity="error"))
    nonnull_dois = [normalized_doi(source.get("doi")) for source in sources if source.get("doi")]
    if len(nonnull_dois) != len(set(nonnull_dois)):
        diagnostics.append(issue("duplicate_doi", "Independent papers cannot share a DOI"))
    unique = []
    seen = set()
    for row in paragraphs:
        key = (row["source_id"], row["paragraph_id"])
        if key in seen:
            diagnostics.append(issue("duplicate_paragraph_id", "Duplicate source/paragraph key", f"{key[0]}:{key[1]}", "warning"))
            continue
        seen.add(key)
        unique.append(row)
    for source in sources:
        if not any(row["source_id"] == source["source_id"] for row in unique):
            diagnostics.append(issue("empty_source", "No paragraphs with explicit IDs were readable", source["source_id"]))
    skipped_counts = Counter(item["reason"] for item in skipped)
    index = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": now_utc(),
        "case_id": case_identifier(case),
        "case_identifiers": identifiers_from(case, manifest, sources),
        "task_sha256": sha256_file(task_path) if task_path.is_file() else None,
        "manifest_sha256": sha256_file(manifest_path) if manifest_path.is_file() else None,
        "sources": sources,
        "paragraphs": unique,
        "skipped_paragraph_count": len(skipped),
        "skip_reason_counts": dict(sorted(skipped_counts.items())),
        "skipped_paragraphs": skipped,
        "warnings": diagnostics,
        "inspection_runtime_seconds": round(time.perf_counter() - started, 6),
        "locator_note": "paragraph_id is a source-native JATS/provider ID; it is never a constructed PDF page number.",
    }
    write_json(work / "corpus-index.json", index)
    template = {
        "schema_version": SCHEMA_VERSION,
        "case_id": index["case_id"],
        "alignment_status": "not_assessed",
        "uncertainty_status": "not_assessed",
        "nodes": [],
        "edges": [],
        "alignments": [],
        "uncertainties": [],
        "conflicts": [],
    }
    write_json(work / "extraction-template.json", template)
    write_json(work / "queries-template.json", {
        "queries": [
            {"query_id": "Q1", "question": "REPLACE_AFTER_READING_ACTUAL_GRAPH", "task_requirement": "REPLACE_WITH_TASK_REQUIREMENT", "task_quote": "", "type": "neighbors", "parameters": {"node_id": "REPLACE_WITH_ACTUAL_NODE_ID", "direction": "both"}, "undetermined": []},
            {"query_id": "Q2", "question": "REPLACE_AFTER_READING_ACTUAL_GRAPH", "task_requirement": "REPLACE_WITH_TASK_REQUIREMENT", "task_quote": "", "type": "relation", "parameters": {"predicate": "REPLACE_WITH_ACTUAL_PREDICATE"}, "undetermined": []},
            {"query_id": "Q3", "question": "REPLACE_AFTER_READING_ACTUAL_GRAPH", "task_requirement": "REPLACE_WITH_TASK_REQUIREMENT", "task_quote": "", "type": "search", "parameters": {"text": "REPLACE_WITH_ACTUAL_TERM"}, "undetermined": []},
        ]
    })
    write_skeleton(output, case, index, "Corpus inspection completed; scientific extraction is pending.")
    errors = [item for item in diagnostics if item.get("severity") == "error"]
    return index


def skeleton_for_field(field: str, case: dict):
    key = str(field).casefold()
    if key == "case_id":
        return "" if case_identifier(case) == "unknown" else case_identifier(case)
    if key == "status":
        return "unable_to_judge"
    if key in {"uncertainties", "uncertainty", "conflicts", "conflict_log", "changes"}:
        return [{"status": "in_progress", "reason": "No scientific extraction has been completed yet."}]
    if key in {"entities", "nodes", "edges", "relations", "queries", "claims", "aliases", "evidence", "evidence_index"}:
        return []
    if key == "coverage":
        return {"status": "in_progress", "paragraphs_read": 0}
    return {"status": "in_progress", "reason": "The contract field has not yet been filled from scientific evidence."}


def write_skeleton(output: Path, case: dict, corpus: dict | None, message: str) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    sources = corpus.get("sources", []) if corpus else []
    graph = {
        "schema_version": SCHEMA_VERSION, "case_id": case_identifier(case),
        "status": "unable_to_judge", "run_status": "in_progress", "nodes": [], "edges": [], "sources": sources,
        "alignment_decisions": [], "alignment_candidates": [], "uncertainties": [], "conflicts": [], "changes": [],
        "id_redirects": {},
    }
    result = {
        "case_id": graph["case_id"], "status": "unable_to_judge", "run_status": "in_progress",
        "summary": message, "graph": graph, "nodes": [], "entities": [], "edges": [], "relations": [],
        "queries": [], "claims": [], "evidence_index": [], "sources": sources,
        "uncertainties": [{"kind": "in_progress", "statement": message, "manual_handoff": "complete extraction then rerun build"}],
        "alignment_decisions": [], "alignments": [], "alignment_candidates": [],
        "conflicts": [], "changes": [], "coverage": {"status": "in_progress", "sources": sources},
        "case_identifiers": corpus.get("case_identifiers", {}) if corpus else {},
        "artifacts": {}, "validation": {"status": "in_progress", "errors": [], "warnings": corpus.get("warnings", []) if corpus else []},
    }
    for field in contract_fields(case):
        if not present(nested_get(result, field)):
            nested_set(result, field, skeleton_for_field(field, case))
    if not present(nested_get(result, "case_id")):
        result["case_id"] = graph["case_id"]
    write_json(output / "result.json", result)
    write_json(output / "graph.json", graph)
    write_json(output / "query-results.json", {"case_id": graph["case_id"], "queries": []})
    write_json(output / "validation-report.json", {
        "status": "in_progress", "run_status": "in_progress", "errors": [],
        "warnings": corpus.get("warnings", []) if corpus else [], "progress": message,
    })
    return result


def evidence_lookup(corpus: dict):
    sources = {str(item["source_id"]): item for item in corpus.get("sources", [])}
    paragraphs = {(str(item["source_id"]), str(item["paragraph_id"])): item for item in corpus.get("paragraphs", [])}
    return sources, paragraphs


def validate_evidence(raw_evidence, sources, paragraphs, owner_id: str, warnings):
    problems = []
    valid = []
    if not isinstance(raw_evidence, list) or not raw_evidence:
        return [], [issue("missing_evidence", "At least one evidence entry is required", owner_id)]
    for position, raw in enumerate(raw_evidence):
        evidence_id = f"{owner_id}:evidence[{position}]"
        if not isinstance(raw, dict):
            problems.append(issue("invalid_evidence", "Evidence must be an object", evidence_id))
            continue
        source_id = str(raw.get("source_id") or "")
        paragraph_id = str(raw.get("paragraph_id") or "")
        quote = raw.get("quote")
        if source_id not in sources:
            problems.append(issue("unknown_source", "source_id is not in the indexed corpus", evidence_id))
            continue
        paragraph = paragraphs.get((source_id, paragraph_id))
        if paragraph is None:
            problems.append(issue("unknown_paragraph", "paragraph_id is not present under this source_id", evidence_id))
            continue
        if not isinstance(quote, str) or not norm(quote):
            problems.append(issue("empty_quote", "Evidence quote is empty", evidence_id))
            continue
        quote_norm = folded(quote)
        paragraph_norm = folded(paragraph.get("text", ""))
        start = paragraph_norm.find(quote_norm)
        if start < 0:
            problems.append(issue("quote_mismatch", "Quote is not a whitespace/format-normalised substring of the cited paragraph", evidence_id))
            continue
        if len(quote_norm) > 500:
            warnings.append(issue("long_quote", "Preferred evidence is a short quote; this quote exceeds 500 characters", evidence_id, "warning"))
        checked = dict(raw)
        checked.update({
            "source_id": source_id,
            "paragraph_id": paragraph_id,
            "quote": quote,
            "quote_verified": True,
            "match_type": "exact" if quote in paragraph.get("text", "") else "normalized",
            "locator_type": "source_native_paragraph_id",
            "locator": str(raw.get("locator") or f"JATS/provider paragraph {paragraph_id}"),
            "section": paragraph.get("section") or "",
            "quote_start": start,
            "quote_end": start + len(quote_norm),
        })
        valid.append(checked)
    if not valid and not problems:
        problems.append(issue("no_valid_evidence", "No valid evidence entry remains", owner_id))
    return valid, problems


def numeric_values(value, path=""):
    values = []
    if isinstance(value, dict):
        for key, item in value.items():
            values.extend(numeric_values(item, f"{path}.{key}" if path else key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            values.extend(numeric_values(item, f"{path}[{index}]" if path else f"[{index}]"))
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        values.append((path, str(value)))
    elif isinstance(value, str):
        for match in re.findall(r"(?<![A-Za-z])\d+(?:[.,]\d+)?", value):
            values.append((path, match))
    return values


def number_forms(value: str):
    plain = value.replace(",", "")
    forms = {plain, value}
    if plain.endswith(".0"):
        forms.add(plain[:-2])
    return {item.casefold() for item in forms}


def numeric_near_quote(edge_id, qualifiers, evidence, paragraphs, warnings):
    if not isinstance(qualifiers, dict):
        return
    for path, number in numeric_values(qualifiers):
        forms = number_forms(number)
        found = False
        for entry in evidence:
            paragraph = paragraphs.get((entry["source_id"], entry["paragraph_id"]))
            if not paragraph:
                continue
            text = folded(paragraph.get("text", ""))
            start = max(0, int(entry.get("quote_start", 0)) - 160)
            end = min(len(text), int(entry.get("quote_end", 0)) + 160)
            local = text[start:end]
            if any(form in local.casefold() for form in forms):
                found = True
                break
        if not found:
            warnings.append(issue(
                "numeric_qualifier_not_near_quote",
                f"Numeric qualifier {path}={number} was not found near any evidence quote; verify ownership and condition.",
                edge_id,
                "warning",
            ))


def node_quote_support(node, evidence, warnings):
    forms = [node.get("name", "")] + list(node.get("aliases") or [])
    keys = [lookup_key(item) for item in forms if lookup_key(item)]
    quote_keys = [lookup_key(entry.get("quote", "")) for entry in evidence]
    if keys and not any(key in quote_key or quote_key in key for key in keys for quote_key in quote_keys):
        tokens = {token.casefold() for item in forms for token in re.findall(r"[A-Za-z0-9\u3400-\u9fff]{3,}", str(item))}
        if not any(token in quote.casefold() for token in tokens for quote in [entry.get("quote", "") for entry in evidence]):
            warnings.append(issue(
                "entity_not_literal_in_quote",
                "The node name/alias does not occur literally in its quote; check that this is not a model-added concept.",
                node.get("node_id", ""),
                "warning",
            ))


def candidate_alignments(nodes):
    groups = defaultdict(list)
    for node in nodes:
        forms = {lookup_key(node.get("name", ""))}
        forms.update(lookup_key(alias) for alias in node.get("aliases", []))
        for form in forms:
            if form and len(form) >= 3:
                groups[form].append(node["node_id"])
    candidates = {}
    node_by_id = {node["node_id"]: node for node in nodes}
    for form, node_ids in groups.items():
        for index, left in enumerate(sorted(set(node_ids))):
            for right in sorted(set(node_ids))[index + 1:]:
                left_sources = {entry["source_id"] for entry in node_by_id[left].get("evidence", [])}
                right_sources = {entry["source_id"] for entry in node_by_id[right].get("evidence", [])}
                if not left_sources or not right_sources or left_sources & right_sources:
                    continue
                pair = tuple(sorted((left, right)))
                item = candidates.setdefault(pair, {
                    "candidate_id": f"AC{len(candidates) + 1:03d}",
                    "left_node_id": pair[0], "right_node_id": pair[1],
                    "shared_normalized_forms": [], "entity_types": sorted({node_by_id[left].get("entity_type"), node_by_id[right].get("entity_type")}),
                    "source_ids": sorted(left_sources | right_sources), "decision": "needs_review",
                })
                item["shared_normalized_forms"].append(form)
    for item in candidates.values():
        item["shared_normalized_forms"] = sorted(set(item["shared_normalized_forms"]))
    return list(candidates.values())


def validate_alignments(raw_alignments, raw_nodes, sources, paragraphs, warnings):
    node_by_id = {node["node_id"]: node for node in raw_nodes}
    valid = []
    errors = []
    blocked_pairs = set()
    merge_pairs = []
    for position, raw in enumerate(raw_alignments or []):
        alignment_id = str(raw.get("alignment_id") or f"AL{position + 1:03d}") if isinstance(raw, dict) else f"AL{position + 1:03d}"
        if not isinstance(raw, dict):
            errors.append(issue("invalid_alignment", "Alignment must be an object", alignment_id))
            continue
        left = str(raw.get("left_node_id") or raw.get("left") or "")
        right = str(raw.get("right_node_id") or raw.get("right") or "")
        decision = str(raw.get("decision") or "").casefold()
        if decision == "keep_separate":
            decision = "distinct"
        rationale = norm(raw.get("rationale") or raw.get("basis") or "")
        if left not in node_by_id or right not in node_by_id or left == right:
            errors.append(issue("invalid_alignment_endpoint", "Both endpoints must be distinct existing nodes", alignment_id))
            continue
        if decision not in {"merge", "distinct", "uncertain"}:
            errors.append(issue("invalid_alignment_decision", "Decision must be merge, distinct, or uncertain", alignment_id))
            continue
        if not rationale:
            errors.append(issue("missing_alignment_rationale", "Alignment rationale is required", alignment_id))
            continue
        evidence, problems = validate_evidence(raw.get("evidence"), sources, paragraphs, alignment_id, warnings)
        errors.extend(problems)
        if not evidence:
            continue
        cited_sources = {entry["source_id"] for entry in evidence}
        left_sources = {entry["source_id"] for entry in node_by_id[left].get("evidence", [])}
        right_sources = {entry["source_id"] for entry in node_by_id[right].get("evidence", [])}
        if not (left_sources & cited_sources) or not (right_sources & cited_sources):
            errors.append(issue("alignment_evidence_incomplete", "Alignment evidence must cover both compared sources", alignment_id))
            continue
        left_node, right_node = node_by_id[left], node_by_id[right]
        if left_node.get("entity_type") != right_node.get("entity_type"):
            if decision == "merge":
                errors.append(issue("unsafe_type_merge", "Cannot merge different entity types", alignment_id))
                continue
        if decision == "merge" and not (
            left_node.get("scope") == right_node.get("scope") == "generic_concept"
        ):
            errors.append(issue("unsafe_instance_merge", "Only same-type generic concepts can be merged", alignment_id))
            continue
        record = dict(raw)
        record.update({
            "alignment_id": alignment_id, "left_node_id": left, "right_node_id": right,
            "decision": decision, "rationale": rationale, "evidence": evidence,
            "applied": False, "canonical_node_id": raw.get("canonical_node_id") or left,
        })
        valid.append(record)
        pair = tuple(sorted((left, right)))
        if decision == "merge":
            merge_pairs.append((left, right, alignment_id))
        else:
            blocked_pairs.add(pair)
            if decision == "distinct" and pair in blocked_pairs:
                pass
    # DSU applies only explicit safe merges. A non-merge decision blocks that exact pair.
    parent = {node_id: node_id for node_id in node_by_id}

    def find(item):
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    def union(left, right):
        left_root, right_root = find(left), find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    applied_pairs = set()
    for left, right, alignment_id in merge_pairs:
        if tuple(sorted((left, right))) in blocked_pairs:
            for record in valid:
                if record["alignment_id"] == alignment_id:
                    record["rejection_reason"] = "conflicting_nonmerge_decision"
            warnings.append(issue("merge_blocked_by_nonmerge", "Explicit merge conflicts with a non-merge decision", alignment_id, "warning"))
            continue
        union(left, right)
        applied_pairs.add(tuple(sorted((left, right))))
    components = defaultdict(list)
    for node_id in node_by_id:
        components[find(node_id)].append(node_id)
    member_to_canonical = {}
    canonical_for_component = {}
    for root, members in components.items():
        canonical = sorted(members)[0]
        canonical_for_component[root] = canonical
        for member in members:
            member_to_canonical[member] = canonical
    merged_nodes = []
    for root, members in sorted(components.items(), key=lambda item: canonical_for_component[item[0]]):
        canonical = canonical_for_component[root]
        nodes = [node_by_id[member] for member in sorted(members)]
        merged = dict(nodes[0])
        aliases = set(nodes[0].get("aliases", []))
        evidence_by_key = {}
        for node in nodes:
            aliases.add(node.get("name", ""))
            aliases.update(node.get("aliases", []))
            for evidence in node.get("evidence", []):
                evidence_by_key[(evidence["source_id"], evidence["paragraph_id"], evidence["quote"])] = evidence
        merged.update({
            "node_id": canonical,
            "aliases": sorted(alias for alias in aliases if alias != merged.get("name")),
            "member_node_ids": sorted(members),
            "source_ids": sorted({entry["source_id"] for entry in evidence_by_key.values()}),
            "evidence": list(evidence_by_key.values()),
        })
        merged_nodes.append(merged)
    for record in valid:
        canonical_left = member_to_canonical[record["left_node_id"]]
        canonical_right = member_to_canonical[record["right_node_id"]]
        record["canonical_node_id"] = canonical_left
        if record["decision"] == "merge":
            record["applied"] = canonical_left == canonical_right
        if record["decision"] in {"distinct", "uncertain"} and canonical_left == canonical_right:
            warnings.append(issue("nonmerge_collapsed_by_transitive_merge", "A non-merge pair collapsed through another merge; review component-level identity", record["alignment_id"], "warning"))
    errors.extend([item for item in warnings if item.get("code") == "unsafe_instance_merge"])
    return merged_nodes, valid, member_to_canonical, errors


def remap_edges(edges, member_to_canonical, warnings):
    remapped = []
    for edge in edges:
        item = dict(edge)
        item["subject_id"] = member_to_canonical.get(item["subject_id"], item["subject_id"])
        item["object_id"] = member_to_canonical.get(item["object_id"], item["object_id"])
        if item["subject_id"] == item["object_id"]:
            warnings.append(issue("self_edge_after_merge", "Edge endpoints became the same canonical node and the edge was dropped", item.get("edge_id", ""), "warning"))
            continue
        remapped.append(item)
    return remapped


def dedup_evidence(items):
    result = {}
    for item in items:
        result[(item.get("source_id"), item.get("paragraph_id"), item.get("quote"))] = item
    return list(result.values())


def build_nodes(raw_nodes, sources, paragraphs, warnings):
    nodes = []
    errors = []
    ids = set()
    for raw in raw_nodes or []:
        if not isinstance(raw, dict):
            errors.append(issue("invalid_node", "Node must be an object"))
            continue
        node_id = str(raw.get("node_id") or raw.get("id") or "")
        if not re.fullmatch(r"[A-Za-z0-9_.:-]+", node_id) or node_id in ids:
            errors.append(issue("duplicate_or_invalid_node_id", "Node ID must be unique and use letters, digits, _, ., :, or -", node_id))
            continue
        name = norm(raw.get("name"))
        entity_type = str(raw.get("entity_type") or raw.get("type") or "").casefold()
        scope = str(raw.get("scope") or "").casefold()
        if not name or entity_type not in ENTITY_TYPES or scope not in SCOPES:
            errors.append(issue("invalid_node_identity", "Node requires name, a supported entity_type, and scope", node_id))
            continue
        evidence, problems = validate_evidence(raw.get("evidence"), sources, paragraphs, node_id, warnings)
        errors.extend(problems)
        if not evidence:
            continue
        evidence = dedup_evidence(evidence)
        node = dict(raw)
        node.update({
            "node_id": node_id, "name": name, "entity_type": entity_type, "scope": scope,
            "aliases": sorted({norm(alias) for alias in raw.get("aliases", []) if norm(alias)}),
            "evidence": evidence,
            "member_node_ids": [node_id],
            "source_ids": sorted({entry["source_id"] for entry in evidence}),
        })
        node_quote_support(node, evidence, warnings)
        nodes.append(node)
        ids.add(node_id)
    return nodes, errors


def build_edges(raw_edges, node_ids, sources, paragraphs, warnings):
    edges = []
    errors = []
    ids = set()
    for raw in raw_edges or []:
        if not isinstance(raw, dict):
            errors.append(issue("invalid_edge", "Edge must be an object"))
            continue
        edge_id = str(raw.get("edge_id") or raw.get("id") or "")
        if not edge_id or edge_id in ids:
            errors.append(issue("duplicate_or_empty_edge_id", "Edge ID must be non-empty and unique", edge_id))
            continue
        subject = str(raw.get("subject_id") or raw.get("source") or "")
        obj = str(raw.get("object_id") or raw.get("target") or "")
        if subject not in node_ids or obj not in node_ids or subject == obj:
            errors.append(issue("invalid_endpoint", "Both endpoints must be distinct evidence-valid nodes", edge_id))
            continue
        predicate = re.sub(r"[^a-z0-9]+", "_", str(raw.get("predicate") or raw.get("relation") or "").casefold()).strip("_")
        if not predicate:
            errors.append(issue("missing_predicate", "Predicate is required", edge_id))
            continue
        if predicate not in PREDICATES:
            warnings.append(issue("extended_predicate", "Custom predicate used; verify direction and wording in the source", edge_id, "warning"))
        polarity = str(raw.get("polarity") or "positive").casefold()
        claim_status = str(raw.get("claim_status") or "hypothesis").casefold()
        strength = str(raw.get("evidence_strength") or "indirect").casefold()
        if polarity not in POLARITIES or claim_status not in CLAIM_STATUSES or strength not in STRENGTHS:
            errors.append(issue("invalid_edge_semantics", "Polarity, claim status, and evidence strength must use supported values", edge_id))
            continue
        if not raw.get("polarity"):
            warnings.append(issue("defaulted_polarity", "Polarity was omitted and defaulted to positive", edge_id, "warning"))
        if not raw.get("claim_status"):
            warnings.append(issue("defaulted_claim_status", "Claim status was omitted and conservatively defaulted to hypothesis", edge_id, "warning"))
        if not raw.get("evidence_strength"):
            warnings.append(issue("defaulted_evidence_strength", "Evidence strength was omitted and conservatively defaulted to indirect", edge_id, "warning"))
        qualifiers = raw.get("qualifiers") if isinstance(raw.get("qualifiers"), dict) else {}
        for key in ("sample", "dataset", "condition", "value", "unit", "temperature", "pressure", "illumination"):
            if raw.get(key) is not None and key not in qualifiers:
                qualifiers[key] = raw[key]
        if raw.get("conditions") is not None and "conditions" not in qualifiers:
            qualifiers["conditions"] = raw["conditions"]
        evidence, problems = validate_evidence(raw.get("evidence"), sources, paragraphs, edge_id, warnings)
        errors.extend(problems)
        if not evidence:
            continue
        evidence = dedup_evidence(evidence)
        numeric_near_quote(edge_id, qualifiers, evidence, paragraphs, warnings)
        for entry in evidence:
            paragraph = paragraphs[(entry["source_id"], entry["paragraph_id"])]
            local = folded(paragraph.get("text", ""))[max(0, entry["quote_start"] - 90):entry["quote_end"] + 90]
            if polarity == "positive" and predicate in {"outperforms", "supports", "contradicts", "improves", "reduces", "suppresses"} and NEGATION_RE.search(local):
                warnings.append(issue(
                    "possible_negation_mismatch",
                    "A negation occurs near a positive relation. Reread the complete sentence and confirm polarity.",
                    edge_id,
                    "warning",
                ))
        edge = dict(raw)
        edge.update({
            "edge_id": edge_id, "subject_id": subject, "predicate": predicate, "object_id": obj,
            "direction": raw.get("direction") or f"{subject} -> {obj}",
            "polarity": polarity, "claim_status": claim_status, "evidence_strength": strength,
            "qualifiers": qualifiers, "evidence": evidence,
        })
        edges.append(edge)
        ids.add(edge_id)
    return edges, errors


def validate_auxiliary(raw_extraction, sources, paragraphs, edge_ids, warnings):
    errors = []
    uncertainties = []
    conflicts = []
    for position, raw in enumerate(raw_extraction.get("uncertainties", []) or []):
        uncertainty_id = str(raw.get("uncertainty_id") or f"U{position + 1:03d}") if isinstance(raw, dict) else f"U{position + 1:03d}"
        if not isinstance(raw, dict):
            errors.append(issue("invalid_uncertainty", "Uncertainty must be an object", uncertainty_id))
            continue
        record = dict(raw)
        evidence = []
        if record.get("evidence"):
            evidence, problems = validate_evidence(record["evidence"], sources, paragraphs, uncertainty_id, warnings)
            errors.extend(problems)
        record["uncertainty_id"] = uncertainty_id
        record["evidence"] = evidence
        record.setdefault("statement", record.get("detail") or record.get("item") or "Uncertainty requires review")
        record.setdefault("manual_handoff", "Reread the source and keep the item uncertain until evidence resolves it.")
        uncertainties.append(record)
    for position, raw in enumerate(raw_extraction.get("conflicts", []) or []):
        conflict_id = str(raw.get("conflict_id") or f"C{position + 1:03d}") if isinstance(raw, dict) else f"C{position + 1:03d}"
        if not isinstance(raw, dict):
            errors.append(issue("invalid_conflict", "Conflict must be an object", conflict_id))
            continue
        record = dict(raw)
        record["conflict_id"] = conflict_id
        record["edge_ids"] = [str(item) for item in record.get("edge_ids", []) if str(item) in edge_ids]
        evidence, problems = validate_evidence(record.get("evidence"), sources, paragraphs, conflict_id, warnings)
        errors.extend(problems)
        record["evidence"] = evidence
        record.setdefault("statement", "Source conflict requires review")
        conflicts.append(record)
    return uncertainties, conflicts, errors


def query_evidence(nodes, edges):
    bundle = {}
    for node in nodes:
        for entry in node.get("evidence", []):
            key = (entry.get("source_id"), entry.get("paragraph_id"), entry.get("quote"))
            item = bundle.setdefault(key, dict(entry, node_ids=[], edge_ids=[]))
            item["node_ids"].append(node["node_id"])
    for edge in edges:
        for entry in edge.get("evidence", []):
            key = (entry.get("source_id"), entry.get("paragraph_id"), entry.get("quote"))
            item = bundle.setdefault(key, dict(entry, node_ids=[], edge_ids=[]))
            item["edge_ids"].append(edge["edge_id"])
    results = []
    for index, item in enumerate(bundle.values(), 1):
        item["node_ids"] = sorted(set(item["node_ids"]))
        item["edge_ids"] = sorted(set(item["edge_ids"]))
        item["evidence_id"] = f"E{index:04d}"
        results.append(item)
    return results


def validate_query_spec(spec, task_text):
    problems = []
    warnings = []
    if not isinstance(spec, dict):
        return ["Query specification must be an object"], []
    if not norm(spec.get("query_id")):
        problems.append("query_id is required")
    if not norm(spec.get("question")):
        problems.append("question is required")
    if not norm(spec.get("task_requirement")):
        warnings.append("task_requirement is missing")
    query_type = spec.get("type")
    parameters = spec.get("parameters")
    if query_type not in {"neighbors", "relation", "path", "search"}:
        problems.append("query type must be neighbors, relation, path, or search")
    if not isinstance(parameters, dict):
        problems.append("parameters must be an object")
        return problems, warnings
    text = json.dumps(spec, ensure_ascii=False)
    if re.search(r"REPLACE_|TODO|PENDING", text, re.I):
        problems.append("placeholder values are not executable")
    if query_type == "neighbors" and not parameters.get("node_id"):
        problems.append("neighbors requires node_id")
    if query_type == "relation" and not any(parameters.get(key) for key in ("subject_id", "object_id", "predicate")):
        problems.append("relation requires a subject, object, or predicate filter")
    if query_type == "path":
        if not parameters.get("from_node_id") or not parameters.get("to_node_id"):
            problems.append("path requires from_node_id and to_node_id")
        elif parameters["from_node_id"] == parameters["to_node_id"]:
            problems.append("path endpoints must differ")
    if query_type == "search" and not norm(parameters.get("text")):
        problems.append("search requires non-empty text")
    quote = norm(spec.get("task_quote"))
    if quote and task_text and quote not in folded(task_text):
        warnings.append("task_quote is not a normalised substring of task.md")
    return problems, warnings


def execute_query(graph, spec, task_text):
    nodes = graph.get("nodes", [])
    edges = graph.get("edges", [])
    node_by_id = {node["node_id"]: node for node in nodes}
    member_to_canonical = {member: node["node_id"] for node in nodes for member in node.get("member_node_ids", [node["node_id"]])}
    query_id = str(spec.get("query_id") or "query")
    query_type = spec.get("type")
    parameters = spec.get("parameters") if isinstance(spec.get("parameters"), dict) else {}
    unresolved = [str(item) for item in spec.get("undetermined", []) if str(item).strip()]

    def resolve(node_id):
        return member_to_canonical.get(str(node_id), str(node_id))

    selected_nodes = []
    selected_edges = []
    if query_type == "neighbors":
        center = resolve(parameters.get("node_id"))
        direction = parameters.get("direction", "both")
        predicate = parameters.get("predicate")
        for edge in edges:
            if predicate and edge.get("predicate") != predicate:
                continue
            outgoing = edge.get("subject_id") == center and direction in {"both", "out"}
            incoming = edge.get("object_id") == center and direction in {"both", "in"}
            if outgoing or incoming:
                selected_edges.append(edge)
        selected_ids = set()
        if selected_edges:
            selected_ids.add(center)
            for edge in selected_edges:
                selected_ids.update((edge["subject_id"], edge["object_id"]))
        elif center in node_by_id:
            unresolved.append("The center node exists, but no neighbouring edge matches the requested direction/predicate.")
        if center not in node_by_id:
            unresolved.append(f"Node {center!r} is not present under that canonical or member ID.")
        selected_nodes = [node_by_id[node_id] for node_id in sorted(selected_ids) if node_id in node_by_id]
    elif query_type == "relation":
        subject = resolve(parameters.get("subject_id")) if parameters.get("subject_id") else None
        obj = resolve(parameters.get("object_id")) if parameters.get("object_id") else None
        predicate = parameters.get("predicate")
        for edge in edges:
            if subject and edge.get("subject_id") != subject:
                continue
            if obj and edge.get("object_id") != obj:
                continue
            if predicate and edge.get("predicate") != predicate:
                continue
            selected_edges.append(edge)
        selected_ids = {node_id for edge in selected_edges for node_id in (edge["subject_id"], edge["object_id"])}
        selected_nodes = [node_by_id[node_id] for node_id in sorted(selected_ids) if node_id in node_by_id]
        polarities = {edge.get("polarity") for edge in selected_edges}
        if {"positive", "negative"} <= polarities:
            unresolved.append("Positive and negative assertions coexist; compare conditions instead of forming a universal answer.")
        if selected_edges and all(edge.get("claim_status") != "own_result" or edge.get("evidence_strength") != "direct" for edge in selected_edges):
            unresolved.append("No direct own-result edge supports this relation.")
    elif query_type == "path":
        start = resolve(parameters.get("from_node_id"))
        target = resolve(parameters.get("to_node_id"))
        try:
            max_depth = max(1, min(8, int(parameters.get("max_depth", 3))))
        except (TypeError, ValueError):
            max_depth = 3
        adjacency = defaultdict(list)
        for edge in edges:
            adjacency[edge["subject_id"]].append((edge["object_id"], edge))
        distances = {start: 0} if start in node_by_id else {}
        queue = deque([start]) if start in distances else deque()
        while queue:
            current = queue.popleft()
            if distances[current] >= max_depth:
                continue
            for neighbor, _ in sorted(adjacency.get(current, []), key=lambda item: (item[0], item[1]["edge_id"])):
                if neighbor not in distances:
                    distances[neighbor] = distances[current] + 1
                    queue.append(neighbor)
        shortest = distances.get(target)
        paths = []
        if shortest is not None and shortest > 0:
            def visit(current, path_nodes, path_edges):
                if len(paths) >= 20 or current == target:
                    if current == target:
                        paths.append((path_nodes[:], path_edges[:]))
                    return
                for neighbor, edge in sorted(adjacency.get(current, []), key=lambda item: (item[0], item[1]["edge_id"])):
                    if distances.get(neighbor) == distances[current] + 1 and distances[neighbor] <= shortest:
                        visit(neighbor, path_nodes + [neighbor], path_edges + [edge])
            visit(start, [start], [])
        if paths:
            selected_ids = {node_id for path_nodes, _ in paths for node_id in path_nodes}
            selected_nodes = [node_by_id[node_id] for node_id in sorted(selected_ids)]
            edge_by_id = {edge["edge_id"]: edge for edge in edges}
            selected_edges = [edge_by_id[edge_id] for edge_id in sorted({edge["edge_id"] for _, path_edges in paths for edge in path_edges})]
        else:
            unresolved.append("No directed path was found within max_depth; reverse or undirected paths were not silently inferred.")
    elif query_type == "search":
        needle = norm(parameters.get("text")).casefold()
        entity_type = parameters.get("entity_type")
        for node in nodes:
            haystack = [node.get("name", "")] + node.get("aliases", [])
            haystack.extend(entry.get("quote", "") for entry in node.get("evidence", []))
            if needle and needle in folded("\n".join(haystack)).casefold() and (not entity_type or node.get("entity_type") == entity_type):
                selected_nodes.append(node)
        selected_edges = [edge for edge in edges if any(edge["subject_id"] == node["node_id"] or edge["object_id"] == node["node_id"] for node in selected_nodes)]
    status = "answered" if (selected_nodes or selected_edges) and not unresolved else ("unresolved" if selected_nodes or selected_edges else "no_result")
    if status == "no_result":
        unresolved.append("No graph match was found. This is not evidence that the papers negate the requested proposition.")
    evidence = query_evidence(selected_nodes, selected_edges)
    return {
        "query_id": query_id, "question": spec.get("question", ""),
        "task_requirement": spec.get("task_requirement", ""), "task_quote": spec.get("task_quote", ""),
        "type": query_type, "parameters": parameters, "executed": True, "status": status,
        "subgraph": {"nodes": selected_nodes, "edges": selected_edges}, "evidence": evidence,
        "undetermined": unresolved, "counts": {"nodes": len(selected_nodes), "edges": len(selected_edges)},
    }


def fallback_queries(graph, task_text):
    nodes = graph.get("nodes", [])
    edges = graph.get("edges", [])
    queries = []
    if edges:
        edge = edges[0]
        queries.append({
            "query_id": "QA1", "question": f"What evidence supports {edge['subject_id']} {edge['predicate']} {edge['object_id']}?",
            "task_requirement": "return an evidence-bearing relation from the graph",
            "task_quote": "", "type": "relation",
            "parameters": {"subject_id": edge["subject_id"], "object_id": edge["object_id"], "predicate": edge["predicate"]},
            "undetermined": [],
        })
    if len(nodes) > 1:
        node = nodes[-1]
        queries.append({
            "query_id": "QA2", "question": f"Which relations involve {node.get('name', node['node_id'])}?",
            "task_requirement": "inspect graph neighbourhood with provenance",
            "task_quote": "", "type": "neighbors", "parameters": {"node_id": node["node_id"], "direction": "both"},
            "undetermined": [],
        })
    if nodes:
        node = nodes[0]
        queries.append({
            "query_id": "QA3", "question": f"Where does {node.get('name', node['node_id'])} appear?",
            "task_requirement": "search actual graph entities and evidence",
            "task_quote": "", "type": "search", "parameters": {"text": node.get("name") or node["node_id"]},
            "undetermined": [],
        })
    return queries


def execute_queries(graph, query_doc, task_text, warnings):
    specs = query_doc.get("queries", []) if isinstance(query_doc, dict) else query_doc if isinstance(query_doc, list) else []
    results = []
    errors = []
    seen_ids = set()
    for position, spec in enumerate(specs):
        problems, query_warnings = validate_query_spec(spec, task_text)
        query_id = str(spec.get("query_id") or f"Q{position + 1}") if isinstance(spec, dict) else f"Q{position + 1}"
        if query_id in seen_ids:
            problems.append("query_id must be unique")
        seen_ids.add(query_id)
        for message in query_warnings:
            warnings.append(issue("query_task_mapping_warning", message, query_id, "warning"))
        if problems:
            errors.append(issue("invalid_query", "; ".join(problems), query_id))
            continue
        results.append(execute_query(graph, spec, task_text))
    if len(results) < 3:
        generated = fallback_queries(graph, task_text)
        needed = 3 - len(results)
        for spec in generated[:needed]:
            results.append(execute_query(graph, spec, task_text))
        if needed:
            warnings.append(issue("fallback_queries_used", "Fewer than three valid authored queries were available; deterministic graph queries were added.", "queries", "warning"))
    for result in results:
        result["undetermined"] = list(dict.fromkeys(result.get("undetermined", [])))
    return results, errors


def combine_previous(raw_extraction, previous):
    if not isinstance(previous, dict):
        return raw_extraction
    combined = dict(raw_extraction)
    existing_nodes = {str(node.get("node_id")) for node in combined.get("nodes", [])}
    existing_edges = {str(edge.get("edge_id")) for edge in combined.get("edges", [])}
    combined["nodes"] = list(combined.get("nodes", [])) + [
        node for node in previous.get("nodes", []) if node.get("node_id") not in existing_nodes
    ]
    combined["edges"] = list(combined.get("edges", [])) + [
        edge for edge in previous.get("edges", []) if edge.get("edge_id") not in existing_edges
    ]
    previous_alignments = previous.get("alignment_decisions", [])
    current_alignment_ids = {str(item.get("alignment_id")) for item in combined.get("alignments", [])}
    combined["alignments"] = list(combined.get("alignments", [])) + [
        item for item in previous_alignments if item.get("alignment_id") not in current_alignment_ids
    ]
    return combined


def make_changes(previous, nodes, edges, alignments, conflicts, id_redirects):
    changes = []
    previous_nodes = {node["node_id"]: node for node in (previous or {}).get("nodes", [])}
    previous_edges = {edge["edge_id"]: edge for edge in (previous or {}).get("edges", [])}
    for node in nodes:
        action = "unchanged" if node["node_id"] in previous_nodes and previous_nodes[node["node_id"]].get("name") == node.get("name") else ("merged" if len(node.get("member_node_ids", [])) > 1 else "added")
        changes.append({"change_id": f"CH-N-{len(changes)+1:04d}", "entity_kind": "node", "entity_id": node["node_id"], "action": action, "source_ids": node.get("source_ids", [])})
    for edge in edges:
        action = "unchanged" if edge["edge_id"] in previous_edges else "added"
        changes.append({"change_id": f"CH-E-{len(changes)+1:04d}", "entity_kind": "edge", "entity_id": edge["edge_id"], "action": action, "source_ids": sorted({item["source_id"] for item in edge.get("evidence", [])})})
    for alignment in alignments:
        if alignment.get("decision") == "merge":
            changes.append({"change_id": f"CH-A-{len(changes)+1:04d}", "entity_kind": "alignment", "entity_id": alignment["alignment_id"], "action": "merged", "canonical_node_id": alignment.get("canonical_node_id")})
    for conflict in conflicts:
        changes.append({"change_id": f"CH-C-{len(changes)+1:04d}", "entity_kind": "conflict", "entity_id": conflict["conflict_id"], "action": "conflict_retained", "edge_ids": conflict.get("edge_ids", [])})
    for old_id, new_id in sorted(id_redirects.items()):
        changes.append({"change_id": f"CH-R-{len(changes)+1:04d}", "entity_kind": "node_id", "entity_id": old_id, "action": "redirected", "new_id": new_id})
    return changes


def public_node(node):
    item = dict(node)
    item.setdefault("type", item.get("entity_type"))
    if item.get("evidence"):
        first = item["evidence"][0]
        item.setdefault("source_id", first["source_id"])
        item.setdefault("paragraph_id", first["paragraph_id"])
        item.setdefault("quote", first["quote"])
        item.setdefault("location", first["paragraph_id"])
    return item


def public_edge(edge):
    item = dict(edge)
    item.setdefault("type", edge.get("predicate"))
    item.setdefault("source", edge["subject_id"])
    item.setdefault("target", edge["object_id"])
    item.setdefault("relation", edge["predicate"])
    item.setdefault("conditions", edge.get("qualifiers", {}).get("conditions", ""))
    if item.get("evidence"):
        first = item["evidence"][0]
        item.setdefault("source_id", first["source_id"])
        item.setdefault("paragraph_id", first["paragraph_id"])
        item.setdefault("quote", first["quote"])
        item.setdefault("location", first["paragraph_id"])
    return item


def contract_summary(graph, queries, sources):
    return (
        f"Built an evidence-bound graph from {len(sources)} papers with "
        f"{len(graph.get('nodes', []))} nodes, {len(graph.get('edges', []))} directed edges, "
        f"{len(graph.get('alignment_decisions', []))} cross-paper alignment decisions, and "
        f"{len(queries)} executed queries. Sources use provider/JATS paragraph IDs; no PDF page numbers were invented."
    )


def coverage_record(corpus, nodes, edges):
    cited = {(entry["source_id"], entry["paragraph_id"]) for item in nodes + edges for entry in item.get("evidence", [])}
    sources = []
    for source in corpus.get("sources", []):
        source_id = source["source_id"]
        rows = [row for row in corpus.get("paragraphs", []) if row["source_id"] == source_id]
        sources.append({
            "source_id": source_id,
            "doi": source.get("doi"),
            "title": source.get("title"),
            "paragraphs_supplied": len(rows),
            "paragraphs_cited_as_evidence": len({paragraph_id for cited_source, paragraph_id in cited if cited_source == source_id}),
            "skipped_paragraphs": source.get("skipped_paragraph_count", 0),
            "read_scope": "all supplied paragraphs were available to the executing Agent; evidence counts show cited paragraphs only",
        })
    return {
        "status": "supplied_text_covered",
        "sources": sources,
        "total_paragraphs_supplied": len(corpus.get("paragraphs", [])),
        "total_paragraph_evidence_citations": len(cited),
        "skipped_paragraphs": corpus.get("skipped_paragraphs", []),
        "note": "Coverage records supplied availability and evidence citations; it does not claim that every paragraph produced a graph node.",
    }


def fill_contract(result, contract, graph, queries, sources, nodes, entities, edges, relations, evidence_index, alignments, uncertainties, conflicts, changes, coverage):
    mapping = {
        "entities": entities, "nodes": nodes, "relations": relations, "edges": edges,
        "aliases": alignments, "alias_decisions": alignments, "merge_log": alignments,
        "alignment_decisions": alignments, "queries": queries, "query_results": queries,
        "claims": result.get("claims", []), "evidence": evidence_index, "evidence_index": evidence_index,
        "coverage": coverage, "status": result.get("status", "partial"),
        "uncertainties": uncertainties, "uncertainty": uncertainties,
        "conflicts": conflicts, "conflict_log": conflicts, "changes": changes,
        "sources": sources, "graph": graph, "summary": result.get("summary", ""),
        "validation": result.get("validation", {}), "case_id": result.get("case_id", ""),
        "case_identifiers": result.get("case_identifiers", {}),
    }
    for field, description in contract.items():
        if nested_get(result, field) is not None:
            continue
        key = str(field).split(".")[-1].casefold()
        if key in mapping:
            nested_set(result, field, mapping[key])
            continue
        text = json.dumps(description, ensure_ascii=False).casefold() if not isinstance(description, str) else description.casefold()
        target = None
        for keyword, candidate in FALLBACK_KEYWORDS.items():
            if keyword in key or keyword in text:
                target = candidate
                break
        if target and target in mapping:
            nested_set(result, field, mapping[target])
        else:
            nested_set(result, field, {
                "status": "not_mapped",
                "reason": "No deterministic scientific value was assigned to this declared contract field.",
                "contract_description": description,
                "manual_review": True,
            })
    for field in contract:
        if nested_get(result, field) is None or (isinstance(nested_get(result, field), str) and not nested_get(result, field).strip()):
            nested_set(result, field, {"status": "unavailable", "reason": "The contract field could not be mapped to a verified value."})


def export_graphml(path: Path, graph: dict):
    root = ET.Element("graphml", {"xmlns": "http://graphml.graphdrawing.org/xmlns"})
    ET.SubElement(root, "key", {"id": "name", "for": "node", "attr.name": "name", "attr.type": "string"})
    ET.SubElement(root, "key", {"id": "entity_type", "for": "node", "attr.name": "entity_type", "attr.type": "string"})
    ET.SubElement(root, "key", {"id": "predicate", "for": "edge", "attr.name": "predicate", "attr.type": "string"})
    ET.SubElement(root, "key", {"id": "polarity", "for": "edge", "attr.name": "polarity", "attr.type": "string"})
    container = ET.SubElement(root, "graph", {"id": graph.get("case_id", "graph"), "edgedefault": "directed"})
    for node in graph.get("nodes", []):
        element = ET.SubElement(container, "node", {"id": node["node_id"]})
        ET.SubElement(element, "data", {"key": "name"}).text = node.get("name", "")
        ET.SubElement(element, "data", {"key": "entity_type"}).text = node.get("entity_type", "")
    for edge in graph.get("edges", []):
        element = ET.SubElement(container, "edge", {"id": edge["edge_id"], "source": edge["subject_id"], "target": edge["object_id"]})
        ET.SubElement(element, "data", {"key": "predicate"}).text = edge.get("predicate", "")
        ET.SubElement(element, "data", {"key": "polarity"}).text = edge.get("polarity", "")
    tree = ET.ElementTree(root)
    ET.indent(tree, space="  ")
    tree.write(path, encoding="utf-8", xml_declaration=True)


def export_csv(output: Path, graph: dict):
    with (output / "nodes.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["node_id", "name", "entity_type", "scope", "aliases", "source_ids", "evidence_json"])
        writer.writeheader()
        for node in graph.get("nodes", []):
            writer.writerow({
                "node_id": node["node_id"], "name": node.get("name", ""),
                "entity_type": node.get("entity_type", ""), "scope": node.get("scope", ""),
                "aliases": "|".join(node.get("aliases", [])), "source_ids": "|".join(node.get("source_ids", [])),
                "evidence_json": json.dumps(node.get("evidence", []), ensure_ascii=False),
            })
    with (output / "edges.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["edge_id", "subject_id", "predicate", "object_id", "polarity", "claim_status", "evidence_strength", "qualifiers_json", "evidence_json"])
        writer.writeheader()
        for edge in graph.get("edges", []):
            writer.writerow({
                "edge_id": edge["edge_id"], "subject_id": edge["subject_id"], "predicate": edge["predicate"],
                "object_id": edge["object_id"], "polarity": edge.get("polarity", ""),
                "claim_status": edge.get("claim_status", ""), "evidence_strength": edge.get("evidence_strength", ""),
                "qualifiers_json": json.dumps(edge.get("qualifiers", {}), ensure_ascii=False),
                "evidence_json": json.dumps(edge.get("evidence", []), ensure_ascii=False),
            })


def graph_markdown(graph):
    lines = [f"# Evidence graph: {graph.get('case_id', 'unknown')}", "", f"Status: **{graph.get('status', 'partial')}**", "", "## Sources", ""]
    for source in graph.get("sources", []):
        lines.append(f"- `{source.get('source_id')}`: {source.get('title') or 'untitled'} | DOI: {source.get('doi') or 'not supplied'} | paragraphs: {source.get('paragraph_count', 0)}")
    lines += ["", "## Nodes", ""]
    for node in graph.get("nodes", []):
        lines.append(f"### `{node['node_id']}` {node.get('name', '')}")
        lines.append(f"Type: `{node.get('entity_type')}` | scope: `{node.get('scope')}` | members: {', '.join(node.get('member_node_ids', []))}")
        for evidence in node.get("evidence", []):
            lines.append(f"- `{evidence['source_id']}` / `{evidence['paragraph_id']}`: \"{evidence['quote']}\"")
        lines.append("")
    lines += ["## Edges", ""]
    for edge in graph.get("edges", []):
        lines.append(f"### `{edge['edge_id']}` {edge['subject_id']} -[{edge['predicate']} / {edge.get('polarity')}]-> {edge['object_id']}")
        lines.append(f"Attribution: `{edge.get('claim_status')}` | evidence strength: `{edge.get('evidence_strength')}` | qualifiers: `{json.dumps(edge.get('qualifiers', {}), ensure_ascii=False)}`")
        for evidence in edge.get("evidence", []):
            lines.append(f"- `{evidence['source_id']}` / `{evidence['paragraph_id']}`: \"{evidence['quote']}\"")
        lines.append("")
    return "\n".join(lines) + "\n"


def build_graph(case_path: Path, corpus_path: Path, extraction_path: Path, queries_path: Path, work: Path, output: Path, overrides_path: Path | None, previous_path: Path | None):
    started = time.perf_counter()
    case = read_json(case_path)
    contract = contract_raw_fields(case)
    corpus = read_json(corpus_path)
    extraction = read_json(extraction_path)
    query_doc = read_json(queries_path)
    previous = read_json(previous_path) if previous_path and previous_path.is_file() else None
    if previous:
        extraction = combine_previous(extraction, previous)
    sources, paragraphs = evidence_lookup(corpus)
    errors = [item for item in corpus.get("warnings", []) if item.get("severity") == "error"]
    warnings = [item for item in corpus.get("warnings", []) if item.get("severity") != "error"]
    case_id = str(case_identifier(case) if case_identifier(case) != "unknown" else (corpus.get("case_id") or extraction.get("case_id") or "unknown"))
    if str(extraction.get("case_id") or case_id) != case_id and extraction.get("case_id"):
        warnings.append(issue("extraction_case_id_mismatch", "Extraction case_id differs from case.json", "extraction.json", "warning"))
    nodes, node_errors = build_nodes(extraction.get("nodes", []), sources, paragraphs, warnings)
    errors.extend(node_errors)
    edges, edge_errors = build_edges(extraction.get("edges", []), {node["node_id"] for node in nodes}, sources, paragraphs, warnings)
    errors.extend(edge_errors)
    for source_id in sources:
        if source_id not in {entry["source_id"] for node in nodes for entry in node.get("evidence", [])}:
            errors.append(issue("source_missing_node_evidence", "Each paper must contribute at least one evidence-valid node", source_id))
        if source_id not in {entry["source_id"] for edge in edges for entry in edge.get("evidence", [])}:
            errors.append(issue("source_missing_edge_evidence", "Each paper must contribute at least one evidence-valid edge", source_id))
    candidates = candidate_alignments(nodes)
    merged_nodes, alignments, member_to_canonical, alignment_errors = validate_alignments(
        extraction.get("alignments", []), nodes, sources, paragraphs, warnings
    )
    errors.extend(alignment_errors)
    edges = remap_edges(edges, member_to_canonical, warnings)
    candidates = candidate_alignments(merged_nodes)
    candidate_by_pair = {tuple(sorted((item["left_node_id"], item["right_node_id"]))): item for item in candidates}
    for alignment in alignments:
        pair = tuple(sorted((member_to_canonical.get(alignment["left_node_id"], alignment["left_node_id"]), member_to_canonical.get(alignment["right_node_id"], alignment["right_node_id"]))))
        if pair in candidate_by_pair:
            candidate_by_pair[pair]["decision"] = alignment["decision"]
            candidate_by_pair[pair]["alignment_id"] = alignment["alignment_id"]
    alignment_candidates = list(candidate_by_pair.values())
    unresolved_candidates = [item["candidate_id"] for item in alignment_candidates if item.get("decision") == "needs_review"]
    if unresolved_candidates:
        warnings.append(issue("alignment_candidates_need_review", "Shared cross-paper forms remain undecided", ",".join(unresolved_candidates), "warning"))
    uncertainties, conflicts, auxiliary_errors = validate_auxiliary(extraction, sources, paragraphs, {edge["edge_id"] for edge in edges}, warnings)
    errors.extend(auxiliary_errors)
    node_evidence_sources = {entry["source_id"] for node in merged_nodes for entry in node.get("evidence", [])}
    edge_evidence_sources = {entry["source_id"] for edge in edges for entry in edge.get("evidence", [])}
    node_ids = {node["node_id"] for node in merged_nodes}
    bad_endpoints = [edge["edge_id"] for edge in edges if edge["subject_id"] not in node_ids or edge["object_id"] not in node_ids]
    if bad_endpoints:
        errors.append(issue("invalid_endpoint_after_merge", "Some edges point to nodes removed during merge", ",".join(bad_endpoints)))
    nodes = merged_nodes
    source_data = corpus.get("sources", [])
    coverage = coverage_record(corpus, nodes, edges)
    if corpus.get("skipped_paragraph_count", 0):
        uncertainties.append({
            "uncertainty_id": "U-SKIPPED", "kind": "skipped_paragraphs",
            "statement": f"{corpus.get('skipped_paragraph_count')} supplied paragraph(s) had no explicit source-native paragraph ID and were not used as evidence.",
            "manual_handoff": "Use the platform's JATS/PDF tooling to recover the original stable paragraph ID; do not assign an invented ID.",
            "evidence": [],
        })
    uncertainties.append({
        "uncertainty_id": "U-LOCATOR", "kind": "locator_scope",
        "statement": "The supplied package identifies paragraphs by provider/JATS IDs; original PDF page numbers are not available and were not invented.",
        "manual_handoff": "If page numbers are required, cross-check a PDF externally and preserve both locators.",
        "evidence": [],
    })
    for candidate_id in unresolved_candidates:
        uncertainties.append({
            "uncertainty_id": f"U-{candidate_id}", "kind": "alignment_candidate_needs_review",
            "statement": f"Cross-paper alias candidate {candidate_id} has not been decided from the source text.",
            "manual_handoff": "Read both source paragraphs and record merge, distinct, or uncertain with two-sided evidence.",
            "evidence": [],
        })
    if not uncertainties:
        uncertainties = [{"uncertainty_id": "U-NONE", "kind": "none_identified", "statement": "No additional uncertainty was identified after full-text reading.", "manual_handoff": "none", "evidence": []}]
    id_redirects = {member: canonical for member, canonical in member_to_canonical.items() if member != canonical}
    changes = make_changes(previous, nodes, edges, alignments, conflicts, id_redirects)
    graph = {
        "schema_version": SCHEMA_VERSION, "case_id": case_id, "status": "partial", "run_status": "built_pending_quality_gate",
        "generated_at": now_utc(), "nodes": nodes, "edges": edges, "sources": source_data,
        "alignment_decisions": alignments, "alignment_candidates": alignment_candidates,
        "uncertainties": uncertainties, "conflicts": conflicts, "changes": changes, "id_redirects": id_redirects,
        "alignment_status": extraction.get("alignment_status") or ("decisions_recorded" if alignments else ("no_cross_paper_candidates" if not alignment_candidates else "not_assessed")),
        "uncertainty_status": extraction.get("uncertainty_status") or ("items_recorded" if uncertainties else "none_identified"),
        "incremental_update": bool(previous),
    }
    query_results, query_errors = execute_queries(graph, query_doc, (case_path.parent / "task.md").read_text(encoding="utf-8-sig") if (case_path.parent / "task.md").is_file() else "", warnings)
    errors.extend(query_errors)
    valid_query_count = sum(1 for item in query_results if item.get("executed") and item.get("status") in {"answered", "unresolved", "no_result"})
    answered_query_count = sum(1 for item in query_results if item.get("status") in {"answered", "unresolved"})
    if valid_query_count < 3:
        errors.append(issue("fewer_than_three_queries", f"Only {valid_query_count} valid queries were executed"))
    if answered_query_count < 1:
        errors.append(issue("no_evidence_bearing_query", "At least one query must return a subgraph with evidence"))
    evidence_index = query_evidence(nodes, edges)
    entities = [public_node(node) for node in nodes]
    relations = [public_edge(edge) for edge in edges]
    claims = []
    for index, edge in enumerate(edges, 1):
        claims.append({
            "claim_id": f"CL{index:04d}",
            "text": f"{edge['subject_id']} {edge['predicate']} {edge['object_id']}",
            "kind": edge.get("claim_status"), "edge_id": edge["edge_id"],
            "evidence": edge.get("evidence", []),
            "source_id": edge["evidence"][0]["source_id"] if edge.get("evidence") else None,
            "location": edge["evidence"][0]["paragraph_id"] if edge.get("evidence") else None,
            "qualifiers": edge.get("qualifiers", {}),
        })
    result = {
        "case_id": case_id, "status": "partial", "run_status": graph["run_status"],
        "case_identifiers": corpus.get("case_identifiers", {}), "summary": contract_summary(graph, query_results, source_data),
        "graph": graph, "nodes": nodes, "entities": entities, "edges": edges, "relations": relations,
        "claims": claims, "queries": query_results, "evidence_index": evidence_index,
        "sources": source_data, "coverage": coverage,
        "alignment_decisions": alignments, "alignments": alignments, "alignment_candidates": alignment_candidates,
        "conflicts": conflicts, "uncertainties": uncertainties, "changes": changes, "id_redirects": id_redirects,
        "artifacts": {
            "result": "result.json", "graph": "graph.json", "graph_markdown": "graph.md",
            "graphml": "graph.graphml", "nodes_csv": "nodes.csv", "edges_csv": "edges.csv",
            "query_results": "query-results.json", "evidence_index": "evidence-index.json",
            "coverage": "coverage.json", "validation": "validation-report.json",
        },
        "validation": {"status": "pending_quality_gate", "errors": errors, "warnings": warnings, "quality_gate_passed": None},
    }
    if overrides_path and overrides_path.is_file():
        overrides = read_json(overrides_path)
        if not isinstance(overrides, dict):
            errors.append(issue("invalid_overrides", "Result overrides must be an object", "result-overrides.json"))
        else:
            protected = {"case_id", "status", "run_status", "graph", "queries", "sources", "uncertainties", "alignment_decisions", "conflicts", "changes", "validation"}
            for field, value in overrides.items():
                if str(field).split(".")[0] in protected:
                    warnings.append(issue("protected_override", "Core result field cannot be overridden", field, "warning"))
                elif field not in contract and not any(str(field).startswith(name + ".") for name in contract):
                    warnings.append(issue("undeclared_override", "Override ignored because it is not in output_contract", field, "warning"))
                else:
                    nested_set(result, field, value)
    fill_contract(result, contract, graph, query_results, source_data, nodes, entities, edges, relations, evidence_index, alignments, uncertainties, conflicts, changes, coverage)
    if result.get("status") not in {"partial", "unable_to_judge", "unsupported"}:
        result["status"] = "partial"
    graph["status"] = result["status"]
    graph["run"] = {
        "build_runtime_seconds": round(time.perf_counter() - started, 6),
        "python_version": platform.python_version(),
        "script_sha256": sha256_file(Path(__file__).resolve()),
        "corpus_sha256": sha256_file(corpus_path),
        "extraction_sha256": sha256_file(extraction_path),
        "queries_sha256": sha256_file(queries_path),
        "previous_graph_sha256": sha256_file(previous_path) if previous_path and previous_path.is_file() else None,
    }
    result["run"] = graph["run"]
    result["artifacts"] = {key: value for key, value in result["artifacts"].items()}
    result["validation"]["error_count"] = len(errors)
    result["validation"]["warning_count"] = len(warnings)
    result["validation"]["query_count"] = valid_query_count
    result["validation"]["answered_query_count"] = answered_query_count
    result["validation"]["source_coverage"] = {
        "node_evidence_sources": sorted(node_evidence_sources),
        "edge_evidence_sources": sorted(edge_evidence_sources),
    }
    graph["run"] = result["run"]
    write_json(output / "graph.json", graph)
    write_json(output / "evidence-index.json", {"case_id": case_id, "evidence": evidence_index})
    write_json(output / "query-results.json", {"case_id": case_id, "queries": query_results})
    write_json(output / "coverage.json", coverage)
    write_json(output / "validation-report.json", {"status": result["status"], "run_status": graph["run_status"], "errors": errors, "warnings": warnings, "counts": {"sources": len(source_data), "nodes": len(nodes), "edges": len(edges), "queries": valid_query_count}, "quality_gate_passed": None})
    (output / "graph.md").write_text(graph_markdown(graph), encoding="utf-8", newline="\n")
    export_graphml(output / "graph.graphml", graph)
    export_csv(output, graph)
    # Contract fields are refreshed after graph status and run metadata are final.
    fill_contract(result, contract, graph, query_results, source_data, nodes, entities, edges, relations, evidence_index, alignments, uncertainties, conflicts, changes, coverage)
    write_json(output / "result.json", result)
    print(json.dumps({"case_id": case_id, "sources": len(source_data), "nodes": len(nodes), "edges": len(edges), "queries": valid_query_count, "errors": len(errors), "warnings": len(warnings)}, ensure_ascii=False))
    return graph


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    inspect_parser = sub.add_parser("inspect")
    inspect_parser.add_argument("--input", required=True, type=Path)
    inspect_parser.add_argument("--work", required=True, type=Path)
    inspect_parser.add_argument("--output", required=True, type=Path)
    build_parser = sub.add_parser("build")
    build_parser.add_argument("--case", required=True, type=Path)
    build_parser.add_argument("--corpus", required=True, type=Path)
    build_parser.add_argument("--extraction", required=True, type=Path)
    build_parser.add_argument("--queries", required=True, type=Path)
    build_parser.add_argument("--work", required=True, type=Path)
    build_parser.add_argument("--output", required=True, type=Path)
    build_parser.add_argument("--overrides", type=Path)
    build_parser.add_argument("--previous-graph", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "inspect":
            index = inspect_corpus(args.input, args.work, args.output)
            errors = [item for item in index.get("warnings", []) if item.get("severity") == "error"]
            print(json.dumps({"sources": len(index.get("sources", [])), "paragraphs": len(index.get("paragraphs", [])), "skipped": index.get("skipped_paragraph_count", 0), "errors": len(errors), "warnings": len(index.get("warnings", [])) - len(errors)}, ensure_ascii=False))
            if errors:
                raise SystemExit(2)
        else:
            build_graph(args.case, args.corpus, args.extraction, args.queries, args.work, args.output, args.overrides, args.previous_graph)
    except SystemExit:
        raise
    except Exception as exc:
        output = args.output if args.command == "inspect" else args.output
        case = {}
        try:
            case = read_json(args.input / "case.json" if args.command == "inspect" else args.case)
        except Exception:
            pass
        write_skeleton(output, case, None, f"{args.command} runtime failure: {exc}")
        write_json(output / "validation-report.json", {"status": "unable_to_judge", "run_status": "failed", "errors": [issue("runtime_failure", str(exc), args.command)], "warnings": [], "manual_handoff": "Inspect the input and rerun the stage; do not present this as a scientific finding."})
        print(json.dumps({"status": "failed", "error": str(exc), "partial_written": True}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(2)


if __name__ == "__main__":
    main()
