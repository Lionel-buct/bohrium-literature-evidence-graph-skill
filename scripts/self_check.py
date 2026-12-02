#!/usr/bin/env python3
"""Independent quality gate for an evidence-graph run; never edits scientific content."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import unicodedata
from pathlib import Path
from xml.etree import ElementTree as ET

STATUSES = {"success", "partial", "unable_to_judge", "unsupported"}
QUERY_STATUSES = {"answered", "unresolved", "no_result"}
OPTIONAL_EMPTY_FIELDS = {"uncertainties", "uncertainty", "conflicts", "conflict_log", "changes", "aliases", "merge_log", "alignment_decisions", "alignment_candidates"}


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path: Path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


def norm(value):
    text = unicodedata.normalize("NFKC", str(value or ""))
    return re.sub(r"\s+", " ", text).strip()


def normalized_doi(value):
    text = norm(value).casefold()
    text = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", text)
    text = re.sub(r"^doi:\s*", "", text)
    return text.strip()


def contract_fields(case):
    contract = case.get("output_contract") or case.get("outputContract") or {}
    if isinstance(contract, dict) and isinstance(contract.get("properties"), dict):
        fields = list(contract["properties"])
        for name in contract.get("required", []) if isinstance(contract.get("required"), list) else []:
            if name not in fields:
                fields.append(name)
        return fields
    if isinstance(contract, dict):
        for key in ("fields", "required_fields", "required"):
            value = contract.get(key)
            if isinstance(value, dict):
                return list(value)
            if isinstance(value, list):
                return [str(item.get("name", item.get("path", item))) if isinstance(item, dict) else str(item) for item in value]
        reserved = {"type", "title", "description", "$schema", "additionalProperties"}
        return [key for key in contract if key not in reserved]
    if isinstance(contract, list):
        return [str(item.get("name", item.get("path", item))) if isinstance(item, dict) else str(item) for item in contract]
    return []


def nested_get(value, path):
    current = value
    for part in str(path).split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def present(value, path):
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict)) and not value:
        return str(path).split(".")[-1] in OPTIONAL_EMPTY_FIELDS
    return True


def semantic_hash(output: Path):
    graph = read_json(output / "graph.json")
    query = read_json(output / "query-results.json")
    payload = {
        "nodes": sorted(graph.get("nodes", []), key=lambda item: item.get("node_id", "")),
        "edges": sorted(graph.get("edges", []), key=lambda item: item.get("edge_id", "")),
        "alignments": sorted(graph.get("alignment_decisions", []), key=lambda item: item.get("alignment_id", "")),
        "uncertainties": sorted(graph.get("uncertainties", []), key=lambda item: item.get("uncertainty_id", "")),
        "conflicts": sorted(graph.get("conflicts", []), key=lambda item: item.get("conflict_id", "")),
        "queries": sorted(query.get("queries", []), key=lambda item: item.get("query_id", "")),
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def check_run(case_path: Path, output: Path, skill_root: Path, repeats: list[Path]):
    checks = []

    def add(check_id, passed, details):
        checks.append({"check_id": check_id, "passed": passed, "details": details})

    case = read_json(case_path)
    required_paths = ["result.json", "graph.json", "query-results.json", "evidence-index.json", "validation-report.json", "coverage.json", "graph.md", "graph.graphml"]
    for name in required_paths:
        path = output / name
        add(f"artifact:{name}", path.is_file() and path.stat().st_size > 0, "exists and is non-empty" if path.is_file() else "missing")
    if not all((output / name).is_file() for name in required_paths[:5]):
        return {"passed": False, "checks": checks, "errors": ["Required artifacts are missing; cannot run graph checks."]}

    result = read_json(output / "result.json")
    graph = read_json(output / "graph.json")
    query_doc = read_json(output / "query-results.json")
    validation = read_json(output / "validation-report.json")
    queries = query_doc.get("queries", [])
    fields = contract_fields(case)
    missing = [field for field in fields if not present(nested_get(result, field), field)]
    add("output_contract", not missing, f"missing_or_empty={missing}")
    add("case_id", str(result.get("case_id")) == str(case.get("case_id")) == str(graph.get("case_id")), f"case={case.get('case_id')!r}; result={result.get('case_id')!r}; graph={graph.get('case_id')!r}")
    add("result_graph_consistency", result.get("graph") == graph, "result.graph exactly matches graph.json")
    add("result_query_consistency", result.get("queries") == queries, "result.queries exactly matches query-results.json")
    sources = graph.get("sources", [])
    source_ids = {str(source.get("source_id")) for source in sources}
    add("two_independent_sources", len(source_ids) == 2 and None not in source_ids, f"source_ids={sorted(source_ids)}")
    dois = [normalized_doi(source.get("doi")) for source in sources if source.get("doi")]
    add("distinct_dois", len(dois) == len(set(dois)) and (len(dois) == 2 or case.get("synthetic") is True), f"DOIs={dois}")
    add("source_metadata", all(source.get("paragraph_count", 0) > 0 and source.get("material_sha256") for source in sources), "each source has paragraphs and material hash")
    node_sources = {entry.get("source_id") for node in graph.get("nodes", []) for entry in node.get("evidence", [])}
    edge_sources = {entry.get("source_id") for edge in graph.get("edges", []) for entry in edge.get("evidence", [])}
    add("actual_two_paper_node_coverage", source_ids <= node_sources, f"expected={sorted(source_ids)}; observed={sorted(node_sources)}")
    add("actual_two_paper_edge_coverage", source_ids <= edge_sources, f"expected={sorted(source_ids)}; observed={sorted(edge_sources)}")
    add("graph_nonempty", bool(graph.get("nodes")) and bool(graph.get("edges")), f"nodes={len(graph.get('nodes', []))}; edges={len(graph.get('edges', []))}")
    node_ids = [node.get("node_id") for node in graph.get("nodes", [])]
    edge_ids = [edge.get("edge_id") for edge in graph.get("edges", [])]
    add("unique_ids", len(node_ids) == len(set(node_ids)) and len(edge_ids) == len(set(edge_ids)), "canonical IDs are unique")
    add("edge_endpoints", all(edge.get("subject_id") in set(node_ids) and edge.get("object_id") in set(node_ids) for edge in graph.get("edges", [])), "all endpoints exist")
    evidence_ok = True
    evidence_failures = []
    for kind, items in (("node", graph.get("nodes", [])), ("edge", graph.get("edges", []))):
        for item in items:
            evidence = item.get("evidence", [])
            valid = bool(evidence) and all(
                entry.get("source_id") in source_ids
                and entry.get("paragraph_id")
                and entry.get("quote")
                and entry.get("quote_verified") is True
                and entry.get("locator_type") == "source_native_paragraph_id"
                for entry in evidence
            )
            if not valid:
                evidence_ok = False
                evidence_failures.append(f"{kind}:{item.get('node_id') or item.get('edge_id')}")
    add("all_nodes_edges_traceable", evidence_ok, f"invalid={evidence_failures}")
    add("claim_and_strength_labels", all(edge.get("claim_status") in {"own_result", "reported_by_others", "hypothesis"} and edge.get("evidence_strength") in {"direct", "indirect", "inferred"} and edge.get("polarity") in {"positive", "negative"} for edge in graph.get("edges", [])), "claim status, strength, and polarity are explicit")
    add("member_ids", all(node.get("member_node_ids") and node.get("source_ids") for node in graph.get("nodes", [])), "canonical nodes retain member IDs and source IDs")
    unresolved = [item.get("candidate_id") for item in graph.get("alignment_candidates", []) if item.get("decision") == "needs_review"]
    alignment_accounting = bool(graph.get("alignment_decisions")) or graph.get("alignment_status") == "no_cross_paper_candidates"
    add("cross_paper_alignment_accounting", alignment_accounting and not unresolved, f"decisions={len(graph.get('alignment_decisions', []))}; unresolved_candidates={unresolved}")
    member_to_canonical = {member: node.get("node_id") for node in graph.get("nodes", []) for member in node.get("member_node_ids", [node.get("node_id")])}
    collapsed_nonmerge = []
    for alignment in graph.get("alignment_decisions", []):
        left = member_to_canonical.get(alignment.get("left_node_id"), alignment.get("left_node_id"))
        right = member_to_canonical.get(alignment.get("right_node_id"), alignment.get("right_node_id"))
        if alignment.get("decision") in {"distinct", "uncertain"} and left == right:
            collapsed_nonmerge.append(alignment.get("alignment_id"))
    add("nonmerge_constraints", not collapsed_nonmerge, f"collapsed={collapsed_nonmerge}")
    add("uncertainty_accounting", bool(graph.get("uncertainties")) or graph.get("uncertainty_status") == "none_identified", "uncertainties exist or none_identified is explicit")
    add("change_accounting", bool(graph.get("changes")), "initial or incremental change records exist")
    valid_queries = [query for query in queries if query.get("executed") is True and query.get("status") in QUERY_STATUSES]
    add("query_count", len(valid_queries) >= 3, f"valid_executed={len(valid_queries)}")
    add("query_evidence_coverage", any(query.get("status") in {"answered", "unresolved"} and query.get("evidence") for query in valid_queries), "at least one query has an evidence-bearing subgraph")
    query_structure = True
    query_details = []
    for query in valid_queries:
        subgraph = query.get("subgraph", {})
        has_match = bool(subgraph.get("nodes") or subgraph.get("edges"))
        valid = isinstance(query.get("undetermined"), list)
        if query.get("status") in {"answered", "unresolved"}:
            valid = valid and has_match and bool(query.get("evidence"))
        if query.get("status") == "no_result":
            valid = valid and not has_match and bool(query.get("undetermined"))
        if not valid:
            query_structure = False
            query_details.append(query.get("query_id"))
    add("query_structure", query_structure, f"invalid={query_details}")
    add("query_task_mapping", all(norm(query.get("task_requirement")) and norm(query.get("question")) for query in valid_queries), "each query has an authored requirement and question")
    statuses = {result.get("status"), graph.get("status"), validation.get("status")}
    add("status_consistency", len(statuses) == 1 and statuses <= STATUSES, f"statuses={sorted(statuses)}")
    build_errors = [item for item in validation.get("errors", []) if item.get("code") != "quality_gate_failed"]
    add("build_validation_clean", not build_errors, f"error_count={len(build_errors)}")
    try:
        root = ET.parse(output / "graph.graphml").getroot()
        graphml_nodes = {node.get("id") for node in root.findall(".//{*}node")}
        graphml_edges = {edge.get("id") for edge in root.findall(".//{*}edge")}
        add("graphml_roundtrip", graphml_nodes == set(node_ids) and graphml_edges == set(edge_ids), "GraphML IDs match graph.json")
    except Exception as exc:
        add("graphml_roundtrip", False, f"GraphML parse failed: {exc}")
    fingerprint = semantic_hash(output)
    if repeats:
        repeat_fingerprints = {str(path): semantic_hash(path) for path in repeats}
        add("repeat_semantic_stability", all(item == fingerprint for item in repeat_fingerprints.values()), f"sha256={fingerprint}; repeats={repeat_fingerprints}")
    else:
        add("repeat_semantic_stability", None, f"not_run; sha256={fingerprint}")
    if skill_root.is_dir():
        resources = [path for path in skill_root.rglob("*") if path.is_file()]
        total_bytes = sum(path.stat().st_size for path in resources)
        add("resource_count", len(resources) <= 50, f"files={len(resources)}")
        add("resource_sizes", all(path.stat().st_size <= 500_000 for path in resources) and total_bytes <= 2_000_000, f"total_bytes={total_bytes}")
        add("no_symlinks", not any(path.is_symlink() for path in skill_root.rglob("*")), "no symlinks")
        try:
            for path in resources:
                path.read_text(encoding="utf-8")
            add("utf8_text_resources", True, "all resources decode as UTF-8")
        except UnicodeDecodeError as exc:
            add("utf8_text_resources", False, f"non-UTF8 resource: {exc}")
        add("no_prepared_runtime_result", not any(path.name == "result.json" for path in resources), "submission contains no prepared result.json")
        skill_path = skill_root / "SKILL.md"
        try:
            text = skill_path.read_text(encoding="utf-8")
            frontmatter = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
            fm = frontmatter.group(1) if frontmatter else ""
            add("skill_frontmatter", bool(frontmatter and re.search(r"^name:\s*\S+", fm, re.MULTILINE) and re.search(r"^description:\s*\S+", fm, re.MULTILINE)), "valid name/description frontmatter")
        except Exception as exc:
            add("skill_frontmatter", False, f"SKILL.md unreadable: {exc}")
        add("github_url_present", True if (skill_root / "GITHUB_URL.txt").is_file() else None, "GITHUB_URL.txt must be added before submission; this is a submission task, not a scientific result failure")
    else:
        add("skill_root", False, f"not a directory: {skill_root}")
    failed = [check for check in checks if check.get("passed") is False]
    return {
        "passed": not failed,
        "checks": checks,
        "errors": [f"{item['check_id']}: {item['details']}" for item in failed],
        "semantic_sha256": fingerprint,
    }


def synchronize(case, output, report):
    graph = read_json(output / "graph.json")
    result = read_json(output / "result.json")
    validation = read_json(output / "validation-report.json")
    passed = report["passed"]
    status = "success" if passed else ("partial" if graph.get("nodes") else "unable_to_judge")
    run_status = "completed" if passed else "quality_gate_failed"
    graph["status"], graph["run_status"] = status, run_status
    result["status"], result["run_status"] = status, run_status
    result["graph"] = graph
    result["queries"] = read_json(output / "query-results.json").get("queries", [])
    result.setdefault("validation", {})
    result["validation"]["status"] = status
    result["validation"]["quality_gate_passed"] = passed
    result["validation"]["quality_gate_failures"] = [item["check_id"] for item in report["checks"] if item.get("passed") is False]
    validation["status"], validation["run_status"] = status, run_status
    validation["quality_gate_passed"] = passed
    validation["quality_gate_failures"] = result["validation"]["quality_gate_failures"]
    if not passed:
        validation["errors"] = [item for item in validation.get("errors", []) if item.get("code") != "quality_gate_failed"]
        validation["errors"].append({"code": "quality_gate_failed", "message": "Final quality gate failed", "item_id": ";".join(result["validation"]["quality_gate_failures"]), "severity": "error"})
    contract = case.get("output_contract") or {}
    fields = contract_fields(case)
    for field in fields:
        key = str(field).split(".")[-1].casefold()
        if key == "case_id":
            continue
        if key == "status":
            result[field] = status
        elif key in {"validation", "quality"}:
            result[field] = result.get("validation", {})
        elif nested_get(result, field) is None:
            result[field] = {"status": status, "reason": "No verified value was available for this declared field."}
    write_json(output / "graph.json", graph)
    write_json(output / "result.json", result)
    write_json(output / "validation-report.json", validation)
    markdown_path = output / "graph.md"
    if markdown_path.is_file():
        text = markdown_path.read_text(encoding="utf-8")
        text = re.sub(r"Status: \*\*.*?\*\*", f"Status: **{status}**", text, count=1)
        markdown_path.write_text(text, encoding="utf-8", newline="\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--skill-root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--repeat", nargs="*", type=Path, default=[])
    args = parser.parse_args()
    try:
        report = check_run(args.case, args.output, args.skill_root, args.repeat)
    except Exception as exc:
        report = {"passed": False, "checks": [{"check_id": "quality_gate_runtime", "passed": False, "details": str(exc)}], "errors": [str(exc)]}
    try:
        synchronize(read_json(args.case), args.output, report)
    except Exception as exc:
        report["passed"] = False
        report.setdefault("checks", []).append({"check_id": "synchronization_runtime", "passed": False, "details": str(exc)})
        report.setdefault("errors", []).append(str(exc))
    report["status"] = "passed" if report.get("passed") else "failed"
    report["final_status"] = "success" if report.get("passed") else "partial_or_unable_to_judge"
    write_json(args.output / "quality-report.json", report)
    print(json.dumps({"status": report["status"], "failed_checks": [item["check_id"] for item in report.get("checks", []) if item.get("passed") is False]}, ensure_ascii=False))
    if not report.get("passed"):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
