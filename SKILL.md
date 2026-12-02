---
name: literature-evidence-graph
version: 1.0.0
description: Build a queryable, evidence-bound literature knowledge graph from the actual two-paper corpus supplied in /input. Use when the task asks for entity and relation extraction, JATS paragraph provenance, cross-paper alias merge/non-merge decisions, evidence-bound graph queries, conflict/uncertainty reporting, or incremental graph updates. Do not use for a plain paper summary or a review without graph construction.
---

# Evidence-bound literature knowledge graph

Turn the actual papers in `/input` into one graph whose substantive nodes and edges return to a real paper, an explicit source paragraph ID, and a short verbatim quote. The executing Agent performs scientific reading and semantic judgement. The bundled scripts perform deterministic indexing, evidence verification, query execution, contract filling, export, and quality control.

## Non-negotiable facts

- Read `/input/task.md` and `/input/case.json` in full. Preserve `case_id` and every field under `output_contract`.
- Use `/app/work` for intermediate files and write final artifacts to `/app/output/result.json` and `/app/output/`.
- `primary-material.json` and `secondary-material.json` are independent papers. `material.json` is an aggregate index, not a third paper. `secondary-publisher.xml` is only for checking linearised text, especially formulas.
- Root DOI, title, and authors describe the first paper only unless a field explicitly identifies the second paper. Never propagate them to the second source.
- `source_id`, `paragraph_id`, and a short quote are mandatory for every substantive node and edge. The locator is the organiser's JATS/provider paragraph ID, not a PDF page. If a paragraph has no explicit ID, report it as skipped; do not invent an ID or a page number.
- Do not infer pixels, supplementary files, underlying measurements, or numbers that are not present in the supplied text. Keep source-internal conflicts and unreported values visible.
- Never treat a shared generic method/material term as proof that two papers used the same physical sample, dataset, model instance, or condition.

## Execution sequence

### 1. Inspect the case and index the corpus

```bash
python /skills/weekly-skill/scripts/kg.py inspect \
  --input /input --work /app/work --output /app/output
```

Read `/app/work/corpus-index.json`, then read both complete paper texts from the files named there. Confirm two independent `source_id` values and inspect `warnings`, `skipped_paragraphs`, source metadata, and paragraph IDs. The script also creates an initial honest `unable_to_judge/in_progress` result skeleton. If a required paper is missing or unreadable, preserve that skeleton and report material absence separately from a software failure.

### 2. Write a small semantic extraction

Create `/app/work/extraction.json` using `schemas/extraction.schema.json`. Start with the most important entities and relations needed by the task, then enrich only where the source supports it. Do not create a node merely to fill a type.

For each node record its observed name, entity type, scope, aliases, and at least one evidence entry. For each edge record subject, directed predicate, object, polarity, attribution, evidence strength, source-specific qualifiers/conditions, and at least one evidence entry.

- `claim_status=own_result` only for the authors' own reported result.
- `claim_status=reported_by_others` for a citation, review statement, or another study's result.
- `claim_status=hypothesis` for an author proposal not established by the quoted text.
- `evidence_strength=direct` only when the quote itself supports the entity or relation; `indirect` and `inferred` must remain explicit.
- Put samples, datasets, model versions, numeric values, units, and experimental conditions in `qualifiers`, not in a cross-paper universal claim.
- Co-occurrence alone is not a relation. Prefer a short quote containing the relation verb and, when possible, both endpoints.
- Keep values separate by source. Do not average, pool, or transfer a result from one paper to the other.

### 3. Record cross-paper alignment explicitly

For every candidate sharing a normalised name or alias across the two papers, add an alignment record with `decision` equal to `merge`, `distinct`, or `uncertain`. Evidence must cover both compared sources.

- `merge` is allowed only for the same `entity_type` and `scope=generic_concept`; the rationale and both-source evidence must support identity.
- `distinct` is required for same-name samples, datasets, model instances, study-specific conclusions, or incompatible conditions.
- `uncertain` means the supplied text cannot decide. Keep the nodes separate and identify the manual review point.
- If there are no cross-paper candidates after full reading, set top-level `alignment_status` to `no_cross_paper_candidates` and explain that in the result.

### 4. Write and execute at least three real queries

Create `/app/work/queries.json` using `schemas/queries.schema.json`. Derive the questions from `task.md` and the actual graph, not from a prepared template. Supported types are `neighbors`, `relation`, `path`, and `search`. A query may be `no_result`, but three identical empty searches do not satisfy the task. At least one query must return an evidence-bearing subgraph.

Each query should include a specific `task_requirement` and, when possible, a verbatim `task_quote`. The build step executes every query against the graph; do not hand-write answer subgraphs. Use `undetermined` for conditions, conflicts, or missing links that prevent a universal answer.

### 5. Build early and preserve partial output

```bash
python /skills/weekly-skill/scripts/kg.py build \
  --case /input/case.json \
  --corpus /app/work/corpus-index.json \
  --extraction /app/work/extraction.json \
  --queries /app/work/queries.json \
  --work /app/work \
  --output /app/output
```

Build once after a minimal valid extraction and three queries. This produces a valid `partial` result early. Continue only if there is time to enrich it. The build cannot silently turn an unverifiable quote into evidence: invalid evidence is rejected and reported.

If a task uses an additional declared contract field not covered by the standard aliases, create `/app/work/result-overrides.json` with only that declared field and pass `--overrides /app/work/result-overrides.json`. Do not override core graph, query, source, status, or validation fields.

### 6. Run the quality gate and finalise the status

```bash
python /skills/weekly-skill/scripts/self_check.py \
  --case /input/case.json --output /app/output \
  --skill-root /skills/weekly-skill
```

The gate checks contract completeness, two distinct sources, actual node/edge coverage of both papers, verbatim evidence, endpoints, cross-paper decisions, query execution, and status consistency. If it fails, return to the source and extraction rather than editing the report. `success` is assigned only after the gate passes. A partial result must name its limits.

For a new paper added to an existing graph, save the old graph and pass `--previous-graph /app/work/previous-graph.json`. Existing canonical IDs are retained where possible; additions, unchanged items, merges, and conflicts are recorded in `changes`.

## Output contract

`/app/output/result.json` always contains `case_id`, an honest `status`, `run_status`, graph content, source records, evidence, executed queries, alignment decisions, conflicts, uncertainties, changes, and every original `output_contract` field. Empty legitimate fields are represented as explicit status-bearing objects rather than `null`. Readable exports are also written to `graph.json`, `graph.md`, `evidence-index.json`, `query-results.json`, and `validation-report.json`.

Status meanings:

- `success`: quality gate passed; evidence, sources, and all three query executions are complete.
- `partial`: a usable graph exists, but a quality check, source coverage, or query is incomplete; limitations are listed.
- `unable_to_judge`: the material or evidence is insufficient to form a scientific graph.
- `unsupported`: the requested result is outside the supplied material or input type.

`run_status=failed` is reserved for an actual script/input failure and is never conflated with “the paper did not report it”. A query `no_result` likewise means no graph match, not a negative finding in the paper.

## Reliability and limits

The scripts use Python 3.10+ and the standard library only. Do not require network, private files, model credentials, or a user-specific absolute path. Do not put a prepared `result.json`, a formal case answer, a trace, or a cache into the Skill package.

Mechanical checks cannot prove that a relation direction, sample identity, unit, or scientific interpretation is correct. Before finishing, reread every merge/distinct decision, every quantitative/negative edge, and at least one query subgraph. State any remaining semantic warning in `uncertainties` or downgrade to `partial`.

See `references/ontology.md`, `references/interface.md`, and `schemas/` for field definitions and a minimal synthetic example. The example is illustrative only and is not an official case result.
