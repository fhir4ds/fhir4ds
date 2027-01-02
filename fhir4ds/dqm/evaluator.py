"""MeasureEvaluator — orchestrates FHIR Measure evaluation with optional audit."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import warnings
from collections.abc import Collection, Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from html import escape
from pathlib import Path
from typing import Any

import duckdb
import numpy as np

from fhir4ds.bulk_insert import insert_rows

try:
    import pandas as pd
except ImportError as exc:  # actionable: name the missing extra, not the module
    # QA-D10-006 (v0.0.29): pandas is the `[measures]` extra, and this module
    # is the first thing a measure caller imports. A bare
    # ModuleNotFoundError: No module named 'pandas' left the reader to guess
    # which extra to install — every sibling optional surface (serve, hapi,
    # mongo) names its extra instead.
    raise ImportError(
        "fhir4ds.dqm requires the optional measures extra: "
        "pip install 'fhir4ds-v2[measures]'"
    ) from exc

from .artifacts import ArtifactResolver, LibraryArtifact, create_artifact_resolver
from .audit import AuditEngine
from .errors import DQMError, MeasureParseError  # noqa: F401
from .models import MeasureResult
from .narrative import NarrativeGenerator
from .parser import MeasureParser
from .types import AuditMode, AuditOrStrategy, AuditPersona, GroupMap, PopulationMap

logger = logging.getLogger(__name__)


# QA-D09-004 (v0.0.29): the label a valueless (null) stratum carries. FHIR states
# value absence with the `dataAbsentReason` extension, code `unknown`; the text is
# the same word so a reader sees one vocabulary, not a fabricated "null".
_ABSENT_STRATUM_TEXT = "unknown"


_TARGET_PATIENT_TABLE = "_fhir4ds_target_patients"

# QA-20-001/002 (iteration 20): the population counts a DQM summary publishes.
# They are derived from `MeasureEvaluator._population_masks` ONLY — the mask map
# is the single authority for attribution, and every entry here corresponds to a
# population code the parser accepts (``MeasureParser.POPULATION_CODES``) plus
# the two derived finals. Adding a population means adding it here AND to the
# mask map, which is what makes a "computed then lost" count impossible.
_POPULATION_SUMMARY_KEYS = (
    "initial_population",
    "denominator",
    "denominator_exclusion",
    "denominator_exception",
    "denominator_final",
    "numerator",
    "numerator_exclusion",
    "numerator_final",
    "measure_population",
    # QA-D04-001 (v0.0.29): the continuous-variable populations. The parser accepts them
    # (MeasurePopulationType), so the summary must publish them — the invariant above is
    # "computed then lost is impossible", and a declared population with no entry here would
    # be exactly that.
    "measure_population_exclusion",
    "measure_observation",
    "measure_population_observation",
)

_CQL_INCLUDE_RE = re.compile(
    r"^\s*include\s+([A-Za-z][A-Za-z0-9_.]*)\b"
    r"(?:\s+version\s+'([^']+)')?",
    re.IGNORECASE | re.MULTILINE,
)


@dataclass
class CompiledGroup:
    """Reusable SQL artifact for one Measure group."""

    group: GroupMap
    sql: str
    audit_mode: AuditMode
    prepared_name: str | None = None
    prepared: bool = False
    patient_scope: str = "literal"


@dataclass
class CompiledMeasure:
    """Reusable SQL artifacts for a parsed FHIR Measure."""

    groups: list[CompiledGroup]
    pop_map: PopulationMap
    populations: dict[str, Any]
    parameters: dict[str, Any]
    measure_url: str | None
    audit_mode: AuditMode
    filter_to_ip: bool
    patient_scope: str
    generate_narratives: bool
    cache_key: str


@dataclass
class CompiledMeasureMetrics:
    """Worker-local counters for compiled Measure reuse and execution."""

    cache_hits: int = 0
    cache_misses: int = 0
    compile_count: int = 0
    compile_ms: float = 0.0
    execute_count: int = 0
    execute_ms: float = 0.0
    prepared_count: int = 0
    prepared_fallback_count: int = 0
    last_cache_key: str | None = None
    last_compile_ms: float | None = None
    last_execute_ms: float | None = None
    last_patient_count: int | None = None


class MeasureEvaluator:
    """Evaluate FHIR Measures against patient data with optional audit trails."""

    def __init__(
        self,
        conn: Any,
        audit_or_strategy: AuditOrStrategy = AuditOrStrategy.TRUE_BRANCH,
        narrative_generator: NarrativeGenerator | None = None,
    ):
        if conn is not None and not hasattr(conn, "execute"):
            raise TypeError(
                f"Expected a DuckDB connection for 'conn', got {type(conn).__name__}"
            )
        self.conn = conn
        self._parser = MeasureParser()
        self._audit_engine = AuditEngine()
        self._audit_or_strategy = audit_or_strategy
        self._narrative = narrative_generator or NarrativeGenerator()
        # Stored after evaluate() for downstream exports
        self._last_pop_map: PopulationMap | None = None
        self._last_parameters: dict | None = None
        # Cache expensive registries across evaluate() calls (QA-005)
        self._cached_fhir_schema: Any = None
        self._cached_profile_registry: Any = None
        self._cached_model_config: Any = None
        self._compiled_measure_cache: dict[str, CompiledMeasure] = {}
        self._compiled_measure_metrics = CompiledMeasureMetrics()
        self._loaded_terminology_keys: set[str] = set()

    def evaluate(
        self,
        measure_bundle: str | Path | dict | None = None,
        cql_library_path: str | Path | dict | None = None,
        parameters: dict | None = None,
        audit: bool = False,
        audit_mode: str | AuditMode = AuditMode.NONE,
        filter_to_ip: bool = False,
        patient_ids: list[str] | None = None,
        include_paths: list[str] | None = None,
        valueset_paths: list[str | Path] | None = None,
        generate_narratives: bool = False,
        include_supporting_evidence: bool = False,
        artifact_resolver: ArtifactResolver | None = None,
        measure_ref: str | Path | dict | None = None,
    ) -> MeasureResult:
        """Evaluate a FHIR Measure against the resources table.

        Args:
            measure_bundle: Path to Measure JSON, or parsed dict.
            cql_library_path: Path to the CQL library file (.cql).
            parameters: CQL parameter overrides.
            audit: If True, use full audit mode (backward compat).
                   Ignored when ``audit_mode`` is explicitly set to a
                   non-NONE value.
            audit_mode: Controls audit granularity:
                - ``"none"``: No audit (default).
                - ``"population"``: Population-only audit — lightweight
                  struct_pack(result, evidence) from retrieve CTEs without
                  expression-level wrapping.  Much smaller SQL.
                - ``"full"``: Full expression wrapping with audit_and/or/leaf
                  macros for maximum evidence detail.
            filter_to_ip: If True, only return rows for patients who meet
                the Initial Population criteria.
            patient_ids: Optional patient ID filter.
            include_paths: Paths to directories containing included CQL libraries.
            valueset_paths: Optional ValueSet JSON files or directories. When
                supplied without an explicit artifact resolver, these are used
                by the default file resolver to load CQL-declared terminology.
            generate_narratives: If True (requires audit), enriches each
                   audit struct in-place with a ``narrative`` field containing
                   a plain-English explanation.  No separate columns are added.
            include_supporting_evidence: If True, include Measure-authored
                   supporting evidence definitions as ``evidence_*`` output
                   columns for downstream individual MeasureReport generation.

        Returns:
            MeasureResult containing the DataFrame, population map, and parameters.
            Access the DataFrame via ``result.dataframe``.

        Raises:
            FileNotFoundError: If measure_bundle or cql_library_path not found.
            MeasureParseError: If Measure JSON is malformed.
            DQMError: If CQL translation or execution fails.
            ValueError: If generate_narratives=True but audit is disabled.
        """
        # Resolve effective audit mode (backward compat: audit=True → FULL)
        effective_mode = AuditMode(audit_mode)
        if effective_mode == AuditMode.NONE and audit:
            effective_mode = AuditMode.FULL

        if generate_narratives and effective_mode == AuditMode.NONE:
            raise ValueError("Narratives require audit=True")

        resolver, measure_artifact, library_artifact = self._resolve_artifacts(
            measure_bundle=measure_bundle,
            cql_library_path=cql_library_path,
            include_paths=include_paths,
            valueset_paths=valueset_paths,
            artifact_resolver=artifact_resolver,
            measure_ref=measure_ref,
        )
        measure_dict = measure_artifact.resource
        pop_map = self._parser.parse(measure_dict)
        self._last_pop_map = pop_map
        self._last_parameters = parameters or {}

        try:
            from fhir4ds.cql import CQLToSQLTranslator, parse_cql
        except ImportError as e:
            raise DQMError(f"cql-py is required: {e}") from e

        # Evaluate each group
        group_dfs: list[pd.DataFrame] = []
        for group in pop_map.groups:
            df = self._evaluate_group(
                group=group,
                pop_map=pop_map,
                library_artifact=library_artifact,
                artifact_resolver=resolver,
                parameters=parameters or {},
                patient_ids=patient_ids,
                audit_mode=effective_mode,
                include_supporting_evidence=include_supporting_evidence,
                parse_cql=parse_cql,
                translator_cls=CQLToSQLTranslator,
            )
            if filter_to_ip:
                df = self._filter_to_initial_population(df, effective_mode)
            df["_group_id"] = group.group_id
            group_dfs.append(df)

        if not group_dfs:
            raise DQMError(f"Measure '{pop_map.measure_id}' produced no results")

        # Prune evidence before concatenation to preserve group context
        if effective_mode != AuditMode.NONE:
            for i, gdf in enumerate(group_dfs):
                group_dfs[i] = self._prune_population_evidence(
                    gdf,
                    pop_map,
                    group=pop_map.groups[i] if i < len(pop_map.groups) else None,
                )

        if len(group_dfs) == 1:
            result_df = group_dfs[0].drop(columns=["_group_id"])
        else:
            result_df = pd.concat(group_dfs, ignore_index=True)

        if generate_narratives and effective_mode != AuditMode.NONE:
            result_df = self._add_narratives(result_df, pop_map, effective_mode)

        populations = {
            column: p.cql_expression
            for g in pop_map.groups
            for column, p in zip(self._population_columns(g.populations), g.populations, strict=True)
        }
        return MeasureResult(
            dataframe=result_df,
            populations=populations,
            parameters=parameters or {},
            measure_url=pop_map.measure_canonical,
            cql_library_url=pop_map.cql_library_ref,
            pop_map=pop_map,
        )

    def compile_measure(
        self,
        measure_bundle: str | Path | dict | None = None,
        cql_library_path: str | Path | dict | None = None,
        parameters: dict | None = None,
        audit: bool = False,
        audit_mode: str | AuditMode = AuditMode.NONE,
        filter_to_ip: bool = False,
        patient_ids: list[str] | None = None,
        patient_scope: str = "literal",
        include_paths: list[str] | None = None,
        valueset_paths: list[str | Path] | None = None,
        generate_narratives: bool = False,
        include_supporting_evidence: bool = False,
        artifact_resolver: ArtifactResolver | None = None,
        measure_ref: str | Path | dict | None = None,
    ) -> CompiledMeasure:
        """Compile a Measure to reusable SQL without executing it."""
        effective_mode = AuditMode(audit_mode)
        if effective_mode == AuditMode.NONE and audit:
            effective_mode = AuditMode.FULL
        if generate_narratives and effective_mode == AuditMode.NONE:
            raise ValueError("Narratives require audit=True")
        if patient_scope not in {"literal", "target_table"}:
            raise ValueError(
                "patient_scope must be one of 'literal' or 'target_table', "
                f"got {patient_scope!r}"
            )
        if patient_scope == "target_table" and patient_ids is not None:
            raise ValueError(
                "patient_ids must be supplied to execute_compiled_measure() "
                "when patient_scope='target_table'"
            )

        resolver, measure_artifact, library_artifact = self._resolve_artifacts(
            measure_bundle=measure_bundle,
            cql_library_path=cql_library_path,
            include_paths=include_paths,
            valueset_paths=valueset_paths,
            artifact_resolver=artifact_resolver,
            measure_ref=measure_ref,
        )
        measure_dict = measure_artifact.resource
        pop_map = self._parser.parse(measure_dict)
        self._last_pop_map = pop_map
        self._last_parameters = parameters or {}

        cache_key = self._compiled_measure_cache_key(
            measure_dict=measure_dict,
            measure_source_id=measure_artifact.source_id,
            library_artifact=library_artifact,
            artifact_resolver=resolver,
            parameters=parameters or {},
            audit_mode=effective_mode,
            filter_to_ip=filter_to_ip,
            patient_ids=patient_ids,
            patient_scope=patient_scope,
            generate_narratives=generate_narratives,
            include_supporting_evidence=include_supporting_evidence,
        )
        self._compiled_measure_metrics.last_cache_key = cache_key
        cached = self._compiled_measure_cache.get(cache_key)
        if cached is not None:
            self._compiled_measure_metrics.cache_hits += 1
            return cached
        self._compiled_measure_metrics.cache_misses += 1

        try:
            from fhir4ds.cql import CQLToSQLTranslator, parse_cql
        except ImportError as e:
            raise DQMError(f"cql-py is required: {e}") from e

        compile_started = time.perf_counter()
        library = parse_cql(library_artifact.text)

        groups = [
            self._compile_group(
                group=group,
                pop_map=pop_map,
                library=library,
                library_artifact=library_artifact,
                artifact_resolver=resolver,
                parameters=parameters or {},
                patient_ids=patient_ids,
                patient_scope=patient_scope,
                audit_mode=effective_mode,
                include_supporting_evidence=include_supporting_evidence,
                parse_cql=parse_cql,
                translator_cls=CQLToSQLTranslator,
                cache_key=cache_key,
                group_index=index,
            )
            for index, group in enumerate(pop_map.groups)
        ]
        populations = {
            column: p.cql_expression
            for g in pop_map.groups
            for column, p in zip(self._population_columns(g.populations), g.populations, strict=True)
        }
        compiled = CompiledMeasure(
            groups=groups,
            pop_map=pop_map,
            populations=populations,
            parameters=parameters or {},
            measure_url=pop_map.measure_canonical,
            audit_mode=effective_mode,
            filter_to_ip=filter_to_ip,
            patient_scope=patient_scope,
            generate_narratives=generate_narratives,
            cache_key=cache_key,
        )
        self._compiled_measure_cache[cache_key] = compiled
        compile_ms = (time.perf_counter() - compile_started) * 1000
        self._compiled_measure_metrics.compile_count += 1
        self._compiled_measure_metrics.compile_ms += compile_ms
        self._compiled_measure_metrics.last_compile_ms = compile_ms
        return compiled

    def execute_compiled_measure(
        self,
        compiled: CompiledMeasure,
        patient_ids: list[str] | None = None,
    ) -> MeasureResult:
        """Execute a previously compiled Measure."""
        if compiled.patient_scope == "target_table":
            if patient_ids is None:
                raise ValueError(
                    "patient_ids are required when executing a compiled measure "
                    "with patient_scope='target_table'"
                )
            self._populate_target_patient_table(patient_ids)
        elif patient_ids is not None:
            raise ValueError(
                "patient_ids cannot override a compiled measure that used "
                "literal patient scoping"
            )

        execute_started = time.perf_counter()
        group_dfs: list[pd.DataFrame] = []
        try:
            for compiled_group in compiled.groups:
                try:
                    df = self._execute_compiled_group(compiled_group)
                except Exception as exc:
                    raise DQMError(
                        f"Evaluation failed for group '{compiled_group.group.group_id}': {exc}"
                    ) from exc
                if compiled.filter_to_ip:
                    df = self._filter_to_initial_population(df, compiled.audit_mode)
                df["_group_id"] = compiled_group.group.group_id
                group_dfs.append(df)
        finally:
            self._clear_cql_variables()

        if not group_dfs:
            raise DQMError(f"Measure '{compiled.pop_map.measure_id}' produced no results")

        if compiled.audit_mode != AuditMode.NONE:
            for i, gdf in enumerate(group_dfs):
                group_dfs[i] = self._prune_population_evidence(
                    gdf,
                    compiled.pop_map,
                    group=compiled.pop_map.groups[i] if i < len(compiled.pop_map.groups) else None,
                )

        if len(group_dfs) == 1:
            result_df = group_dfs[0].drop(columns=["_group_id"])
        else:
            result_df = pd.concat(group_dfs, ignore_index=True)

        if compiled.generate_narratives and compiled.audit_mode != AuditMode.NONE:
            result_df = self._add_narratives(
                result_df,
                compiled.pop_map,
                compiled.audit_mode,
            )

        self._last_pop_map = compiled.pop_map
        self._last_parameters = compiled.parameters
        execute_ms = (time.perf_counter() - execute_started) * 1000
        self._compiled_measure_metrics.execute_count += 1
        self._compiled_measure_metrics.execute_ms += execute_ms
        self._compiled_measure_metrics.last_execute_ms = execute_ms
        self._compiled_measure_metrics.last_patient_count = (
            len(patient_ids) if patient_ids is not None else None
        )
        return MeasureResult(
            dataframe=result_df,
            populations=compiled.populations,
            parameters=compiled.parameters,
            measure_url=compiled.measure_url,
            cql_library_url=compiled.pop_map.cql_library_ref if compiled.pop_map else None,
            pop_map=compiled.pop_map,
        )

    def compiled_measure_metrics(self) -> dict[str, Any]:
        """Return compile/execute counters for this evaluator instance."""
        metrics = asdict(self._compiled_measure_metrics)
        metrics["compile_ms"] = round(float(metrics["compile_ms"]), 3)
        metrics["execute_ms"] = round(float(metrics["execute_ms"]), 3)
        if metrics["last_compile_ms"] is not None:
            metrics["last_compile_ms"] = round(float(metrics["last_compile_ms"]), 3)
        if metrics["last_execute_ms"] is not None:
            metrics["last_execute_ms"] = round(float(metrics["last_execute_ms"]), 3)
        return metrics

    def invalidate_prepared_statements(self) -> None:
        """
        Drop any prepared-statement handle on cached compiled measures.

        Materialization workers recreate the ``resources`` view for source-level
        patient pushdown and call this after changing the source view.

        Since v0.0.30 (QA-D09-001) compiled measures are executed as raw SQL,
        never through a reused DuckDB ``PREPARE``d statement: a prepared plan
        kept stale statistics across mutations of ``resources`` and the
        target-patient table, dropping newly inserted resource types and
        padding ``patient_id`` values. So there is no prepared plan left to
        invalidate, and this only resets the per-group flags; the compiled SQL
        cache is untouched. The method is kept because the workers call it, and
        ``prepared_count`` remains in the materialization tables' column layout
        (it now always reads 0).
        """
        for compiled in self._compiled_measure_cache.values():
            for group in compiled.groups:
                group.prepared = False
                group.prepared_name = None

    def summary_report(self, result: Any) -> dict:
        """Generate a summary report from evaluation results.

        Args:
            result: MeasureResult, DataFrame, or a DuckDB relation.

        Returns:
            Dict with population counts and performance rate.
            For multi-group measures (DataFrame has ``_group_id`` column),
            the dict additionally contains a ``"groups"`` key mapping each
            group_id to its own summary dict.
        """
        pop_map: PopulationMap | None = None
        if isinstance(result, MeasureResult):
            df = result.dataframe
            pop_map = result.pop_map
        elif hasattr(result, "df"):
            df = result.df()
        else:
            df = result
            pop_map = self._last_pop_map

        def _summary_for_df(frame: pd.DataFrame, group: GroupMap | None = None) -> dict:
            def _population_mask(col_name: str) -> pd.Series:
                if col_name not in frame.columns:
                    return pd.Series(False, index=frame.index, dtype=bool)
                return frame[col_name].apply(_audit_cell_is_true).astype(bool)

            population_masks = self._population_masks(
                _population_mask, _declared_populations(pop_map, group)
            )

            # QA-20-001/002 (iteration 20): every published count comes from
            # `_population_masks` and nowhere else. Hand-listing the keys here
            # (and re-deriving the exception mask) is what silently dropped
            # `measure_population` and published a placeholder exception count.
            missing = [key for key in _POPULATION_SUMMARY_KEYS if key not in population_masks]
            if missing:
                raise DQMError(
                    "_population_masks did not publish "
                    f"{missing}; refusing to report a population count that the "
                    "attribution never computed."
                )
            counts = {
                key: int(population_masks[key].sum())
                for key in _POPULATION_SUMMARY_KEYS
            }
            # A population code declared more than once has one column per
            # declaration (QA-D04-003); the summary keys above carry the first.
            # Every further one is counted under its own column, so the report
            # can publish it instead of dropping it.
            declared_groups = (
                [group] if group is not None else list(getattr(pop_map, "groups", None) or [])
            )
            for group_ in declared_groups:
                for column in self._population_columns(group_.populations):
                    if column not in counts and column in frame.columns:
                        counts[column] = int(_population_mask(column).sum())

            denom_final = counts["denominator_final"]
            numer_final = counts["numerator_final"]

            if denom_final > 0:
                performance_rate = numer_final / denom_final
                if performance_rate < 0.0 or performance_rate > 1.0:
                    logger.warning(
                        "Performance rate %.4f out of [0,1] range "
                        "(numer_final=%d, denom_final=%d) - clamping",
                        performance_rate, numer_final, denom_final,
                    )
                    performance_rate = max(0.0, min(1.0, performance_rate))
                performance_rate = round(performance_rate, 4)
            else:
                # QA-D09-006 (v0.0.29): FHIR R4 `MeasureReport.group.measureScore` is
                # "calculated ... based on the contents of the populations". An empty
                # denominator leaves the proportion UNDEFINED — 0.0 is a claim that
                # every eligible patient failed, which is indistinguishable from a
                # genuine 0%. `None` means "not computed"; the report omits the score.
                performance_rate = None

            # Use distinct patient count if patient_id column exists,
            # guarding against any residual row duplication from audit JOINs.
            if "patient_id" in frame.columns:
                total = frame["patient_id"].nunique()
            else:
                total = len(frame)

            summary = {
                **counts,
                "performance_rate": performance_rate,
                "total_patients": total,
            }

            if group is not None and group.stratifiers:
                summary["stratifiers"] = self._stratifier_summaries(
                    frame, group, population_masks
                )

            return summary

        group_by_id = {g.group_id: g for g in pop_map.groups} if pop_map else {}
        sole_group = pop_map.groups[0] if pop_map and len(pop_map.groups) == 1 else None

        overall = _summary_for_df(df, sole_group if "_group_id" not in df.columns else None)

        # Multi-group: add per-group breakdowns.
        # QA-D04-003 (v0.0.30): preserve every declared group in summary["groups"]
        # even when filter_to_ip=True leaves 0 rows for that group, so
        # to_measure_report() never falls back to the overall summary and copies
        # another group's counts/score onto an empty group.
        if "_group_id" in df.columns:
            group_summaries: dict[str, dict] = {}
            ordered_gids: list[str] = []
            if pop_map is not None:
                for g in pop_map.groups:
                    if g.group_id not in ordered_gids:
                        ordered_gids.append(g.group_id)
            for gid in df["_group_id"].dropna().unique():
                gid_str = str(gid)
                if gid_str not in ordered_gids:
                    ordered_gids.append(gid_str)
            group_id_col = df["_group_id"].astype(str)
            for gid_str in ordered_gids:
                gdf = df[group_id_col == gid_str]
                # Drop _group_id so it doesn't interfere with patient counts
                group_summaries[gid_str] = _summary_for_df(
                    gdf.drop(columns=["_group_id"]),
                    group_by_id.get(gid_str),
                )
            overall["groups"] = group_summaries

        return overall

    def _population_masks(
        self,
        population_mask: Any,
        declared_populations: Collection[str] | None = None,
    ) -> dict[str, pd.Series]:
        """Build DQM population masks with exclusion/exception semantics applied.

        ``declared_populations`` names the population columns the group declares
        (``_col_name`` spelling). A continuous-variable measure is defined by its
        measure-population / measure-population-exclusion / measure-observation
        populations and need not declare an initial population at all (FHIR R4
        ``Measure.group.population``); the measure population is then not gated
        on an undeclared IPP (QA-D04-001 — it silently counted 0).

        SINGLE AUTHORITY (QA-20-001/002, iteration 20): every key published here
        is the EFFECTIVE mask that attribution uses — including
        ``denominator_exception`` (only patients that survived the denominator
        exclusion and did NOT meet the numerator, per the AGENTS.md "DQM
        Population Attribution" order) and ``denominator_final`` (the same
        patients with an applicable exception removed). Callers must read these
        masks, never re-derive them and never publish a placeholder: a count
        that disagrees with its own members is worse than an error.

        ``population_mask(col_name)`` returns a boolean Series aligned to the
        caller's frame index; the returned map is built from that callback
        alone, so it needs no frame of its own.
        """
        ip_mask = population_mask("initial_population")
        denom_mask = ip_mask & population_mask("denominator")
        denom_excl_mask = denom_mask & population_mask("denominator_exclusion")
        denom_after_excl_mask = denom_mask & ~denom_excl_mask
        numer_mask = denom_after_excl_mask & population_mask("numerator")
        numer_excl_mask = numer_mask & population_mask("numerator_exclusion")
        denom_except_mask = (
            denom_after_excl_mask
            & ~numer_mask
            & population_mask("denominator_exception")
        )

        _ipp_declared = (
            declared_populations is None or self._col_name("initial-population") in declared_populations
        )
        measure_population_mask = population_mask("measure_population")
        if _ipp_declared:
            measure_population_mask = ip_mask & measure_population_mask
        # QA-D04-001 (v0.0.29): the continuous-variable measure population has its own exclusion
        # and observation populations. The exclusion narrows the population (an excluded member is
        # not a measure-population member); the observations are what that population is measured
        # on, so they are counted over the members that remain.
        measure_population_excl_mask = (
            measure_population_mask & population_mask("measure_population_exclusion")
        )
        measure_population_final_mask = measure_population_mask & ~measure_population_excl_mask

        return {
            "initial_population": ip_mask,
            "denominator": denom_mask,
            "denominator_exclusion": denom_excl_mask,
            "denominator_after_exclusion": denom_after_excl_mask,
            "denominator_exception": denom_except_mask,
            "denominator_final": denom_after_excl_mask & ~denom_except_mask,
            "numerator": numer_mask,
            "numerator_exclusion": numer_excl_mask,
            "numerator_final": numer_mask & ~numer_excl_mask,
            "measure_population": measure_population_final_mask,
            "measure_population_exclusion": measure_population_excl_mask,
            "measure_observation": (
                measure_population_final_mask & population_mask("measure_observation")
            ),
            "measure_population_observation": (
                measure_population_final_mask
                & population_mask("measure_population_observation")
            ),
        }

    def _stratifier_summaries(
        self,
        frame: pd.DataFrame,
        group: GroupMap,
        population_masks: dict[str, pd.Series],
    ) -> list[dict[str, Any]]:
        """Summarize configured Measure stratifiers for one group frame."""
        summaries: list[dict[str, Any]] = []
        for strat_index, stratifier in enumerate(group.stratifiers):
            base = {
                "id": stratifier.stratifier_id,
                "code_text": stratifier.code_text,
                "strata": [],
            }
            if stratifier.components:
                component_cols = [
                    self._stratifier_component_col(strat_index, comp_index)
                    for comp_index, _ in enumerate(stratifier.components)
                ]
                if not all(col in frame.columns for col in component_cols):
                    summaries.append(base)
                    continue
                columns = tuple(component_cols)
                keys = frame.apply(
                    lambda row, columns=columns: tuple(
                        self._stratifier_value(row[col]) for col in columns
                    ),
                    axis=1,
                )
                for key in self._ordered_unique(keys):
                    mask = keys == key
                    components = [
                        {
                            "id": component.component_id,
                            "code_text": component.code_text,
                            "value": value,
                            "text": self._stratum_value_text(value),
                        }
                        for component, value in zip(stratifier.components, key, strict=True)
                    ]
                    base["strata"].append(
                        {
                            "components": components,
                            "population": self._stratum_population_counts(
                                mask, group, population_masks
                            ),
                        }
                    )
            else:
                col_name = self._stratifier_col(strat_index)
                if col_name not in frame.columns:
                    summaries.append(base)
                    continue
                values = self._stratifier_values(frame, col_name)
                keys = self._ordered_unique(values)
                if self._has_boolean_values(keys):
                    # QA-D09-004 (v0.0.29): a boolean-shaped stratifier describes
                    # strata in terms of `true`/`false`, but a patient whose value
                    # is NULL belongs to NEITHER — forcing the key set to
                    # [True, False] silently dropped that patient, so
                    # sum(stratum IPP) disagreed with the group IPP. The null
                    # value is its own (absent) stratum.
                    absent = any(_cell_is_absent(key) for key in keys)
                    keys = [True, False] + ([None] if absent else [])
                for key in keys:
                    mask = self._stratum_mask(values, key)
                    base["strata"].append(
                        {
                            "value": key,
                            "text": self._stratum_value_text(key),
                            "population": self._stratum_population_counts(
                                mask, group, population_masks
                            ),
                        }
                    )
            summaries.append(base)
        return summaries

    def _stratum_population_counts(
        self,
        stratum_mask: pd.Series,
        group: GroupMap,
        population_masks: dict[str, pd.Series],
    ) -> dict[str, int]:
        """Count each configured population inside a stratum.

        Keyed by the population code (the summary's public shape); a code
        declared more than once is keyed ``<code>`` then ``<code>#2``,
        ``<code>#3`` ... so no declaration overwrites another (QA-D04-003).
        """
        counts: dict[str, int] = {}
        for col_name in self._population_columns(group.populations):
            mask = population_masks.get(col_name)
            if mask is None:
                mask = pd.Series(False, index=stratum_mask.index, dtype=bool)
            counts[self._population_summary_key(col_name)] = int((stratum_mask & mask).sum())
        return counts

    @staticmethod
    def _stratum_mask(values: pd.Series, key: Any) -> pd.Series:
        """Boolean mask of the rows whose stratifier value is *key*.

        QA-D09-004 (v0.0.29): ``Series == None`` is never True in pandas (object
        dtype compares element-wise and a null value equals nothing), so the
        absent stratum used to be created and then match NO patient — its counts
        published as zeros while the group's own counts included those patients.
        A null key matches the null values explicitly.

        The null test must be a null TEST, not ``is None``: under pandas 3 /
        duckdb 2.0 a missing string cell arrives as ``float('nan')``, which
        ``is None`` never matched — the absent stratum existed, matched nobody
        again, and published ``nan``.
        """
        if _cell_is_absent(key):
            return values.map(_cell_is_absent).astype(bool)
        return values == key

    @staticmethod
    def _stratifier_values(frame: pd.DataFrame, col_name: str) -> pd.Series:
        """Normalize a stratifier column to an object-dtype Series of values.

        ``Series.apply`` re-infers its result dtype, so a normalized ``None``
        handed back for a ``str``-dtype column (pandas 3 / duckdb 2.0) is
        coerced straight back to ``nan`` — the normalization would be undone
        before the keys were derived. Building the Series explicitly with
        ``dtype=object`` keeps the absent value the one thing every consumer
        agrees on: ``None``.
        """
        return pd.Series(
            [MeasureEvaluator._stratifier_value(value) for value in frame[col_name].tolist()],
            index=frame.index,
            dtype=object,
        )

    @staticmethod
    def _stratifier_value(value: Any) -> Any:
        """Return the value part of a raw or audit-wrapped stratifier cell."""
        if isinstance(value, dict) and "result" in value:
            value = value.get("result")
        if _cell_is_absent(value):
            return None
        if isinstance(value, np.generic):
            return value.item()
        # QA-022 (iter 9): DuckDB LIST()-projected stratifier cells arrive as
        # numpy object arrays, not Python lists. Singleton arrays unwrap to
        # their scalar stratum value (the canonical property-path stratifier
        # case, e.g. `define "Strat": Patient.gender`); multi-element arrays
        # serialize to canonical JSON so stratum keys stay hashable/stable.
        if isinstance(value, np.ndarray):
            if value.size == 1:
                item = value.item()
                if isinstance(item, (dict, list)):
                    return json.dumps(item, sort_keys=True, default=str)
                return item
            return json.dumps(value.tolist(), sort_keys=True, default=str)
        if isinstance(value, (dict, list)):
            return json.dumps(value, sort_keys=True, default=str)
        return value

    @staticmethod
    def _ordered_unique(values: Any) -> list[Any]:
        """Return unique values in first-seen order."""
        seen: set[str] = set()
        out: list[Any] = []
        for value in values:
            key = json.dumps(value, sort_keys=True, default=str)
            if key in seen:
                continue
            seen.add(key)
            out.append(value)
        return out

    @staticmethod
    def _has_boolean_values(values: list[Any]) -> bool:
        """Whether a stratum value set is boolean-shaped."""
        return any(isinstance(value, (bool, np.bool_)) for value in values)

    @staticmethod
    def _stratum_value_text(value: Any) -> str:
        """Serialize a stratum value into MeasureReport text form."""
        if isinstance(value, (bool, np.bool_)):
            return "true" if bool(value) else "false"
        if _cell_is_absent(value):
            return _ABSENT_STRATUM_TEXT
        return str(value)

    # ── Export Methods ──────────────────────────────────────────────────

    def to_csv(self, result: pd.DataFrame | MeasureResult, path: str | Path) -> Path:
        """Export evaluation results to CSV.

        Dict/list columns (e.g., audit structs) are serialized as JSON strings
        to ensure round-trip fidelity.

        Args:
            result: MeasureResult or DataFrame from evaluate().
            path: Destination file path.

        Returns:
            Path to the written CSV file.
        """
        out = Path(path)
        df = result.dataframe if isinstance(result, MeasureResult) else result
        # Serialize complex columns (dicts/lists) as JSON, not Python repr
        df_out = df.copy()
        for col in df_out.columns:
            sample = df_out[col].dropna().head(1)
            if not sample.empty and isinstance(sample.iloc[0], (dict, list)):
                df_out[col] = df_out[col].apply(
                    lambda x: json.dumps(x, default=str) if isinstance(x, (dict, list)) else x
                )
        df_out.to_csv(out, index=False)
        return out

    def to_measure_report(
        self,
        result: pd.DataFrame | MeasureResult,
        period_start: str | date | None = None,
        period_end: str | date | None = None,
        status: str = "complete",
        report_type: str = "summary",
    ) -> dict:
        """Generate a FHIR MeasureReport resource from evaluation results.

        Args:
            result: MeasureResult from evaluate(), or a DataFrame (legacy).
            period_start: Measurement period start (ISO date string or date).
            period_end: Measurement period end (ISO date string or date).
            status: Report status (default: "complete").
            report_type: Report type — "summary", "individual", "subject-list".

        Returns:
            Dict conforming to FHIR MeasureReport resource structure.
        """
        if isinstance(result, MeasureResult):
            pop_map = result.pop_map
            params = result.parameters
            df = result.dataframe
        else:
            # Legacy: fall back to instance state (deprecated)
            warnings.warn(
                "Passing a DataFrame to to_measure_report() is deprecated. "
                "Pass the MeasureResult returned by evaluate() instead.",
                DeprecationWarning,
                stacklevel=2,
            )
            pop_map = self._last_pop_map
            params = self._last_parameters or {}
            df = result

        if pop_map is None:
            raise DQMError("No evaluation has been run yet. Call evaluate() first.")
        if report_type == "individual":
            self._validate_individual_report_frame(df)
        if report_type == "subject-list":
            # QA-D9E-001 (v0.0.26 D9 EXPLORER): FHIR requires subject-list
            # reports to name the members of each population via
            # population.subjectResults references (R4 MeasureReport: "the
            # report lists the patients that are members of each
            # population"). Previously this documented report_type produced
            # a summary-shaped report with no subjectResults — silently
            # non-conformant. Members are carried as CONTAINED List
            # resources referenced by local "#" URIs.
            if "patient_id" not in df.columns:
                raise DQMError(
                    "Subject-list MeasureReport requires a patient_id column."
                )

        summary_input: Any = result if isinstance(result, MeasureResult) else df
        summary = self.summary_report(summary_input)
        group_summaries = summary.get("groups", {})

        # Resolve period
        ps = _to_date_str(period_start) if period_start else None
        pe = _to_date_str(period_end) if period_end else None
        if ps is None or pe is None:
            mp = params.get("Measurement Period")
            if isinstance(mp, (list, tuple)) and len(mp) >= 2:
                ps = ps or _to_date_str(mp[0])
                pe = pe or _to_date_str(mp[1])
        if ps is None or pe is None:
            raise DQMError(
                "Measurement period is required but was not provided. "
                "Pass period_start/period_end or set the 'Measurement Period' parameter."
            )

        # QA-D9E-001 (v0.0.26 D9 EXPLORER): subject-list members per
        # population, honoring the same attribution masks as the summary.
        subject_members: dict[tuple[str, str], list[str]] = {}
        if report_type == "subject-list":
            if "_group_id" in df.columns:
                group_frames = {
                    gid: df[df["_group_id"] == gid].drop(columns=["_group_id"])
                    for gid in df["_group_id"].unique()
                }
            else:
                group_frames = {g.group_id: df for g in pop_map.groups}
            for group in pop_map.groups:
                gdf = group_frames.get(group.group_id)
                if gdf is None or gdf.empty:
                    continue
                masks = self._population_masks(
                    lambda col, _gdf=gdf: _gdf[col].apply(_audit_cell_is_true)
                    if col in _gdf.columns
                    else pd.Series(False, index=_gdf.index, dtype=bool),
                    declared_populations=_declared_populations(pop_map, group),
                )
                for col_name in self._population_columns(group.populations):
                    mask = masks.get(col_name)
                    if mask is None:
                        continue
                    members = sorted(
                        str(pid) for pid in gdf.loc[mask, "patient_id"].tolist()
                    )
                    subject_members[(group.group_id, col_name)] = members

        # Build group populations — use per-group summary when available
        groups = []
        contained_lists: list[dict[str, Any]] = []
        for gi, group in enumerate(pop_map.groups):
            group_summary = group_summaries.get(group.group_id, summary)
            # QA-D04-006 / QA-D09-005 (v0.0.30): slice multi-group frames to the
            # current group before extracting individual supportingEvidence so
            # len(group_df) == 1 holds for multi-group single-patient reports.
            if report_type == "individual" and "_group_id" in df.columns:
                group_df = df[df["_group_id"].astype(str) == group.group_id]
            else:
                group_df = df
            populations = []
            for col_name, pop in zip(self._population_columns(group.populations), group.populations, strict=True):
                if col_name in ("denominator_final", "numerator_final"):
                    continue
                # QA-20-002 (iteration 20): a missing count used to degrade to
                # 0 (`group_summary.get(col_name, 0)`), so a population that was
                # computed but never surfaced was published as empty. Fail
                # instead: an unpublished count is a translator/export defect,
                # not a zero.
                if col_name not in group_summary:
                    raise DQMError(
                        f"Population '{pop.population_code}' has no count in the "
                        f"summary (missing key '{col_name}'): refusing to publish "
                        "a zero that was never computed."
                    )
                count = group_summary[col_name]
                if isinstance(count, float):
                    count = int(count)
                population_report = {
                    "code": {
                        "coding": [{
                            "system": "http://terminology.hl7.org/CodeSystem/measure-population",
                            "code": pop.population_code,
                        }]
                    },
                    "count": count,
                }
                if pop.source_population_id:
                    population_report["id"] = pop.source_population_id
                    population_report["extension"] = [{
                        "url": "http://hl7.org/fhir/5.0/StructureDefinition/extension-MeasureReport.group.population.linkId",
                        "valueString": pop.source_population_id,
                    }]
                if report_type == "individual":
                    support = self._supporting_evidence_extensions(group_df, pop)
                    if support:
                        population_report.setdefault("extension", []).extend(support)
                if report_type == "subject-list":
                    members = subject_members.get((group.group_id, col_name))
                    if members:
                        list_id = f"sl-{gi}-{len(populations)}"
                        contained_lists.append({
                            "resourceType": "List",
                            "id": list_id,
                            "status": "current",
                            "mode": "working",
                            "entry": [
                                {"item": {"reference": f"Patient/{pid}"}}
                                for pid in members
                            ],
                        })
                        population_report["subjectResults"] = {
                            "reference": f"#{list_id}"
                        }
                populations.append(population_report)
            group_report: dict[str, Any] = {"population": populations}
            # QA-D04-002 (v0.0.29): FHIR R4 14.15.3 `MeasureReport.group.measureScore` — "the
            # measure score for this population group". The report used to publish ONE pooled
            # rate in a report-level DEQM extension, which is neither group's score on a
            # multi-group measure. A group's own score is computable from its own attributed
            # members, so it is published per group. A group with nobody in its (exclusion-
            # adjusted) denominator publishes NO score: 0.0 would be a fabricated rate for a
            # group that has no denominator, and its population counts already say so.
            if group_summary.get("denominator_final", 0) > 0:
                group_report["measureScore"] = {
                    "value": group_summary["performance_rate"],
                }
            if group.source_group_id:
                group_report["id"] = group.source_group_id
                group_report["extension"] = [{
                    "url": "http://hl7.org/fhir/5.0/StructureDefinition/extension-MeasureReport.group.linkId",
                    "valueString": group.source_group_id,
                }]
            stratifier_summaries = group_summary.get("stratifiers", [])
            if stratifier_summaries:
                group_report["stratifier"] = [
                    self._measure_report_stratifier(strat_summary, group)
                    for strat_summary in stratifier_summaries
                ]
            groups.append(group_report)

        report: dict[str, Any] = {
            "resourceType": "MeasureReport",
            "status": status,
            "type": report_type,
            "date": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "period": {"start": ps, "end": pe},
            "group": groups,
        }
        # QA-D09-003/QA-D09-005 (v0.0.29): FHIR R4 14.15 `MeasureReport.measure`
        # is 0..1 canonical(Measure) — "a reference to the Measure that was
        # calculated to produce this report". The CQL Library canonical is a
        # different resource type and was published here for every shipped
        # measure. When the Measure declares no `url` the element is OMITTED:
        # FHIR JSON has no element nulls (0..1 elements are absent, not null).
        if pop_map.measure_canonical:
            report["measure"] = pop_map.measure_canonical
        if report_type == "subject-list" and contained_lists:
            report["contained"] = contained_lists

        if report_type == "individual":
            report["meta"] = {
                "profile": [
                    "http://hl7.org/fhir/us/davinci-deqm/StructureDefinition/indv-measurereport-deqm"
                ]
            }
            patient_id = self._single_patient_id(df)
            if patient_id:
                report["subject"] = {"reference": f"Patient/{patient_id}"}
            report["text"] = self._individual_report_text(report, patient_id)

        if report_type == "summary":
            # QA-D09-006 (v0.0.29): a proportion whose denominator is empty has no
            # rate — publishing 0.0 claims "nobody met it", which is a different
            # statement from "there is nobody to meet it". The extension is
            # OMITTED rather than fabricated.
            if summary.get("performance_rate") is not None:
                report["extension"] = [{
                    "url": "http://hl7.org/fhir/us/davinci-deqm/StructureDefinition/performanceRate",
                    "valueDecimal": summary["performance_rate"],
                }]

        return report

    def _validate_individual_report_frame(self, df: pd.DataFrame) -> None:
        if "patient_id" not in df.columns:
            raise DQMError("Individual MeasureReport requires a patient_id column.")
        patient_ids = df["patient_id"].dropna().astype(str).unique()
        if len(patient_ids) != 1:
            raise DQMError(
                "Individual MeasureReport requires exactly one patient row; "
                f"found {len(patient_ids)} patients."
            )

    def _single_patient_id(self, df: pd.DataFrame) -> str | None:
        if "patient_id" not in df.columns:
            return None
        patient_ids = df["patient_id"].dropna().astype(str).unique()
        return patient_ids[0] if len(patient_ids) == 1 else None

    def _supporting_evidence_extensions(
        self, df: pd.DataFrame, pop: Any,
    ) -> list[dict[str, Any]]:
        if not pop.supporting_evidence or len(df) != 1:
            return []
        row = df.iloc[0]
        extensions: list[dict[str, Any]] = []
        for ev in pop.supporting_evidence:
            col_name = f"evidence_{self._col_name(ev.name)}"
            if col_name not in df.columns:
                continue
            extension_children: list[dict[str, Any]] = [
                {"url": "name", "valueCode": ev.name}
            ]
            if ev.description:
                extension_children.append({"url": "description", "valueString": ev.description})
            if ev.code:
                extension_children.append({"url": "code", "valueCodeableConcept": ev.code})
            extension_children.extend(self._supporting_evidence_value_extensions(row[col_name]))
            extensions.append({
                "url": "http://hl7.org/fhir/StructureDefinition/cqf-supportingEvidence",
                "extension": extension_children,
            })
        return extensions

    @staticmethod
    def _null_value_extension(url: str = "value") -> dict[str, Any]:
        return {
            "url": url,
            "extension": [
                {
                    "url": "http://hl7.org/fhir/StructureDefinition/data-absent-reason",
                    "valueCode": "unknown",
                },
                {
                    "url": "http://hl7.org/fhir/StructureDefinition/cqf-cqlType",
                    "valueString": "System.Any",
                },
            ],
        }

    def _supporting_evidence_value_extensions(self, value: Any) -> list[dict[str, Any]]:
        value = self._normalize_evidence_value(value)
        if self._is_null_like(value):
            return [self._null_value_extension("value")]
        if isinstance(value, (list, tuple, np.ndarray)):
            if len(value) == 0:
                return [{
                    "url": "value",
                    "extension": [
                        {
                            "url": "http://hl7.org/fhir/StructureDefinition/cqf-isEmptyList",
                            "valueBoolean": True,
                        },
                        {
                            "url": "http://hl7.org/fhir/StructureDefinition/cqf-cqlType",
                            "valueString": "List<System.Any>",
                        },
                    ],
                }]
            result: list[dict[str, Any]] = []
            for item in value:
                result.extend(self._supporting_evidence_value_extensions(item))
            return result
        return [self._supporting_evidence_single_value(value)]

    def _supporting_evidence_single_value(self, value: Any) -> dict[str, Any]:
        value = self._normalize_evidence_value(value)
        if self._is_null_like(value):
            return self._null_value_extension("value")
        if isinstance(value, bool):
            return {"url": "value", "valueBoolean": value}
        if isinstance(value, int) and not isinstance(value, bool):
            return {"url": "value", "valueInteger": value}
        if isinstance(value, float):
            return {"url": "value", "valueDecimal": value}
        if isinstance(value, dict):
            fhir_value = self._dict_to_fhir_value(value)
            if fhir_value:
                return {"url": "value", **fhir_value}
            return {
                "url": "value",
                "extension": [
                    self._tuple_field_extension(key, val)
                    for key, val in value.items()
                ],
            }
        return {"url": "value", "valueString": str(value)}

    def _dict_to_fhir_value(self, value: dict[str, Any]) -> dict[str, Any] | None:
        resource_type = value.get("resourceType")
        resource_id = value.get("id")
        if resource_type and resource_id:
            return {"valueReference": {"reference": f"{resource_type}/{resource_id}"}}
        if "reference" in value and isinstance(value["reference"], str):
            return {"valueReference": {"reference": value["reference"]}}
        if "coding" in value or ("text" in value and any(k in value for k in ("coding", "code"))):
            return {"valueCodeableConcept": value}
        if "system" in value and "code" in value:
            return {"valueCoding": value}
        if "value" in value and any(k in value for k in ("unit", "code", "system")):
            return {"valueQuantity": value}
        if "start" in value or "end" in value:
            return {"valuePeriod": value}
        return None

    def _tuple_field_extension(self, key: str, value: Any) -> dict[str, Any]:
        child = self._supporting_evidence_single_value(value)
        child["url"] = key if key else "field"
        return child

    def _normalize_evidence_value(self, value: Any) -> Any:
        if isinstance(value, np.generic):
            return value.item()
        if isinstance(value, dict) and "result" in value and "evidence" in value:
            return value.get("result")
        if isinstance(value, str):
            stripped = value.strip()
            if stripped.startswith(("{", "[")):
                try:
                    return self._normalize_evidence_value(json.loads(stripped))
                except json.JSONDecodeError:
                    return value
        return value

    def _is_null_like(self, value: Any) -> bool:
        return _cell_is_absent(value)

    def _individual_report_text(
        self, report: dict[str, Any], patient_id: str | None,
    ) -> dict[str, str]:
        subject = escape(patient_id or "unknown")
        parts = [f"Measure report for Patient/{subject}."]
        for group in report.get("group", []):
            for pop in group.get("population", []):
                code = pop.get("code", {}).get("coding", [{}])[0].get("code", "population")
                count = pop.get("count", 0)
                parts.append(f"{escape(code)}: {'met' if count else 'not met'}.")
        return {
            "status": "generated",
            "div": f"<div xmlns=\"http://www.w3.org/1999/xhtml\"><p>{' '.join(parts)}</p></div>",
        }

    def _measure_report_stratifier(
        self, stratifier_summary: dict[str, Any], group: GroupMap
    ) -> dict[str, Any]:
        """Convert an internal stratifier summary to FHIR MeasureReport shape."""
        stratifier: dict[str, Any] = {"stratum": []}
        if stratifier_summary.get("id"):
            stratifier["id"] = stratifier_summary["id"]
        if stratifier_summary.get("code_text"):
            stratifier["code"] = {"text": stratifier_summary["code_text"]}

        for stratum_summary in stratifier_summary.get("strata", []):
            stratum: dict[str, Any] = {
                "population": self._measure_report_stratum_populations(
                    stratum_summary.get("population", {}),
                    group,
                )
            }
            if "components" in stratum_summary:
                components = []
                for component in stratum_summary["components"]:
                    entry: dict[str, Any] = {}
                    if component.get("code_text"):
                        entry["code"] = {"text": component["code_text"]}
                    if _cell_is_absent(component.get("value")):
                        # QA-D09-004: an absent component value is not the string
                        # "null" — FHIR says so with `dataAbsentReason`, and the
                        # component's value[x] is 1..1 so a value must still carry
                        # the reason.
                        entry["extension"] = [self._data_absent_reason_extension()]
                        entry["value"] = {"text": _ABSENT_STRATUM_TEXT}
                    else:
                        entry["value"] = {"text": component.get("text", _ABSENT_STRATUM_TEXT)}
                    components.append(entry)
                stratum["component"] = components
            elif _cell_is_absent(stratum_summary.get("value")):
                # QA-D09-004: a null-valued stratum is the ABSENT stratum. FHIR R4
                # `stratum.value` is 0..1, so the element is omitted and the absence
                # is stated with `dataAbsentReason` — never a fabricated
                # `{"text": "null"}` value.
                stratum["extension"] = [self._data_absent_reason_extension()]
            else:
                stratum["value"] = {
                    "text": stratum_summary.get("text", _ABSENT_STRATUM_TEXT)
                }
            stratifier["stratum"].append(stratum)

        return stratifier

    @staticmethod
    def _data_absent_reason_extension() -> dict[str, Any]:
        """The FHIR ``dataAbsentReason`` extension for a valueless stratum."""
        return {
            "url": "http://hl7.org/fhir/StructureDefinition/dataAbsentReason",
            "valueCodeableConcept": {
                "coding": [{
                    "system": "http://terminology.hl7.org/CodeSystem/data-absent-reason",
                    "code": "unknown",
                }],
                "text": _ABSENT_STRATUM_TEXT,
            },
        }

    def _measure_report_stratum_populations(
        self, counts: dict[str, int], group: GroupMap
    ) -> list[dict[str, Any]]:
        """Build population count entries for a MeasureReport stratum (one per
        declared population, read by its own summary key)."""
        populations: list[dict[str, Any]] = []
        for col_name, pop in zip(self._population_columns(group.populations), group.populations, strict=True):
            populations.append({
                "code": {
                    "coding": [{
                        "system": "http://terminology.hl7.org/CodeSystem/measure-population",
                        "code": pop.population_code,
                    }]
                },
                "count": int(counts.get(self._population_summary_key(col_name), 0)),
            })
        return populations

    # ── Internal Helpers ───────────────────────────────────────────────

    def _load_measure(self, measure_bundle: str | Path | dict) -> dict:
        """Load a Measure JSON from path or dict."""
        if isinstance(measure_bundle, dict):
            return measure_bundle
        path = Path(measure_bundle)
        if not path.exists():
            raise FileNotFoundError(f"Measure file not found: {measure_bundle}")
        try:
            return json.loads(path.read_text())
        except json.JSONDecodeError as e:
            raise MeasureParseError(
                f"Invalid JSON in measure file '{measure_bundle}': {e}"
            ) from e

    def _resolve_artifacts(
        self,
        *,
        measure_bundle: str | Path | dict | None,
        cql_library_path: str | Path | dict | None,
        include_paths: list[str] | None,
        valueset_paths: list[str | Path] | None,
        artifact_resolver: ArtifactResolver | None,
        measure_ref: str | Path | dict | None,
    ) -> tuple[ArtifactResolver, Any, LibraryArtifact]:
        resolver: ArtifactResolver = artifact_resolver or create_artifact_resolver(
            "files",
            include_paths=include_paths,
            valueset_paths=valueset_paths,
        )
        resolved_measure_ref = measure_ref if measure_ref is not None else measure_bundle
        if resolved_measure_ref is None:
            raise ValueError("measure_bundle or measure_ref is required")
        measure_artifact = resolver.resolve_measure(resolved_measure_ref)
        library_artifact = resolver.resolve_library(
            cql_library_path,
            measure=measure_artifact.resource,
            measure_source_id=measure_artifact.source_id,
        )
        self._prime_resolved_includes(resolver, library_artifact.text)
        self._load_resolved_valuesets(resolver, library_artifact.text)
        return resolver, measure_artifact, library_artifact

    def _load_resolved_valuesets(
        self,
        artifact_resolver: ArtifactResolver,
        cql_text: str,
    ) -> None:
        if self.conn is None:
            return
        valuesets = artifact_resolver.resolve_valuesets_for_cql(cql_text)
        if not valuesets:
            return
        key_payload = [
            {
                "url": valueset.get("url"),
                "version": valueset.get("version"),
                "id": valueset.get("id"),
                "hash": hashlib.sha256(
                    json.dumps(valueset, sort_keys=True, default=str).encode()
                ).hexdigest(),
            }
            for valueset in valuesets
        ]
        key = hashlib.sha256(
            json.dumps(key_payload, sort_keys=True).encode("utf-8")
        ).hexdigest()
        if key in self._loaded_terminology_keys:
            return
        try:
            from fhir4ds.cql.loader import FHIRDataLoader
            FHIRDataLoader(self.conn, create_table=False).load_valuesets(valuesets)
        except Exception as exc:
            raise DQMError(f"Failed to load resolved ValueSets: {exc}") from exc
        self._loaded_terminology_keys.add(key)

    def _prime_resolved_includes(
        self,
        artifact_resolver: ArtifactResolver,
        cql_text: str,
        seen: set[str] | None = None,
    ) -> None:
        """Resolve transitive includes before cache-key fingerprinting."""
        seen = seen or set()
        for alias, version in _CQL_INCLUDE_RE.findall(cql_text):
            key = f"{alias}|{version}" if version else alias
            if key in seen:
                continue
            seen.add(key)
            artifact = artifact_resolver.resolve_include(alias, version=version or None)
            if artifact is not None:
                self._prime_resolved_includes(
                    artifact_resolver,
                    artifact.text,
                    seen,
                )

    def _compiled_measure_cache_key(
        self,
        *,
        measure_dict: dict,
        measure_source_id: str,
        library_artifact: LibraryArtifact,
        artifact_resolver: ArtifactResolver,
        parameters: dict,
        audit_mode: AuditMode,
        filter_to_ip: bool,
        patient_ids: list[str] | None,
        patient_scope: str,
        generate_narratives: bool,
        include_supporting_evidence: bool,
    ) -> str:
        """Hash static inputs that affect generated measure SQL or result shape."""
        payload = {
            "measure": measure_dict,
            "measure_source_id": measure_source_id,
            "library_source_id": library_artifact.source_id,
            "library_hash": library_artifact.content_hash,
            "artifact_fingerprint": artifact_resolver.fingerprint(),
            "parameters": parameters,
            "audit_mode": audit_mode.value,
            "filter_to_ip": filter_to_ip,
            "patient_scope": patient_scope,
            "patient_ids": patient_ids if patient_scope == "literal" else None,
            "generate_narratives": generate_narratives,
            "include_supporting_evidence": include_supporting_evidence,
            "audit_or_strategy": self._audit_or_strategy.value,
        }
        text = json.dumps(payload, sort_keys=True, default=str)
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def _evaluate_group(
        self,
        group: GroupMap,
        pop_map: PopulationMap,
        library_artifact: LibraryArtifact,
        artifact_resolver: ArtifactResolver,
        parameters: dict,
        patient_ids: list[str] | None,
        audit_mode: AuditMode,
        include_supporting_evidence: bool,
        parse_cql: Any,
        translator_cls: Any,
    ) -> pd.DataFrame:
        """Evaluate a single group from a FHIR Measure. Always returns DataFrame."""
        library = parse_cql(library_artifact.text)
        compiled_group = self._compile_group(
            group=group,
            pop_map=pop_map,
            library=library,
            library_artifact=library_artifact,
            artifact_resolver=artifact_resolver,
            parameters=parameters,
            patient_ids=patient_ids,
            patient_scope="literal",
            audit_mode=audit_mode,
            include_supporting_evidence=include_supporting_evidence,
            parse_cql=parse_cql,
            translator_cls=translator_cls,
            cache_key="literal",
            group_index=0,
        )
        try:
            return self._execute_compiled_group(compiled_group)
        except KeyboardInterrupt:
            raise
        except DQMError:
            raise
        except (duckdb.Error, ValueError, FileNotFoundError, RuntimeError,
                SyntaxError, TypeError) as e:
            raise DQMError(f"Evaluation failed for group '{group.group_id}': {e}") from e
        except Exception as e:
            # Import actual exception classes instead of string-matching type names
            from fhir4ds.cql.errors import ParseError, TranslationError
            if isinstance(e, (ParseError, TranslationError)):
                raise DQMError(f"Evaluation failed for group '{group.group_id}': {e}") from e
            raise
        finally:
            # Clear per-evaluation state to prevent memory accumulation
            self._clear_cql_variables()

    def _clear_cql_variables(self) -> None:
        """Clear CQL variable UDF state when the optional UDF module is loaded."""
        try:
            from fhir4ds.cql.duckdb.udf.variable import clear_variables
            clear_variables(self.conn)
        except ImportError:
            pass

    def _compile_group(
        self,
        group: GroupMap,
        pop_map: PopulationMap,
        library: Any,
        library_artifact: LibraryArtifact,
        artifact_resolver: ArtifactResolver,
        parameters: dict,
        patient_ids: list[str] | None,
        patient_scope: str,
        audit_mode: AuditMode,
        include_supporting_evidence: bool,
        parse_cql: Any,
        translator_cls: Any,
        cache_key: str,
        group_index: int,
    ) -> CompiledGroup:
        """Compile one FHIR Measure group to SQL."""
        translator = translator_cls(connection=self.conn)

        # Reuse cached registries to avoid ~1.5MB allocation per call
        if self._cached_fhir_schema is not None:
            translator.fhir_schema = self._cached_fhir_schema
        else:
            self._cached_fhir_schema = translator.fhir_schema

        if self._cached_profile_registry is not None:
            translator.profile_registry = self._cached_profile_registry
        else:
            self._cached_profile_registry = translator.profile_registry

        if audit_mode == AuditMode.FULL:
            translator.context.set_audit_mode(True)
            if self._audit_or_strategy == AuditOrStrategy.ALL:
                translator.context.set_audit_or_strategy("all")
        elif audit_mode == AuditMode.POPULATION:
            translator.context.set_audit_mode(True)
            translator.context.set_audit_expressions(False)
            if self._audit_or_strategy == AuditOrStrategy.ALL:
                translator.context.set_audit_or_strategy("all")

        del library_artifact
        translator.set_library_loader(
            self._make_library_loader(artifact_resolver, parse_cql)
        )

        # QA-D04-003 (v0.0.33): one column per DECLARED population, so two
        # populations with one code (CMS1017 / CMS871 declare
        # `measure-observation` twice) are both evaluated and both reported.
        output_columns = {
            column: p.cql_expression
            for column, p in zip(self._population_columns(group.populations), group.populations, strict=True)
        }
        membership_columns = set(output_columns)
        for strat_index, stratifier in enumerate(group.stratifiers):
            if stratifier.cql_expression:
                output_columns[self._stratifier_col(strat_index)] = stratifier.cql_expression
            for comp_index, component in enumerate(stratifier.components):
                output_columns[
                    self._stratifier_component_col(strat_index, comp_index)
                ] = component.cql_expression

        if audit_mode != AuditMode.NONE or include_supporting_evidence:
            for pop in group.populations:
                for ev in pop.supporting_evidence:
                    output_columns[f"evidence_{self._col_name(ev.name)}"] = ev.cql_expression

        try:
            sql = translator.translate_library_to_population_sql(
                library=library,
                output_columns=output_columns,
                parameters=parameters,
                patient_ids=patient_ids,
                patient_scope=patient_scope,
                membership_columns=membership_columns,
            )
        except (DQMError, KeyboardInterrupt):
            raise
        except (duckdb.Error, ValueError, FileNotFoundError, RuntimeError,
                SyntaxError, TypeError) as e:
            raise DQMError(f"Compilation failed for group '{group.group_id}': {e}") from e
        except Exception as e:
            # Import actual exception classes instead of string-matching type names
            from fhir4ds.cql.errors import ParseError, TranslationError
            if isinstance(e, (ParseError, TranslationError)):
                raise DQMError(f"Compilation failed for group '{group.group_id}': {e}") from e
            raise
        prepared_name = (
            None
            if patient_scope == "target_table"
            else (
                "fhir4ds_compiled_"
                f"{hashlib.sha256(f'{cache_key}:{group_index}'.encode()).hexdigest()[:24]}"
            )
        )
        return CompiledGroup(
            group=group,
            sql=sql,
            audit_mode=audit_mode,
            prepared_name=prepared_name,
            patient_scope=patient_scope,
        )

    def _execute_compiled_group(self, compiled_group: CompiledGroup) -> pd.DataFrame:
        """Execute one compiled group, preparing SQL on first use when possible."""
        # Audit-mode SQL generates deeply nested audit_and/audit_or expressions;
        # raise the limit to avoid DuckDB's default 1000-node cap.
        self.conn.execute("SET max_expression_depth TO 10000")
        df = self._execute_prepared_or_sql(compiled_group).df()

        # Full audit mode may produce Cartesian-product row explosion
        # (N^K rows per patient) because retrieve CTEs are LEFT JOINed
        # to capture per-resource evidence.  Deduplicate to one row per
        # patient by keeping the first occurrence — evidence items across
        # duplicate rows are identical per patient since the audit macros
        # (audit_and / audit_or) already merge evidence lists.
        if compiled_group.audit_mode == AuditMode.FULL and "patient_id" in df.columns:
            pre_dedup = len(df)
            df = df.drop_duplicates(subset=["patient_id"], keep="first")
            if len(df) < pre_dedup:
                logger.debug(
                    "Audit dedup: %d → %d rows (removed %d Cartesian duplicates)",
                    pre_dedup, len(df), pre_dedup - len(df),
                )
            df = df.reset_index(drop=True)
        return df

    def _execute_prepared_or_sql(self, compiled_group: CompiledGroup) -> Any:
        """Execute compiled SQL directly against the live table state.

        QA-D09-001 (v0.0.30): DuckDB ``PREPARE``/``EXECUTE`` bakes table
        zone-maps and string-length statistics from the tables at prepare time
        into the cached physical plan. Reusing a prepared statement across
        mutations to ``_fhir4ds_target_patients`` or ``resources`` silently
        drops newly inserted resource types and NUL-corrupts longer
        ``patient_id`` values (e.g. ``'p-zero'`` -> ``'p-z\\x00\\x00\\x00'``).
        The compiled SQL string itself remains cached in
        ``_compiled_measure_cache`` so CQL translation is still reused, while
        DuckDB plans against current table statistics on each execution.
        """
        return self.conn.execute(compiled_group.sql)

    def _populate_target_patient_table(self, patient_ids: list[str]) -> None:
        """Refresh the temporary patient-scope table used by compiled SQL."""
        self.conn.execute(
            f"CREATE TEMP TABLE IF NOT EXISTS {_TARGET_PATIENT_TABLE} "
            "(patient_id VARCHAR)"
        )
        self.conn.execute(f"DELETE FROM {_TARGET_PATIENT_TABLE}")
        if patient_ids:
            insert_rows(
                self.conn,
                _TARGET_PATIENT_TABLE,
                [(patient_id,) for patient_id in patient_ids],
            )

    def _prune_population_evidence(
        self, df: pd.DataFrame, pop_map: PopulationMap, group: GroupMap | None = None,
    ) -> pd.DataFrame:
        """Apply persona-based evidence pruning to population columns.

        For exclusion populations, evidence is only relevant when the patient
        IS excluded. For non-excluded patients the evidence is pruned to reduce
        noise in downstream narratives and exports.
        """
        if group is not None:
            groups = [group]
        elif "_group_id" in df.columns:
            frame_group_ids = {str(value) for value in df["_group_id"].dropna().unique()}
            known_group_ids = {candidate.group_id for candidate in pop_map.groups}
            groups = [candidate for candidate in pop_map.groups if candidate.group_id in frame_group_ids]
            unknown_group_ids = sorted(frame_group_ids - known_group_ids)
            if unknown_group_ids:
                # QA-20-004 (iteration 20): an undeclared group id used to skip
                # pruning with no signal, leaving evidence the doctrine calls
                # irrelevant in exports. Loud, but NOT fatal: cross-group
                # pruning is forbidden (it double-compacts and erases targets),
                # and a concatenated multi-measure frame legitimately carries
                # group ids a single PopulationMap does not declare — raising
                # would break that documented shape for a degradation that
                # preserves evidence rather than losing it.
                logger.warning(
                    "Evidence pruning skipped for group id(s) %s not declared by "
                    "the PopulationMap (declares %s); their evidence stays "
                    "un-pruned because pruning runs only against a declared "
                    "group.",
                    unknown_group_ids,
                    sorted(known_group_ids),
                )
            if len(groups) > 1:
                result = df.copy()
                for current_group in groups:
                    mask = result["_group_id"].astype(str) == current_group.group_id
                    if not mask.any():
                        continue
                    subset = self._prune_population_evidence(
                        result.loc[mask].copy(),
                        pop_map,
                        group=current_group,
                    )
                    for column in subset.columns:
                        result.loc[mask, column] = subset[column]
                return result
        else:
            groups = pop_map.groups

        for group in groups:
            def _population_mask(col_name: str) -> pd.Series:
                if col_name not in df.columns:
                    return pd.Series(False, index=df.index, dtype=bool)
                # QA-D04-001 / QA-D09-002 (v0.0.30): reuse _audit_cell_is_true
                # (the single truthiness authority) so nullable Boolean columns
                # containing SQL NULL (pd.NA) evaluate to False instead of
                # raising TypeError: boolean value of NA is ambiguous.
                return df[col_name].apply(_audit_cell_is_true).astype(bool)

            population_masks = self._population_masks(
                _population_mask, _declared_populations(pop_map, group)
            )

            for col_name, pop in zip(self._population_columns(group.populations), group.populations, strict=True):
                if col_name not in df.columns:
                    continue
                effective_mask = None
                if pop.audit_persona == AuditPersona.EXCLUSION:
                    available = set(df.columns)
                    if (
                        col_name == "denominator_exclusion"
                        and {"initial_population", "denominator"} <= available
                    ):
                        effective_mask = population_masks.get(col_name)
                    elif (
                        col_name == "denominator_exception"
                        and {"initial_population", "denominator", "numerator"} <= available
                    ):
                        effective_mask = population_masks.get(col_name)
                    elif (
                        col_name == "numerator_exclusion"
                        and {"initial_population", "denominator", "numerator"} <= available
                    ):
                        effective_mask = population_masks.get(col_name)
                    elif (
                        col_name == "measure_population_exclusion"
                        and {"initial_population", "measure_population"} <= available
                    ):
                        effective_mask = population_masks.get(col_name)

                # QA-017: when a patient is in denominator_exclusion, the
                # numerator criteria are not evaluated for that patient, so
                # any numerator evidence emitted by the audit SQL is the
                # denominator-criteria evidence leaking through. Prune it so
                # narratives do not mislead clinicians into thinking the
                # numerator was evaluated (causal-correctness per CMS eCQM
                # Logic and Implementation Guidance).
                numerator_excluded_mask: pd.Series | None = None
                if (
                    pop.audit_persona == AuditPersona.NUMERATOR
                    and col_name == "numerator"
                    and "denominator_exclusion" in df.columns
                ):
                    numerator_excluded_mask = population_masks.get(
                        "denominator_exclusion"
                    )

                def _prune(
                    cell,
                    idx,
                    persona=pop.audit_persona,
                    code=pop.population_code,
                    column=col_name,
                    mask=effective_mask,
                    excluded_mask=numerator_excluded_mask,
                ):
                    if not isinstance(cell, dict):
                        return cell
                    try:
                        # QA-017: short-circuit numerator cells for patients
                        # who are in denominator_exclusion. Their numerator
                        # criteria are not evaluated.
                        if (
                            persona == AuditPersona.NUMERATOR
                            and excluded_mask is not None
                            and bool(excluded_mask.loc[idx])
                        ):
                            return {
                                **cell,
                                "evidence": [],
                                "effective_result": False,
                            }
                        effective_result = (
                            bool(mask.loc[idx])
                            if persona == AuditPersona.EXCLUSION and mask is not None
                            else _audit_cell_is_true(cell.get("result", False))
                        )
                        if persona == AuditPersona.EXCLUSION and not effective_result:
                            pruned = []
                        else:
                            pruned = self._audit_engine.prune_evidence(
                                {column: cell}, code, persona
                            )
                        result = {**cell, "evidence": pruned}
                        if persona == AuditPersona.EXCLUSION:
                            result["effective_result"] = effective_result
                        return result
                    except Exception:
                        logger.warning(
                            "Evidence pruning failed for population %s — "
                            "returning original cell",
                            code, exc_info=True,
                        )
                        return cell

                df[col_name] = pd.Series(
                    (_prune(cell, idx) for idx, cell in df[col_name].items()),
                    index=df.index,
                )
        return df

    def _filter_to_initial_population(
        self, df: pd.DataFrame, audit_mode: AuditMode,
    ) -> pd.DataFrame:
        """Filter DataFrame to only rows that are in the initial population.

        QA-D04-003 (v0.0.29): this used ``astype(bool)`` (PRESENCE) while every count used
        ``_audit_cell_is_true`` (element truthiness for LIST()-encoded Boolean cells), so a
        ``['false']`` cell was kept here and excluded from every published count. One predicate
        for both: the filtered frame can no longer contain a patient outside the population.
        """
        ip_col = self._col_name("initial-population")
        if ip_col not in df.columns:
            return df
        mask = df[ip_col].apply(_audit_cell_is_true)
        return df[mask].reset_index(drop=True)

    def _add_narratives(self, df: pd.DataFrame, pop_map: PopulationMap,
                        audit_mode: AuditMode = AuditMode.FULL) -> pd.DataFrame:
        """Enrich audit struct columns with a ``narrative`` field in-place.

        Instead of adding separate ``*_narrative`` columns, this method updates
        each audit struct dict so it gains a ``narrative`` key.  The DataFrame
        schema is therefore unchanged — population columns remain as audit structs,
        just with an additional field.
        """
        for group in pop_map.groups:
            for col_name, pop in zip(self._population_columns(group.populations), group.populations, strict=True):
                if col_name not in df.columns:
                    continue

                def _enrich(val, pc=pop.population_code):
                    if not isinstance(val, dict):
                        return val
                    narrative = self._generate_narrative(val, pc, audit_mode)
                    return {**val, "narrative": narrative}

                df[col_name] = df[col_name].apply(_enrich)

        return df

    def _generate_narrative(self, val: Any, population_code: str,
                            audit_mode: AuditMode = AuditMode.FULL) -> list[str]:
        """Generate narrative for a single cell value."""
        # QA-018: evidence_captured must reflect whether the cell actually
        # has evidence, not just the audit mode. POPULATION mode does emit
        # evidence for direct-retrieve CTEs (resource rows); hardcoding
        # evidence_captured=False hid that evidence from narratives, producing
        # the misleading "evidence not captured in this audit mode" message
        # even when concrete resource evidence was present.
        if isinstance(val, dict):
            evidence = val.get("evidence", [])
            is_satisfied = _audit_cell_is_true(
                val.get("effective_result", val.get("result", False))
            )
            ev_dicts = [e if isinstance(e, dict) else {} for e in evidence]
            evidence_captured = bool(ev_dicts) or audit_mode == AuditMode.FULL
            return self._narrative.generate(population_code, ev_dicts, is_satisfied,
                                            evidence_captured=evidence_captured)
        evidence_captured = audit_mode == AuditMode.FULL
        return self._narrative.generate(population_code, [], _audit_cell_is_true(val),
                                        evidence_captured=evidence_captured)

    def _make_library_loader(self, artifact_resolver: ArtifactResolver, parse_cql: Any):
        """Create a library loader function for included CQL libraries.

        Raises DQMError if a library file is found but fails to parse,
        since silent fallback would produce incorrect measure results.
        """
        def loader(alias: str):
            artifact = artifact_resolver.resolve_include(alias)
            if artifact is None:
                return None
            try:
                return parse_cql(artifact.text)
            except (SyntaxError, ValueError, KeyError) as e:
                label = artifact.name or artifact.source_id
                raise DQMError(
                    f"Failed to parse included library '{label}': {e}"
                ) from e
            return None
        return loader

    @staticmethod
    def _col_name(population_code: str) -> str:
        """Convert population code to column name."""
        return population_code.replace("-", "_")

    @classmethod
    def _population_columns(cls, populations: Sequence[Any]) -> list[str]:
        """The output column of each declared population, in declaration order.

        The first population declared with a code keeps the code's column
        name; every later one with the same code gets ``<name>__<n>`` (n = its
        1-based occurrence). FHIR R4 ``Measure.group.population`` is 0..* with
        no code-uniqueness rule, and a dict keyed by code alone kept only the
        last declaration of CMS1017's two ``measure-observation`` populations
        (QA-D04-003). Callers zip this with ``group.populations``.
        """
        seen: dict[str, int] = {}
        columns: list[str] = []
        for pop in populations:
            base = cls._col_name(pop.population_code)
            seen[base] = seen.get(base, 0) + 1
            columns.append(base if seen[base] == 1 else f"{base}__{seen[base]}")
        return columns

    @staticmethod
    def _population_summary_key(column: str) -> str:
        """The summary/report key of a population column: the code, with the
        1-based occurrence appended for a repeated code (``measure-observation#2``)."""
        base, separator, occurrence = column.partition("__")
        code = base.replace("_", "-")
        return f"{code}#{occurrence}" if separator else code

    @staticmethod
    def _stratifier_col(index: int) -> str:
        """Generated output column name for a group stratifier."""
        return f"stratifier_{index + 1}"

    @staticmethod
    def _stratifier_component_col(stratifier_index: int, component_index: int) -> str:
        """Generated output column name for a composite stratifier component."""
        return f"stratifier_{stratifier_index + 1}_component_{component_index + 1}"


# ── Module-level helpers ───────────────────────────────────────────────


def _cell_is_absent(value: Any) -> bool:
    """Whether a DataFrame cell holds no value at all.

    Ask this instead of ``value is None``: a missing cell does not arrive as
    ``None`` on every engine. Under pandas 3 / duckdb 2.0 a string-valued
    column is inferred to the new ``str`` dtype, whose missing marker is
    ``float('nan')``, so an identity test never matched and the absent stratum
    both matched no patient and published a fabricated ``nan``/``'nan'`` value
    (v0.0.29 QA-D09-004 regression). ``pd.NA`` and ``NaT`` are the same class
    of answer. Absence is therefore a null TEST (``pd.isna``), never identity.

    Structured cells (dict/list/ndarray) are values even when empty, so they
    never answer absent — ``pd.isna`` on them is element-wise, not a scalar.
    A genuine ``False``/``0``/``''`` is a value, not an absence.
    """
    if value is None:
        return True
    if isinstance(value, (dict, list, tuple, set, np.ndarray)):
        return False
    try:
        missing = pd.isna(value)
    except (TypeError, ValueError):
        return False
    return bool(missing)


def _declared_populations(pop_map: Any, group: Any) -> Collection[str] | None:
    """The population columns ``group`` declares, or None when no single group is known.

    ``None`` keeps the conservative reading (an initial population is assumed declared).
    """
    if group is None:
        groups = list(getattr(pop_map, "groups", None) or [])
        if len(groups) != 1:
            return None
        group = groups[0]
    populations = getattr(group, "populations", None)
    if not populations:
        return None
    return {pop.population_code.replace("-", "_") for pop in populations}


def _audit_cell_is_true(value: Any) -> bool:
    """Population-cell truthiness (shared by summary masks and subject lists).

    Handles audit structs (dict with ``result``), LIST()-encoded raw-Boolean
    cells, ndarray-wrapped cells, and NaN/None. Extracted from the former
    nested ``_is_true`` in ``_summary_for_df`` so ``to_measure_report`` can
    build subject-list populations with identical semantics
    (QA-D9E-001, v0.0.26 D9 EXPLORER).
    """
    if isinstance(value, dict):
        value = value.get("result", False)
    if value is None:
        return False
    # Second code review (v0.0.30): a bare Boolean STRING is the same
    # Boolean result the list branches below already decode, with the LIST()
    # wrapper removed. The old fallback was bool('false') == True, so a
    # population cell holding 'false' counted the patient as a member.
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    if isinstance(value, np.ndarray):
        # QA-027 (iter 28): LIVE cells from LIST()-projected raw-Boolean
        # defines arrive as object-dtype ndarrays of 'true'/'false' strings
        # (pandas wraps the SQL list). Boolean / boolean-string elements
        # carry the Boolean RESULT — element truthiness, not presence.
        # Other ndarray content (audit struct arrays = resource evidence)
        # keeps size>0 presence.
        if value.size == 0:
            return False
        flat = value.reshape(-1).tolist()
        if all(isinstance(el, (bool, np.bool_)) for el in flat):
            return any(bool(el) for el in flat)
        if all(
            isinstance(el, str) and el.strip().lower() in ("true", "false")
            for el in flat
        ):
            return any(el.strip().lower() == "true" for el in flat)
        return True
    if isinstance(value, (list, tuple, set)):
        # QA-021 (iter 4): LIST()-encoded cells from raw Boolean CQL defines
        # carry the Boolean RESULT ([true]/[false]); presence-encoding is
        # only valid for resource-referencing populations.
        if value and all(isinstance(el, (bool, np.bool_)) for el in value):
            return any(bool(el) for el in value)
        # QA-027 (iter 28): boolean-STRING elements ('true'/'false') use
        # element truthiness; resource-reference strings keep presence.
        if value and all(
            isinstance(el, str) and el.strip().lower() in ("true", "false")
            for el in value
        ):
            return any(el.strip().lower() == "true" for el in value)
        return len(value) > 0
    try:
        missing = pd.isna(value)
        if isinstance(missing, (bool, np.bool_)) and missing:
            return False
    except (TypeError, ValueError):
        pass
    return bool(value)


def _to_date_str(val: Any) -> str:
    """Convert a date/datetime/string to ISO date string.

    Raises ValueError for types that cannot represent a valid date.
    """
    if isinstance(val, datetime):
        return val.strftime("%Y-%m-%d")
    if isinstance(val, date):
        return val.isoformat()
    if isinstance(val, str):
        return val
    raise ValueError(
        f"Cannot convert {type(val).__name__!r} to a date string. "
        "Expected str, datetime.date, or datetime.datetime."
    )
