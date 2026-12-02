# Runtime interface and minimal synthetic example

## Paths

- Skill: `/skills/weekly-skill`
- Input: `/input/case.json`, `/input/task.md`, and actual material files
- Intermediate: `/app/work`
- Final: `/app/output/result.json`

The organiser's input normally contains `corpus-manifest.json`, `material.json`, `primary-material.json`, `secondary-material.json`, and optionally `secondary-publisher.xml`. `material.json` is an aggregate and must not become a third source. If a case uses `environment/resources.yaml`, bundled paths are resolved relative to the `environment/` directory in the runtime; this Skill's own `environment/resources.yaml` declares package files only.

## Required semantic extraction shape

```json
{
  "schema_version": "1.0",
  "case_id": "case-id-from-input",
  "nodes": [
    {
      "node_id": "P1:n1",
      "name": "exact entity wording from the paper",
      "entity_type": "material",
      "scope": "study_specific",
      "aliases": [],
      "evidence": [
        {"source_id": "P1", "paragraph_id": "Par4", "quote": "short verbatim original sentence or clause"}
      ]
    }
  ],
  "edges": [
    {
      "edge_id": "P1:e1",
      "subject_id": "P1:n1",
      "predicate": "uses",
      "object_id": "P1:n2",
      "polarity": "positive",
      "claim_status": "own_result",
      "evidence_strength": "direct",
      "qualifiers": {"sample": "sample ID", "condition": "as stated"},
      "evidence": [
        {"source_id": "P1", "paragraph_id": "Par5", "quote": "verbatim quote containing the relation"}
      ]
    }
  ],
  "alignments": [],
  "uncertainties": [],
  "conflicts": []
}
```

## Query shape

```json
{
  "queries": [
    {
      "query_id": "Q1",
      "question": "What does this method use under the reported condition?",
      "task_requirement": "report an evidence-bound method-material relation",
      "task_quote": "construct an evidence-bound graph",
      "type": "neighbors",
      "parameters": {"node_id": "P1:n1", "direction": "out", "predicate": "uses"},
      "undetermined": []
    },
    {
      "query_id": "Q2",
      "question": "Which papers report a comparable finding?",
      "type": "relation",
      "parameters": {"predicate": "reports_value"},
      "undetermined": ["Conditions must be compared before claiming equivalence."]
    },
    {
      "query_id": "Q3",
      "question": "Is the named sample present in the graph?",
      "type": "search",
      "parameters": {"text": "sample ID"},
      "undetermined": []
    }
  ]
}
```

## Minimal invocation

```bash
python scripts/kg.py inspect --input /input --work /app/work --output /app/output
python scripts/kg.py build --case /input/case.json \
  --corpus /app/work/corpus-index.json \
  --extraction /app/work/extraction.json \
  --queries /app/work/queries.json \
  --work /app/work --output /app/output
python scripts/self_check.py --case /input/case.json \
  --output /app/output --skill-root ..
```

`inspect` writes `/app/work/extraction-template.json`. It is a schema-shaped scaffold with an empty node array; it contains no scientific answer and must not be reported as a completed extraction.
