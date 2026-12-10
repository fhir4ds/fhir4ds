"""FHIR Measure parser — extracts population maps from Measure JSON."""

from __future__ import annotations

import logging

from .errors import MeasureParseError
from .types import (
    AuditPersona,
    GroupMap,
    PopulationEntry,
    PopulationMap,
    StratifierComponent,
    StratifierEntry,
    SupportingEvidenceDef,
)

_logger = logging.getLogger(__name__)


class MeasureParser:
    """Parse a FHIR Measure resource into a PopulationMap."""

    #: FHIR R4 ``MeasurePopulationType`` — the COMPLETE value set, not a subset.
    #: QA-D04-001 (v0.0.29): ``measure-population``, ``measure-population-exclusion``,
    #: ``measure-observation`` (and the ``measure-population-observation`` spelling the
    #: cqfmeasures MeasureReports use for the same idea) were missing, so every CMS986 group
    #: (and CMS1017/CMS871) lost populations at parse: a report cannot carry a population the
    #: parser dropped. The persona decides how audit evidence is pruned — an exclusion excludes,
    #: a measure observation is evaluated over the measure population, so it is an inclusion.
    POPULATION_CODES = {
        "initial-population": AuditPersona.INCLUSION,
        "denominator": AuditPersona.INCLUSION,
        "denominator-exclusion": AuditPersona.EXCLUSION,
        "denominator-exception": AuditPersona.EXCLUSION,
        "numerator": AuditPersona.NUMERATOR,
        "numerator-exclusion": AuditPersona.EXCLUSION,
        "measure-population": AuditPersona.INCLUSION,
        "measure-population-exclusion": AuditPersona.EXCLUSION,
        "measure-observation": AuditPersona.INCLUSION,
        "measure-population-observation": AuditPersona.INCLUSION,
    }

    SUPPORTING_EVIDENCE_URL = (
        "http://hl7.org/fhir/StructureDefinition/cqf-supportingEvidenceDefinition"
    )

    def parse(self, measure: dict) -> PopulationMap:
        """Parse a FHIR Measure resource (or Bundle containing one) into a PopulationMap.

        Raises:
            MeasureParseError: If no group element found, required fields missing,
                or resourceType is not 'Measure', or input is None.
        """
        if measure is None:
            raise MeasureParseError("Cannot parse None as a Measure resource")
        if not isinstance(measure, dict):
            raise MeasureParseError(
                f"Expected a dict, got {type(measure).__name__}"
            )
        if measure.get("resourceType") == "Bundle":
            measure = self._extract_measure_from_bundle(measure)

        rt = measure.get("resourceType")
        if rt != "Measure":
            raise MeasureParseError(
                f"Expected resourceType 'Measure', got '{rt}'"
            )

        measure_id = measure.get("id", "unknown")
        cql_ref = self._extract_cql_library_ref(measure)
        # QA-D09-003 (v0.0.29): the Measure's own canonical is a different value
        # from the CQL Library canonical, and it is the one a MeasureReport
        # publishes in `measure`.
        measure_canonical = measure.get("url")
        groups_json = measure.get("group", [])
        if not groups_json:
            raise MeasureParseError(f"Measure '{measure_id}' has no group element")
        if not isinstance(groups_json, list):
            raise MeasureParseError(
                f"Measure '{measure_id}' group must be a list, got "
                f"{type(groups_json).__name__}"
            )

        groups = [self._parse_group(g, i) for i, g in enumerate(groups_json)]
        return PopulationMap(
            measure_id=measure_id,
            cql_library_ref=cql_ref,
            groups=groups,
            measure_canonical=measure_canonical,
        )

    def _extract_measure_from_bundle(self, bundle: dict) -> dict:
        """Extract the first Measure resource from a FHIR Bundle."""
        for entry in bundle.get("entry", []):
            resource = entry.get("resource", {})
            if resource.get("resourceType") == "Measure":
                return resource
        raise MeasureParseError("No Measure resource found in Bundle")

    def _extract_cql_library_ref(self, measure: dict) -> str | None:
        """Extract the CQL library canonical URL from relatedArtifact or library."""
        for artifact in measure.get("relatedArtifact", []):
            if (
                artifact.get("type") == "depends-on"
                and "Library" in artifact.get("resource", "")
            ):
                return artifact["resource"]
        libraries = measure.get("library", [])
        if libraries:
            return libraries[0]
        _logger.warning("No CQL library reference found in Measure '%s'", measure.get("id", "unknown"))
        return None

    POPULATION_BASIS_URL = "http://hl7.org/fhir/us/cqfmeasures/StructureDefinition/cqfm-populationBasis"

    def _extract_population_basis(self, group: dict) -> str:
        """Extract populationBasis from group extensions, defaulting to 'boolean'."""
        for ext in group.get("extension", []):
            url = ext.get("url", "")
            if url == self.POPULATION_BASIS_URL:
                return ext.get("valueCode", "boolean")
        return "boolean"

    def _parse_group(self, group: dict, index: int) -> GroupMap:
        """Parse a single group element from a Measure."""
        source_group_id = group.get("id")
        group_id = source_group_id or f"group-{index}"
        pop_basis = self._extract_population_basis(group)
        populations = [
            entry
            for pop in group.get("population", [])
            if isinstance(pop, dict) and (entry := self._parse_population(pop, group_id)) is not None
        ]
        stratifiers = [
            entry
            for i, stratifier in enumerate(group.get("stratifier", []))
            if isinstance(stratifier, dict)
            and (entry := self._parse_stratifier(stratifier, group_id, i)) is not None
        ]
        return GroupMap(
            group_id=group_id,
            population_basis=pop_basis,
            source_group_id=source_group_id,
            populations=populations,
            stratifiers=stratifiers,
        )

    def _parse_population(
        self, pop: dict, group_id: str
    ) -> PopulationEntry | None:
        """Parse a single population element.

        Raises:
            MeasureParseError: when the population's code is missing or is not a FHIR
                ``MeasurePopulationType`` code. QA-D04-001 (v0.0.29): this used to be a
                WARNING that dropped the population, so a measure declaring an unsupported
                code produced a report that silently omitted one of its own populations.
        """
        declared = self._population_codes(pop)
        code = next((item for item in declared if item in self.POPULATION_CODES), None)
        if code is None:
            raise MeasureParseError(
                f"Population in group '{group_id}' declares no FHIR MeasurePopulationType "
                f"code (Measure.group.population.code is 1..1): {declared or pop.get('code')!r} "
                f"is not one of {sorted(self.POPULATION_CODES)}. Refusing to drop a population "
                "the measure declares: a report missing it misstates the measure."
            )

        cql_expr = self._extract_cql_expression(pop)
        if not cql_expr:
            _logger.warning(
                "Dropping population '%s' in group '%s': empty CQL expression",
                code, group_id,
            )
            return None

        evidence = self._extract_supporting_evidence(pop)

        return PopulationEntry(
            population_code=code,
            group_id=group_id,
            cql_expression=cql_expr,
            audit_persona=self.POPULATION_CODES[code],
            source_population_id=pop.get("id"),
            supporting_evidence=evidence,
        )

    def _population_codes(self, pop: dict) -> list[str]:
        """Every code declared by a population's ``code.coding``, in order."""
        code_obj = pop.get("code", {})
        if not isinstance(code_obj, dict):
            return []
        return [
            coding["code"]
            for coding in code_obj.get("coding", [])
            if isinstance(coding, dict) and isinstance(coding.get("code"), str)
        ]

    def _extract_population_code(self, pop: dict) -> str | None:
        """The first declared code that is a FHIR ``MeasurePopulationType`` code."""
        return next(
            (code for code in self._population_codes(pop) if code in self.POPULATION_CODES),
            None,
        )

    def _extract_cql_expression(self, pop: dict) -> str:
        """Extract the CQL expression name from criteria."""
        criteria = pop.get("criteria", {})
        return criteria.get("expression", "")

    def _parse_stratifier(
        self, stratifier: dict, group_id: str, index: int
    ) -> StratifierEntry | None:
        """Parse a Measure stratifier or composite stratifier."""
        stratifier_id = stratifier.get("id") or f"stratifier-{index + 1}"
        code_text = self._extract_code_text(stratifier.get("code", {}))
        cql_expr = self._extract_cql_expression(stratifier) or None

        components: list[StratifierComponent] = []
        for comp_index, component in enumerate(stratifier.get("component", [])):
            if not isinstance(component, dict):
                continue
            comp_expr = self._extract_cql_expression(component)
            if not comp_expr:
                _logger.warning(
                    "Dropping stratifier component %d in group '%s': empty CQL expression",
                    comp_index + 1,
                    group_id,
                )
                continue
            components.append(
                StratifierComponent(
                    component_id=component.get("id") or f"{stratifier_id}-component-{comp_index + 1}",
                    code_text=self._extract_code_text(component.get("code", {})),
                    cql_expression=comp_expr,
                )
            )

        if cql_expr is None and not components:
            _logger.warning(
                "Dropping stratifier '%s' in group '%s': empty CQL expression",
                stratifier_id,
                group_id,
            )
            return None

        return StratifierEntry(
            stratifier_id=stratifier_id,
            code_text=code_text,
            cql_expression=cql_expr,
            components=components,
        )

    def _extract_code_text(self, code_obj: dict) -> str | None:
        """Extract display text from a FHIR CodeableConcept-like code object."""
        if not isinstance(code_obj, dict):
            return None
        if code_obj.get("text"):
            return code_obj["text"]
        for coding in code_obj.get("coding", []):
            if not isinstance(coding, dict):
                continue
            if coding.get("display"):
                return coding["display"]
            if coding.get("code"):
                return coding["code"]
        return None

    def _extract_supporting_evidence(self, pop: dict) -> list[SupportingEvidenceDef]:
        """Extract cqf-supportingEvidenceDefinition extensions."""
        evidence: list[SupportingEvidenceDef] = []
        for ext in pop.get("extension", []):
            if ext.get("url") != self.SUPPORTING_EVIDENCE_URL:
                continue
            # The extension value is a DataRequirement with a cqfExpression extension
            value = ext.get("valueDataRequirement", ext.get("valueExpression", {}))
            if isinstance(value, dict):
                expr = value.get("expression", "")
                name = value.get("name", expr)
                description = value.get("description")
                code = self._extract_expression_code(value)
                if not expr:
                    # Try nested extension for cqfExpression
                    _CQF_EXPRESSION_URL = "http://hl7.org/fhir/StructureDefinition/cqf-expression"
                    for sub_ext in value.get("extension", []):
                        if sub_ext.get("url") == _CQF_EXPRESSION_URL:
                            val_expr = sub_ext.get("valueExpression", {})
                            expr = val_expr.get("expression", "")
                            name = val_expr.get("name", expr)
                            description = val_expr.get("description")
                            code = self._extract_expression_code(val_expr)
                            break
                if expr:
                    evidence.append(
                        SupportingEvidenceDef(
                            name=name,
                            cql_expression=expr,
                            description=description,
                            code=code,
                        )
                    )
        return evidence

    def _extract_expression_code(self, expression: dict) -> dict | None:
        """Extract optional expression-coding metadata as a CodeableConcept."""
        if not isinstance(expression, dict):
            return None
        for ext in expression.get("extension", []):
            if ext.get("url") != "http://hl7.org/fhir/StructureDefinition/expression-coding":
                continue
            if isinstance(ext.get("valueCodeableConcept"), dict):
                return ext["valueCodeableConcept"]
            if isinstance(ext.get("valueCoding"), dict):
                return {"coding": [ext["valueCoding"]]}
        return None
