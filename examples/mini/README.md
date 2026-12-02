# Minimal synthetic example

This is a development example, not an official case and not a prepared answer. The two
papers, DOIs, entities, quotes, and measurements are synthetic.

From the Skill root, run the same three-stage interface used by the evaluator against this
small input:

```bash
python scripts/kg.py inspect --input examples/mini --work /tmp/leg-work --output /tmp/leg-output
cp examples/mini/extraction.example.json /tmp/leg-work/extraction.json
cp examples/mini/queries.example.json /tmp/leg-work/queries.json
python scripts/kg.py build --case examples/mini/case.json \
  --corpus /tmp/leg-work/corpus-index.json \
  --extraction /tmp/leg-work/extraction.json \
  --queries /tmp/leg-work/queries.json \
  --work /tmp/leg-work --output /tmp/leg-output
python scripts/self_check.py --case examples/mini/case.json \
  --output /tmp/leg-output --skill-root .
```

The example output is illustrative: two independent sources, six readable paragraphs, three
nodes after one explicit generic-metric merge, two directed edges, one `merge` and one
`distinct` decision, and three executed queries. The quality gate should report `success`.
The scripts verify every quote against the supplied paragraph text and do not contain any
scientific answer for the evaluator's cases.
