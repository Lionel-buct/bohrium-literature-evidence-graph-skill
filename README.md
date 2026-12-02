# literature-evidence-graph

A Bohrium Skill for turning the two independent papers supplied in `/input` into a queryable, evidence-bound knowledge graph. Every substantive node and every directed edge must return to a real `source_id`, a source-native `paragraph_id`, and a short verbatim quote. Cross-paper aliases are never merged silently, and all three query executions come from the actual graph.

## Why this design

A language model is used for what it does well: reading scientific prose, identifying study-specific entities, deciding relation direction and conditions, and deciding whether two cross-paper surfaces denote the same concept. The deterministic scripts do the parts that should not depend on confidence:

- index paper text while keeping source metadata separate;
- refuse unknown sources, paragraphs, endpoints, and non-verbatim quotes;
- preserve source-specific numbers and conditions;
- apply only explicit, two-sided cross-paper merges;
- execute graph queries rather than accepting hand-written answer subgraphs;
- map every runtime `output_contract` field and write honest partial results;
- independently synchronize `success`, `partial`, and failure status.

## Package

```text
SKILL.md
GITHUB_URL.txt              # must be a real public URL before submission
scripts/kg.py
scripts/self_check.py
schemas/extraction.schema.json
schemas/queries.schema.json
references/ontology.md
references/interface.md
environment/resources.yaml
README.md
LICENSE.txt
```

`GITHUB_URL.txt` is intentionally not fabricated. Add the public repository/directory URL only after the work is actually published and can be opened without login.

The root is the Skill itself. The evaluator installs it at `/skills/weekly-skill`; do not
submit an outer directory that contains the Skill one level lower.

## Installation and runtime

The evaluator installs this directory at `/skills/weekly-skill`. The scripts require Python 3.10+ and use only the standard library. Run them from any current directory with absolute paths:

```bash
python /skills/weekly-skill/scripts/kg.py inspect \
  --input /input --work /app/work --output /app/output

python /skills/weekly-skill/scripts/kg.py build \
  --case /input/case.json \
  --corpus /app/work/corpus-index.json \
  --extraction /app/work/extraction.json \
  --queries /app/work/queries.json \
  --work /app/work --output /app/output

python /skills/weekly-skill/scripts/self_check.py \
  --case /input/case.json --output /app/output \
  --skill-root /skills/weekly-skill
```

## Minimal example

`examples/mini/` is a synthetic two-paper fixture with a complete, locally executable
input and call sequence. It is explicitly a development example, not an official case
answer. See `examples/mini/README.md` for the commands and the illustrative output shape.

## Inputs

The organiser supplies `case.json`, `task.md`, `corpus-manifest.json`, `material.json`, `primary-material.json`, `secondary-material.json`, and optionally `secondary-publisher.xml`. `material.json` is an aggregate index, not a third paper. The root DOI/title/authors belong to the first paper and are never propagated to the second.

## Outputs

`result.json` includes every original `output_contract` field plus the graph, evidence index, executed queries, cross-paper alignment decisions, conflicts, uncertainties, source coverage, changes, and validation state. Readable/queryable exports include `graph.json`, `graph.md`, `graph.graphml`, `nodes.csv`, `edges.csv`, `evidence-index.json`, and `query-results.json`.

## Failure behaviour

- Missing or unreadable material: `unable_to_judge`, with the missing file and stage named.
- Usable graph with unresolved cross-paper candidate or an incomplete query set: `partial`, never silently successful.
- Script/input exception: `run_status=failed`, with a manual handoff point.
- Paper does not report something: uncertainty, not a negative scientific claim.
- Query finds no graph match: `no_result`, not proof that the paper negates the proposition.

## Tests

The repository smoke test uses a synthetic two-paper corpus that is clearly marked as a development fixture, not an official case answer. It checks a valid build, quote rejection, missing-ID handling, cross-paper non-merge, and three executable queries.

## Licence

MIT. See `LICENSE.txt`.
