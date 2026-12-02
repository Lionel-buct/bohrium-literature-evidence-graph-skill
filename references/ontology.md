# Entity and relation ontology

## Scope is part of identity

| Scope | Meaning | Cross-paper handling |
|---|---|---|
| `generic_concept` | A reusable scientific concept, type, method family, or material class | May merge only with explicit two-sided evidence and the same entity type |
| `study_specific` | A result, observation, system, or construct defined by one study | Keep distinct unless an external stable identifier is supplied |
| `instance` | A sample, batch, dataset, model instance, device, or measured object | Never merge merely because a generic label is shared |

Entity types: `researcher`, `material`, `material_instance`, `method`, `model_instance`, `task`, `metric`, `dataset`, `conclusion`. The graph is intentionally small and task-driven; it is not a universal paper index.

## Directional relations

All edges use `subject_id -> object_id`.

| Predicate | Typical direction |
|---|---|
| `uses` | user/method -> material, method, dataset, or tool |
| `investigates` | researcher/study -> task or object |
| `evaluates` | study/method -> task, material, metric, or instance |
| `synthesized_from` | material/instance -> precursor or process |
| `measured_on` | method/metric -> sample or device instance |
| `reports_value` | sample/model/study -> metric, with values in qualifiers |
| `compares` | comparison subject -> comparison object |
| `outperforms` | better subject -> compared baseline |
| `supports` | evidence/conclusion -> proposition or conclusion |
| `contradicts` | proposition/result -> contradicted proposition/result |
| `predicts` | model instance -> metric or outcome |
| `based_on` | model/method instance -> method, theory, or dataset |
| `calibrated_on` | model -> calibration dataset |
| `has_condition` | subject -> explicitly named condition |

`predicate` may be extended with a lowercase underscore term when the paper needs a more precise relation, but the direction and full quote must remain explicit.

## Attribution and strength

- `own_result`: the paper reports this study's own observation.
- `reported_by_others`: the sentence cites or reviews another study; do not present it as this paper's verification.
- `hypothesis`: proposed but not established by the quoted passage.
- `direct`: the quoted sentence directly expresses the relation.
- `indirect`: context or citation is needed.
- `inferred`: the Agent added an interpretation and it must be flagged as such.

Negation is encoded by `polarity=negative`; do not use a positive edge with a negated quote. Different conditions are not automatically contradictions. A contradiction requires explicit incompatibility or a source-stated conflict.

## Numeric and contextual qualifiers

Keep these in each edge's `qualifiers` when relevant: sample/device ID, dataset split, model version, temperature, pressure, illumination, electrolyte, time window, value, unit, uncertainty, comparison baseline, and source-specific protocol. The Script checks whether numbers occur near the quote; that is a locating aid, not proof of ownership or conversion.
