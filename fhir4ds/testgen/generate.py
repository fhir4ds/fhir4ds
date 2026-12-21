"""Coverage-guided, bounded candidate generation (AMUX-309, plan §5.4).

For every supported decision point the seed fixtures do not exercise ("gap"),
apply the applicable named mutations to copies of the seed fixtures, evaluate
each copy, and record what happened. The loop is bounded (``max_per_gap``
candidates per gap, ``max_total`` overall, a seeded RNG, deterministic
ordering) and it never labels an expectation: candidates are recorded with
their *observed* results for review (INV-F).

Evaluation purity (INV-A): each evaluation loads an isolated resource snapshot
on the run connection; seed fixtures are deep-copied before mutation.
"""

from __future__ import annotations

import copy
import random
from dataclasses import dataclass, replace
from datetime import date
from typing import Any

from .coverage import (
    EVALUATED,
    NOT_EVALUATED,
    CoverageObservation,
    CoverageReport,
    compute,
    observe_patient,
)
from .decisionpoints import DecisionPoint, DecisionPointSet
from .mutations import (
    MUTATION_NAMES,
    Fixture,
    MutationContext,
    apply_mutation,
    derived_id,
    reference_identity,
)
from .records import (
    BLOCKED,
    NEEDS_REVIEW,
    Candidate,
    GenerateStats,
    candidate_id,
    edit_signature,
    fixture_digest,
)

_TEMPORAL = frozenset(
    {
        "during",
        "before",
        "after",
        "on or before",
        "on or after",
        "on-or-before",
        "on-or-after",
        "before or on",
        "after or on",
        "included in",
        "includes",
        "properly includes",
    }
)
# FHIR choice elements: the CQL property name maps to several JSON element names.
_CHOICE_SUFFIXES: dict[str, tuple[str, ...]] = {
    "value": (
        "valueQuantity",
        "valueCodeableConcept",
        "valueString",
        "valueBoolean",
        "valueInteger",
        "valueDateTime",
    ),
    "effective": ("effectiveDateTime", "effectivePeriod", "effectiveInstant", "effectiveTiming"),
    "onset": ("onsetDateTime", "onsetPeriod", "onsetAge", "onsetString"),
    "performed": ("performedDateTime", "performedPeriod"),
}


@dataclass(frozen=True)
class GenerateOptions:
    seed: int = 20261219
    max_per_gap: int = 3
    max_total: int = 200
    max_seed_patients_per_gap: int = 5
    period_start: date | None = None
    period_end: date | None = None
    parameters: dict[str, Any] | None = None
    code_pool: tuple[tuple[str, str, str], ...] = ()
    exclusion_template: dict[str, Any] | None = None  # never invented
    max_attempts: int = 2000  # hard bound on mutation attempts per run


@dataclass(frozen=True)
class GenerateResult:
    candidates: tuple[Candidate, ...]
    fixtures: dict[str, Fixture]  # candidate patient id -> mutated fixture
    coverage_before: CoverageReport
    coverage_after: CoverageReport
    stats: GenerateStats
    # (patient id, diagnostics) for seeds or candidates that failed to evaluate
    errors: tuple[tuple[str, list[str]], ...] = ()


# -- evaluation -----------------------------------------------------------


class RunEvaluator:
    """One connection per run with a fresh, isolated resource snapshot per patient."""

    def __init__(
        self,
        points: DecisionPointSet,
        main: Any,
        includes: list[Any],
        *,
        populations: dict[str, str],
        valuesets: list[dict[str, Any]] | None = None,
        parameters: dict[str, Any] | None = None,
    ) -> None:
        import fhir4ds
        from fhir4ds.cql.parser import ast_nodes, parse_cql

        library = parse_cql(main.text)
        context_name = (
            getattr(library.context, "name", library.context)
            if library.context is not None
            else None
        )
        if str(context_name) != "Patient":
            raise ValueError(
                f"testgen supports 'context Patient' libraries only; {main.name!r} declares "
                f"context {context_name!r}"
            )
        defines = {s.name for s in library.statements if isinstance(s, ast_nodes.Definition)}
        unknown = sorted(set(populations.values()) - defines)
        if unknown:
            # Fail fast: an unknown define would otherwise be observed as None.
            raise ValueError(
                f"populations name defines that {main.name!r} does not define: {unknown}; "
                f"available: {sorted(defines)[:12]}{'…' if len(defines) > 12 else ''}"
            )
        self.points = points
        self.main = main
        self.includes = includes
        self.populations = populations
        self.valuesets = valuesets or []
        self.parameters = parameters
        self._conn = fhir4ds.create_connection()
        self._fixtures: dict[str, Fixture] = {}
        try:
            self._load(self.valuesets, valuesets=True)
        except ValueError:
            self._conn.close()
            raise

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> RunEvaluator:
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    def _load(self, resources: list[dict[str, Any]], *, valuesets: bool = False) -> None:
        from fhir4ds.operations.capabilities.dataset_ops import load_dataset
        from fhir4ds.operations.envelopes import DatasetSpec

        result = load_dataset(
            DatasetSpec(
                resources=None if valuesets else resources,
                valueset_resources=resources if valuesets else None,
            ),
            self._conn,
        )
        if not result.ok:
            details = "; ".join(str(getattr(d, "message", d)) for d in result.diagnostics)
            raise ValueError(f"fixture load failed: {details}")

    def load(self, fixtures: dict[str, Fixture]) -> None:
        self._fixtures = fixtures

    def observe(
        self, patient_id: str, fixture: Fixture | None = None
    ) -> tuple[dict[str, bool | None], CoverageObservation, list[str]]:
        """Explain one patient. Pass ``fixture`` to load its resources first.

        Returns the observed population values, the coverage observation and
        the evaluation diagnostics (non-empty = the fixture did not evaluate).
        """
        from fhir4ds.operations.capabilities.evaluate import explain_patient
        from fhir4ds.operations.envelopes import DatasetSpec

        # Each evaluation has its own resource snapshot. Reusing the connection
        # preserves terminology while preventing duplicate source identities or
        # unfiltered references from leaking between patients.
        selected = fixture if fixture is not None else self._fixtures.get(patient_id)
        try:
            if selected is None:
                raise ValueError(f"no fixture for patient {patient_id!r}")
            identities = [(str(r.get("resourceType")), str(r.get("id"))) for r in selected.values()]
            if len(identities) != len(set(identities)):
                raise ValueError("fixture contains duplicate typed resource identities")
            self._conn.execute("DELETE FROM resources")
            self._load(list(selected.values()))
        except ValueError as exc:
            return {}, observe_patient(patient_id, self.points, []), [str(exc)]
        # Ask for every definition: coverage needs the evidence of inner
        # defines too, not only of the populations a reviewer asked to observe.
        result = explain_patient(
            self.includes,
            self.main,
            DatasetSpec(resources=[]),
            patient_id,
            self._conn,
            parameters=self.parameters,
            output_columns=None,
        )
        diagnostics = [str(getattr(d, "message", d)) for d in (result.diagnostics or [])]
        values = {
            label: (bool(value) if value is not None else None)
            for label, value in result.populations.items()
        }
        if not result.ok and not diagnostics:
            diagnostics.append("patient evaluation failed")
        missing = set(self.populations.values()) - set(values)
        if missing and not diagnostics:
            diagnostics.append(
                f"population definitions did not produce Boolean results: {sorted(missing)}"
            )
        observed = (
            {label: values.get(define) for label, define in self.populations.items()}
            if self.populations
            else values
        )
        definitions = list(result.definitions)
        known = {d["column"] for d in definitions}
        # Membership flags attest that a definition was evaluated, but their
        # null-to-false boundary cannot attest to the original CQL outcome.
        definitions.extend({"column": name, "evidence": []} for name in values if name not in known)
        return observed, observe_patient(patient_id, self.points, definitions), diagnostics


def observe_fixture(
    points: DecisionPointSet,
    main: Any,
    includes: list[Any],
    fixture: Fixture,
    patient_id: str,
    *,
    populations: dict[str, str],
    valuesets: list[dict[str, Any]] | None = None,
    parameters: dict[str, Any] | None = None,
) -> tuple[dict[str, bool | None], CoverageObservation, list[str]]:
    """One-shot: evaluate a single fixture on its own private connection."""
    with RunEvaluator(
        points, main, includes, populations=populations, valuesets=valuesets, parameters=parameters
    ) as evaluator:
        return evaluator.observe(patient_id, fixture)


# -- gap -> mutation plan -------------------------------------------------


def _element_pointer(dp: DecisionPoint, fixture: Fixture) -> str | None:
    """JSON pointer (in the fixture's resources) of the element a comparison reads."""
    if dp.kind != "comparison" or dp.resource_type is None:
        return None
    left = str(getattr(dp.left, "detail", "") or "")
    if "." in left:
        attr = left.rsplit(".", 1)[-1]
    elif left.isidentifier() and left[:1].islower():
        attr = left
    else:
        return None
    for name in _CHOICE_SUFFIXES.get(attr, (attr,)):
        if any(dp.resource_type == r.get("resourceType") and name in r for r in fixture.values()):
            return f"/{name}"
    return None


def _resource_type(points: DecisionPointSet, dp: DecisionPoint) -> str | None:
    """The retrieve type a decision reads, when it is unambiguous.

    Taken from the decision itself, else from the definition's statically
    collected retrieve types when the definition mentions exactly one type
    (a decision under ``First(...)`` has no type of its own). Ambiguous or
    unknown stays ``None`` — the planner does not guess.
    """
    if dp.resource_type:
        return dp.resource_type
    types = points.definition_types.get(f"{dp.library}::{dp.definition}", ())
    return types[0] if len(types) == 1 else None


def plan_mutations(
    dp: DecisionPoint, fixture: Fixture, options: GenerateOptions
) -> list[tuple[str, MutationContext]]:
    """Applicable ``(mutation, context)`` pairs for one gap, in deterministic order."""
    pointer = _element_pointer(dp, fixture)
    base = MutationContext(
        rng=random.Random(options.seed),
        resource_type=dp.resource_type,
        element=pointer,
        period_start=options.period_start,
        period_end=options.period_end,
        code_pool=options.code_pool,
        template=None,
    )
    op = (dp.operator or "").lower()
    attr = (pointer or "").lstrip("/")
    is_presence = dp.kind == "exists" or ".where" in dp.path
    plan: list[tuple[str, MutationContext]] = []
    if op in ("=", "!=", "~", "!~") and attr == "status":
        plan += [("observation_status_to_final", base), ("observation_status_to_preliminary", base)]
    if op in _TEMPORAL and pointer:
        plan += [("shift_across_period_start", base), ("shift_across_period_end", base)]
    if is_presence and dp.resource_type:
        plan += [("add_qualifying_event", base), ("delete_qualifying_event", base)]
    if op in ("in", "contains", "~", "=") and options.code_pool and dp.resource_type:
        plan.append(("change_coding", base))
    if pointer and dp.resource_type:
        plan.append(("remove_optional_value", base))
    if options.exclusion_template is not None and is_presence:
        plan.append(("add_exclusion_condition", replace(base, template=options.exclusion_template)))
    ordered: list[tuple[str, MutationContext]] = []
    seen: set[str] = set()
    for name, ctx in plan:
        if name in MUTATION_NAMES and name not in seen:
            seen.add(name)
            ordered.append((name, ctx))
    return ordered


# -- the loop -------------------------------------------------------------


def generate_candidates(
    points: DecisionPointSet,
    fixtures: dict[str, Fixture],
    main: Any,
    includes: list[Any],
    *,
    populations: dict[str, str],
    valuesets: list[dict[str, Any]] | None = None,
    options: GenerateOptions | None = None,
) -> GenerateResult:
    """Generate bounded candidates for every coverage gap in ``points``.

    ``populations`` maps a label to the CQL define it observes; those defines
    are the columns evaluated for every seed and candidate.
    """
    options = options or GenerateOptions()
    valuesets = valuesets or []
    stats = GenerateStats()
    with RunEvaluator(
        points,
        main,
        includes,
        populations=populations,
        valuesets=valuesets,
        parameters=options.parameters,
    ) as evaluator:
        return _generate(points, fixtures, main, includes, populations, options, stats, evaluator)


def _generate(
    points: DecisionPointSet,
    fixtures: dict[str, Fixture],
    main: Any,
    includes: list[Any],
    populations: dict[str, str],
    options: GenerateOptions,
    stats: GenerateStats,
    evaluator: RunEvaluator,
) -> GenerateResult:
    seeds: dict[str, CoverageObservation] = {}
    seed_observed: dict[str, dict[str, bool | None]] = {}
    errors: list[tuple[str, list[str]]] = []
    evaluator.load(fixtures)
    for patient_id in sorted(fixtures):
        observed, observation, diagnostics = evaluator.observe(patient_id)
        if diagnostics:
            errors.append((patient_id, diagnostics))  # reported, never hidden
            continue
        seeds[patient_id] = observation
        seed_observed[patient_id] = observed
    before = compute(points, seeds.values())

    gaps = [
        dp
        for dp in points.points
        if dp.supported and before.per_point[dp.id]["status"] in (EVALUATED, NOT_EVALUATED)
    ]
    stats.gaps = len(gaps)

    candidates: list[Candidate] = []
    candidate_fixtures: dict[str, Fixture] = {}
    observations: dict[str, CoverageObservation] = dict(seeds)
    signatures: set[tuple[str, str]] = set()
    per_gap: dict[str, int] = {}
    counter = 0
    reserved = {
        (str(r.get("resourceType")), str(r.get("id")))
        for seed in fixtures.values()
        for r in seed.values()
    }
    exhausted = False

    def _blocked() -> bool:
        return stats.applied >= options.max_total or stats.attempts >= options.max_attempts

    for dp in sorted(gaps, key=lambda d: d.id):
        if exhausted:
            break
        seed_ids = [
            pid
            for pid in sorted(seeds)
            if seeds[pid].statuses.get(dp.id) in (EVALUATED, NOT_EVALUATED)
        ][: options.max_seed_patients_per_gap]
        for seed_id in seed_ids:
            seed = fixtures[seed_id]
            gap = replace(dp, resource_type=_resource_type(points, dp))
            for name, ctx in plan_mutations(gap, seed, options):
                if per_gap.get(dp.id, 0) >= options.max_per_gap or _blocked():
                    if _blocked():
                        exhausted = True
                    break
                stats.attempts += 1
                fixture = copy.deepcopy(seed)
                result = apply_mutation(
                    name, fixture, replace(ctx, rng=random.Random(options.seed + stats.attempts))
                )
                if result is None:
                    stats.noop += 1
                    continue
                edits = tuple(result.edits)
                signature = (
                    seed_id,
                    edit_signature(edits) if edits else f"{name}:{dp.id}:{result.blocked_reason}",
                )
                if signature in signatures:
                    stats.duplicates += 1
                    continue
                signatures.add(signature)
                seed_digest = fixture_digest(seed)
                if result.blocked_reason is not None:
                    stats.blocked += 1
                    candidates.append(
                        Candidate(
                            id=candidate_id(seed_digest, f"{name}:{dp.id}", edits),
                            seed_patient_id=seed_id,
                            patient_id=seed_id,
                            mutation=name,
                            intended_decision_ids=(dp.id,),
                            edits=(),
                            observed=dict(seed_observed[seed_id]),
                            seed_observed=dict(seed_observed[seed_id]),
                            intended_exercised=False,
                            status=BLOCKED,
                            blocked_reason=result.blocked_reason,
                            note="fixture unchanged; the proposed mutation was blocked",
                        )
                    )
                    continue
                while True:
                    counter += 1
                    suffix = f"-tg{counter}"
                    new_id = derived_id(seed_id, suffix)
                    identities = {
                        (r["resourceType"], derived_id(r["id"], suffix)) for r in fixture.values()
                    }
                    if not identities & reserved:
                        reserved.update(identities)
                        break
                reidentify(fixture, seed_id, new_id)
                observed, observation, diagnostics = evaluator.observe(new_id, fixture)
                if diagnostics:
                    errors.append((new_id, diagnostics))
                    stats.noop += 1
                    continue
                exercised = str(observation.statuses.get(dp.id, "")).startswith("exercised")
                candidates.append(
                    Candidate(
                        id=candidate_id(seed_digest, name, edits),
                        seed_patient_id=seed_id,
                        patient_id=new_id,
                        mutation=name,
                        intended_decision_ids=(dp.id,),
                        edits=edits,
                        observed=observed,
                        seed_observed=dict(seed_observed[seed_id]),
                        intended_exercised=exercised,
                        status=NEEDS_REVIEW,
                        note="engine result recorded for review; the expectation is not auto-labelled",
                    )
                )
                candidate_fixtures[new_id] = fixture
                observations[new_id] = observation
                stats.applied += 1
                per_gap[dp.id] = per_gap.get(dp.id, 0) + 1
                stats.intended_exercised += int(exercised)

    stats.needs_review = sum(1 for c in candidates if c.status == NEEDS_REVIEW)
    stats.useful = sum(1 for c in candidates if c.population_changes)
    after = compute(points, observations.values())
    return GenerateResult(
        candidates=tuple(candidates),
        fixtures=candidate_fixtures,
        coverage_before=before,
        coverage_after=after,
        stats=stats,
        errors=tuple(errors),
    )


def reidentify(fixture: Fixture, old_patient_id: str, new_patient_id: str) -> None:
    """Rename the fixture's typed resource identities and internal references."""
    suffix = "-tg" + new_patient_id.rsplit("-tg", 1)[-1]
    if not suffix[3:].isdigit() or derived_id(old_patient_id, suffix) != new_patient_id:
        raise ValueError(f"{new_patient_id!r} is not a derived id of {old_patient_id!r}")
    renamed = {(r["resourceType"], r["id"]): derived_id(r["id"], suffix) for r in fixture.values()}
    bare = {}
    for (_, rid), target in renamed.items():
        bare.setdefault(rid, []).append(target)

    def rewrite_reference(value: str) -> str:
        identity = reference_identity(value)
        if identity in renamed:
            return f"{identity[0]}/{renamed[identity]}"
        if len(bare.get(value, [])) == 1:
            return bare[value][0]
        return value

    def rewrite(node: Any) -> Any:
        if isinstance(node, dict):
            return {
                k: rewrite_reference(v) if k == "reference" and isinstance(v, str) else rewrite(v)
                for k, v in node.items()
            }
        if isinstance(node, list):
            return [rewrite(v) for v in node]
        return node

    reidentified: Fixture = {}
    for key, resource in fixture.items():
        kind, rid = resource["resourceType"], resource["id"]
        updated = rewrite(resource)
        updated["id"] = renamed[(kind, rid)]
        new_key = f"{kind}/{updated['id']}" if "/" in key else updated["id"]
        if new_key in reidentified:
            raise ValueError(f"candidate resource identity collision: {new_key}")
        reidentified[new_key] = updated
    fixture.clear()
    fixture.update(reidentified)
