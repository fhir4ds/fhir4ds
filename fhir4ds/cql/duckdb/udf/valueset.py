"""
CQL Valueset Code Extraction UDF

Extraction-based approach: UDF extracts codes, SQL does JOIN.
This avoids O(n*m) subquery execution.

Thread-safe design: No global state, pure functions.
"""

from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING, Any, Callable, Dict, FrozenSet, List, Set, Tuple

import orjson

from .system_resolver import SystemResolver

if TYPE_CHECKING:
    import duckdb

_logger = logging.getLogger(__name__)

# Module-level normalize helper for hot-path usage
_normalize_system = SystemResolver.normalize

_PROFILE_URL_MARKER = "/StructureDefinition/"
_PROFILE_PREFIXES = ("qicore", "uscore")

# QICore extension property -> extension URL mapping.
# Loaded as module-level constant for visibility and ease of maintenance.
# To add mappings for new profiles, extend this dict.
QICORE_EXTENSION_PROPS: dict[str, str] = {
    "notDoneReason": "http://hl7.org/fhir/us/qicore/StructureDefinition/qicore-notDoneReason",
    "doNotPerformReason": "http://hl7.org/fhir/us/qicore/StructureDefinition/qicore-doNotPerformReason",
    "reasonRefused": "http://hl7.org/fhir/us/qicore/StructureDefinition/qicore-doNotPerformReason",
}
_PROFILE_STATUS_SUFFIXES = ("notrequested", "notdone", "cancelled", "rejected")

# Canonical FHIR resource names used when deriving base resource types from
# StructureDefinition URLs. A few QI Core profiles reference resource types not
# present in the generated FHIR metadata we ship today, so they are included
# here explicitly instead of encoding profile-specific URL mappings.
_SUPPORTED_PROFILE_RESOURCE_TYPES = (
    "AllergyIntolerance",
    "Bundle",
    "CarePlan",
    "Communication",
    "CommunicationRequest",
    "Composition",
    "Condition",
    "DeviceRequest",
    "DiagnosticReport",
    "DocumentReference",
    "Encounter",
    "Immunization",
    "Location",
    "Medication",
    "MedicationAdministration",
    "MedicationRequest",
    "Observation",
    "OperationOutcome",
    "Organization",
    "Patient",
    "Practitioner",
    "Procedure",
    "ServiceRequest",
    "Specimen",
    "Task",
)

# These profile slugs identify observation-oriented or virtual profiles whose
# base resource type is not spelled out directly in the final slug token.
_PROFILE_RESOURCE_ALIASES = {
    "bmi": "Observation",
    "bloodpressure": "Observation",
    "bodyheight": "Observation",
    "bodytemperature": "Observation",
    "bodyweight": "Observation",
    "heartrate": "Observation",
    "laboratoryresultobservation": "Observation",
    "pulseoximetry": "Observation",
    "respiratoryrate": "Observation",
    "simpleobservation": "Observation",
    "smokingstatus": "Observation",
}


def _normalize_profile_token(value: str) -> str:
    """Normalize a profile slug for structural matching."""
    return re.sub(r"[^a-z0-9]", "", value.lower())


_NORMALIZED_RESOURCE_TYPES = {
    _normalize_profile_token(resource_type): resource_type
    for resource_type in _SUPPORTED_PROFILE_RESOURCE_TYPES
}


def _canonicalize_profile_url(profile_url: str) -> str:
    """Strip canonical version markers and trailing separators from a profile URL."""
    return profile_url.split("|", 1)[0].rstrip("/")


def _strip_profile_namespace(profile_slug: str) -> str:
    """Remove common profile namespace prefixes before base-type resolution."""
    for prefix in _PROFILE_PREFIXES:
        if profile_slug.startswith(prefix):
            return profile_slug[len(prefix):]
    return profile_slug


def _resolve_profile_slug(profile_slug: str) -> str | None:
    """Resolve a normalized profile slug to a FHIR base resource type."""
    resource_type = _NORMALIZED_RESOURCE_TYPES.get(profile_slug)
    if resource_type is not None:
        return resource_type

    resource_type = _PROFILE_RESOURCE_ALIASES.get(profile_slug)
    if resource_type is not None:
        return resource_type

    for suffix in _PROFILE_STATUS_SUFFIXES:
        if not profile_slug.endswith(suffix):
            continue

        stem = profile_slug[:-len(suffix)]
        if suffix == "notrequested":
            request_slug = f"{stem}request"
            resource_type = _NORMALIZED_RESOURCE_TYPES.get(request_slug)
            if resource_type is not None:
                return resource_type

        resource_type = _NORMALIZED_RESOURCE_TYPES.get(stem)
        if resource_type is not None:
            return resource_type

        resource_type = _PROFILE_RESOURCE_ALIASES.get(stem)
        if resource_type is not None:
            return resource_type

    best_match = None
    best_match_len = 0
    for normalized_name, resource_type in _NORMALIZED_RESOURCE_TYPES.items():
        if profile_slug.startswith(normalized_name) and len(normalized_name) > best_match_len:
            best_match = resource_type
            best_match_len = len(normalized_name)

    return best_match


def extractCodes(resource: str | None, path: str) -> List[Tuple[str, str]]:
    """
    Extract all (system, code) pairs from a resource at the given path.

    Returns a list of tuples: [(system, code), ...]
    Returns empty list if no codes found.

    This is used with SQL JOIN for valueset membership:
        SELECT p.id
        FROM patients p
        JOIN valueset_codes v
          ON v.system = extractCodes(p.resource, 'code.coding')[1]
         AND v.code = extractCodes(p.resource, 'code.coding')[2]
        WHERE v.valueset_url = 'http://...'
    """
    if not resource or not path:
        return []

    try:
        data = orjson.loads(resource)

        # Navigate to the code field
        codes = _extractAllCodes(data, path)
        return codes

    except (orjson.JSONDecodeError, TypeError) as e:
        _logger.warning("UDF extractCodes failed: %s", e)
        return []


def _extract_codes_from_element(element: dict) -> List[Tuple[str, str]]:
    """Extract (system, code) pairs from a CodeableConcept or Coding element."""
    codes = []
    if 'coding' in element:
        for coding in element.get('coding', []):
            if isinstance(coding, dict):
                system = coding.get('system', '')
                code = coding.get('code', '')
                if code:
                    codes.append((system, code))
    elif 'codes' in element and isinstance(element.get('codes'), list):
        # CQL Concept JSON shape (ToConcept output): { codes: [ { system,
        # code, ... }, ... ] } — Concept ~ Code/Concept equivalence lowers
        # through coding_matches with the Concept value as the element
        # (CMS156 medication strength matching).
        for code_obj in element['codes']:
            if isinstance(code_obj, dict) and code_obj.get('code'):
                codes.append((code_obj.get('system', ''), code_obj.get('code', '')))
    elif 'system' in element and 'code' in element:
        codes.append((element.get('system', ''), element.get('code', '')))
    return codes


def _extractAllCodes(data: dict, path: str) -> List[Tuple[str, str]]:
    """
    Extract all (system, code) pairs from a FHIR element.

    Handles:
    - CodeableConcept: { coding: [{ system, code }, ...] }
    - Coding: { system, code }
    - List of either
    - FHIR choice types: e.g. 'code' resolves to 'codeCodeableConcept', 'codeCoding'
    - QICore extension properties: e.g. 'notDoneReason' resolves to extension value
    - FHIRPath extension paths: e.g. 'extension.where(url=''...'').valueCodeableConcept'
    """
    # FHIR choice type suffixes for terminology-bearing types
    _CHOICE_SUFFIXES = ("CodeableConcept", "Coding")

    # Handle complex FHIRPath paths (e.g., "extension.where(url='...').valueCodeableConcept"
    # or "diagnosis.where(...).diagnosisCodeableConcept")
    if ".where(" in path:
        try:
            from fhir4ds.fhirpath import evaluate as fp_evaluate
            results = fp_evaluate(data, path)
            if not results:
                return []
            # Extract codes from the FHIRPath result
            codes = []
            for item in results:
                if isinstance(item, dict):
                    codes.extend(_extract_codes_from_element(item))
            return codes
        except (ImportError, ValueError, AttributeError, TypeError) as e:
            _logger.warning("_extractAllCodes FHIRPath evaluation failed: %s", e)
            return []

    # Navigate path
    current = data
    parent: dict | None = None
    for part in path.split('.'):
        if isinstance(current, dict):
            parent = current
            value = current.get(part)
            if value is None:
                # Try FHIR choice type resolution (e.g., 'code' → 'codeCodeableConcept')
                for suffix in _CHOICE_SUFFIXES:
                    value = current.get(part + suffix)
                    if value is not None:
                        break
            if value is None:
                # Try QICore extension resolution
                ext_url = QICORE_EXTENSION_PROPS.get(part)
                if ext_url:
                    value = _resolve_extension_value(current, ext_url)
            current = value
        elif isinstance(current, list) and len(current) > 0:
            current = current[0].get(part) if isinstance(current[0], dict) else None
        else:
            return []

        if current is None:
            return []

    # If the value is a JSON-encoded string (e.g. from tuple fhirpath_text serialization),
    # parse it back into a dict/list so CodeableConcept extraction works.
    plain_string_code = None
    if isinstance(current, str):
        stripped = current.strip()
        if stripped.startswith('{') or stripped.startswith('['):
            try:
                current = orjson.loads(stripped)
            except (orjson.JSONDecodeError, ValueError) as e:
                _logger.warning("_extractAllCodes JSON parse failed: %s", e)
        else:
            # Plain-string code element (QA-D6-001): the path resolved to a
            # bare code string. Native extractCodes treats it as the code
            # itself, paired with the sibling 'system' key of the containing
            # element when present. Keep the Python fallback in lockstep.
            plain_string_code = stripped

    if plain_string_code is not None:
        system = parent.get('system', '') if isinstance(parent, dict) else ''
        return [(system, plain_string_code)]

    codes = []

    # Handle CodeableConcept with coding array
    if isinstance(current, dict):
        if 'coding' in current:
            for coding in current.get('coding', []):
                if isinstance(coding, dict):
                    system = coding.get('system', '')
                    code = coding.get('code', '')
                    if code:
                        codes.append((system, code))
        elif 'system' in current and 'code' in current:
            # Direct Coding
            codes.append((current.get('system', ''), current.get('code', '')))

    elif isinstance(current, list):
        for item in current:
            # Parse JSON-encoded strings within lists (e.g. from tuple
            # serialization where a CodeableConcept was wrapped in a list).
            if isinstance(item, str):
                stripped = item.strip()
                if stripped.startswith('{') or stripped.startswith('['):
                    try:
                        item = orjson.loads(stripped)
                    except (orjson.JSONDecodeError, ValueError) as e:
                        _logger.warning("_extractAllCodes list item JSON parse failed: %s", e)
                        continue
            if isinstance(item, dict):
                if 'coding' in item:
                    for coding in item.get('coding', []):
                        if isinstance(coding, dict):
                            system = coding.get('system', '')
                            code = coding.get('code', '')
                            if code:
                                codes.append((system, code))
                elif 'system' in item and 'code' in item:
                    codes.append((item.get('system', ''), item.get('code', '')))

    return codes


def _resolve_extension_value(data: dict, extension_url: str):
    """
    Resolve a QICore extension property from a FHIR resource's extension array.

    Searches for an extension with the given URL and returns its value
    (trying valueCodeableConcept, valueCoding, and valueCode).
    """
    extensions = data.get('extension', [])
    if not isinstance(extensions, list):
        return None
    for ext in extensions:
        if isinstance(ext, dict) and ext.get('url') == extension_url:
            for value_key in ('valueCodeableConcept', 'valueCoding', 'valueCode'):
                val = ext.get(value_key)
                if val is not None:
                    return val
    return None


def extractFirstCode(resource: str | None, path: str) -> str | None:
    """
    Extract the first code as a JSON string for simple valueset checks.

    Returns: '{"system": "...", "code": "..."}' or NULL
    """
    codes = extractCodes(resource, path)
    if codes:
        return json.dumps({"system": codes[0][0], "code": codes[0][1]})
    return None


def extractFirstCodeSystem(resource: str | None, path: str) -> str | None:
    """Extract the first code's system from a resource at the given path."""
    codes = extractCodes(resource, path)
    if codes:
        return codes[0][0] or None
    return None


def extractFirstCodeValue(resource: str | None, path: str) -> str | None:
    """Extract the first code's value from a resource at the given path."""
    codes = extractCodes(resource, path)
    if codes:
        return codes[0][1] or None
    return None


def extractCodesSql(resource: str | None, path: str) -> List[str]:
    """SQL-facing extractCodes wrapper matching the native extension shape."""
    return [f"{system}|{code}" for system, code in extractCodes(resource, path)]


def extractFirstCodeSql(resource: str | None, path: str) -> str | None:
    """SQL-facing extractFirstCode wrapper matching the native extension shape."""
    codes = extractCodes(resource, path)
    if codes:
        return f"{codes[0][0]}|{codes[0][1]}"
    return None


_CODE_SYSTEM_ALIASES = {
    "QICoreCommon.SNOMEDCT": "http://snomed.info/sct",
    "SNOMEDCT": "http://snomed.info/sct",
    "LOINC": "http://loinc.org",
}


def _extract_codes_for_match(data, path: str) -> List[Tuple[str, str]]:
    """Extract codes from a full resource or directly supplied code element."""
    codes = _extractAllCodes(data, path)
    if codes:
        return codes

    if path == "code":
        if isinstance(data, dict):
            return _extract_codes_from_element(data)
        if isinstance(data, list):
            extracted: List[Tuple[str, str]] = []
            for item in data:
                if isinstance(item, dict):
                    extracted.extend(_extract_codes_from_element(item))
            return extracted
    return []


def codingMatches(resource: str | None, path: str, system: str, code: str) -> bool | None:
    """Return true when a Coding/CodeableConcept at path has system and code."""
    if not resource or not path or not code:
        return None

    try:
        data = orjson.loads(resource)
    except (orjson.JSONDecodeError, TypeError, ValueError):
        return None

    expected_system = _normalize_system(_CODE_SYSTEM_ALIASES.get(system, system))
    for actual_system, actual_code in _extract_codes_for_match(data, path):
        if actual_code != code:
            continue
        normalized_actual = _normalize_system(actual_system)
        if normalized_actual == expected_system or actual_system == system:
            return True
    return False


def _extract_coding_dicts_for_match(data, path: str) -> list:
    """Extract full Coding dicts (code/system/version/display) from a value.

    Mirrors the traversal contract of ``_extract_codes_for_match``: `data`
    is the JSON value at a resource path (or the CodeableConcept/Coding
    element itself when path == "code" does not navigate).
    """
    element = None
    if isinstance(data, dict):
        node = data
        navigated = True
        for seg in (path or "").split("."):
            if seg and isinstance(node, dict) and seg in node:
                node = node[seg]
            else:
                navigated = False
                break
        if navigated:
            element = node
    if element is None:
        element = data

    def _from_element(el):
        if isinstance(el.get("coding"), list):
            return [c for c in el["coding"] if isinstance(c, dict)]
        if el.get("code") is not None:
            return [el]
        return []

    if isinstance(element, list):
        out: list = []
        for item in element:
            if isinstance(item, dict):
                out.extend(_from_element(item))
        return out
    if isinstance(element, dict):
        return _from_element(element)
    return []


def codingMatchesExact(
    resource: str | None, path: str, system: str, code: str,
    display: str | None, version: str | None,
) -> bool | None:
    """CQL 1.5 Equal (Code) against a dynamically retrieved code value.

    Equal on codes considers code, system, version, and display (Authors
    Guide: `=` on codes is an exact match including version and display,
    unlike `~` which ignores them). `display`/`version` of None mean the
    literal has no value for that element, so it is not constrained.
    Returns None when the retrieved value is null (Equal null semantics).
    """
    if resource is None:
        return None
    if not path or not code:
        return None
    try:
        data = orjson.loads(resource)
    except (orjson.JSONDecodeError, TypeError, ValueError):
        return None
    expected_system = _normalize_system(_CODE_SYSTEM_ALIASES.get(system, system))
    for coding in _extract_coding_dicts_for_match(data, path):
        if coding.get("code") != code:
            continue
        actual_system = coding.get("system") or ""
        normalized = _normalize_system(actual_system)
        if not (normalized == expected_system or actual_system == system):
            continue
        # Exact match: an element absent from the literal (null) must be
        # absent from the coding as well; a value on either side alone is
        # not an exact match.
        if display != coding.get("display"):
            continue
        if version != coding.get("version"):
            continue
        return True
    return False


def resolveProfileUrl(profile_url: str | None) -> str | None:
    """
    Resolve a profile URL to its FHIR base resource type.

    Args:
        profile_url: The profile URL from meta.profile

    Returns:
        The FHIR resource type name, or None if not recognized.
    """
    if not profile_url:
        return None

    canonical_url = _canonicalize_profile_url(profile_url)
    if _PROFILE_URL_MARKER not in canonical_url:
        return None

    profile_slug = _normalize_profile_token(
        canonical_url.rsplit(_PROFILE_URL_MARKER, 1)[1]
    )
    profile_slug = _strip_profile_namespace(profile_slug)
    if not profile_slug:
        return None

    return _resolve_profile_slug(profile_slug)


_NOT_DONE_VS_EXT = "http://hl7.org/fhir/us/qicore/StructureDefinition/qicore-notDoneValueSet"


def _check_not_done_valueset(resource: str, path: str, valueset_url: str) -> bool | None:
    """Check if a qicore-notDoneValueSet extension matches the target valueset URL.

    QICore negation profiles (e.g. MedicationNotRequested with doNotPerform=true)
    express the intended terminology via a ``qicore-notDoneValueSet`` extension on
    the relevant element (typically ``medicationCodeableConcept``).  When the
    element has no ``coding`` but carries this extension, the resource should be
    considered a match if the extension's ``valueCanonical`` resolves to the
    target valueset URL.

    Args:
        resource: JSON string of the FHIR resource.
        path: The FHIRPath to the terminology element (e.g. 'medicationCodeableConcept').
        valueset_url: The target valueset URL to match against.

    Returns:
        True if the extension matches, False otherwise.
    """
    try:
        data = orjson.loads(resource)
    except (orjson.JSONDecodeError, TypeError):
        return None

    # Navigate to the element at the given path
    current = data
    for part in path.split('.'):
        if isinstance(current, dict):
            value = current.get(part)
            if value is None:
                # Try choice type resolution
                for suffix in ("CodeableConcept", "Coding"):
                    value = current.get(part + suffix)
                    if value is not None:
                        break
            current = value
        elif isinstance(current, list) and current:
            current = current[0].get(part) if isinstance(current[0], dict) else None
        else:
            return False

        if current is None:
            return False

    if not isinstance(current, dict):
        return False

    # Check for the notDoneValueSet extension
    for ext in current.get('extension', []):
        if isinstance(ext, dict) and ext.get('url') == _NOT_DONE_VS_EXT:
            ext_url = ext.get('valueCanonical', '')
            if ext_url:
                # Strip version suffix for comparison
                canonical_ext = ext_url.split('|', 1)[0].rstrip('/')
                canonical_target = valueset_url.split('|', 1)[0].rstrip('/')
                if canonical_ext == canonical_target:
                    return True
    return False


def createValuesetMembershipUdf(
    valueset_codes_cache: Dict[str, Set[str]]
) -> Callable[[str | None, str, str], bool]:
    """
    Create a valueset membership check function with a pre-loaded codes cache.

    This factory function creates a closure that captures the valueset codes cache,
    allowing the UDF to check membership without global state.

    Args:
        valueset_codes_cache: Dict mapping valueset URLs to sets of codes

    Returns:
        A function suitable for registration as a DuckDB UDF

    Usage:
        # After loading valuesets into the cache
        cache = {"http://example.org/ValueSet/Diabetes": {"44054006", "73211009"}}
        udf_func = createValuesetMembershipUdf(cache)
        con.create_function("fhirpath_in_valueset", udf_func)
        con.create_function("in_valueset", udf_func)  # Alias with snake_case

    The cache accepts both documented entry shapes: bare string codes
    (treated as system-less ``("", code)`` entries) and ``(system, code)``
    tuples. Mixed shapes are normalized per URL on first use.

    The cache is read LIVE, not snapshotted. Callers (``FHIRDataLoader``)
    register this UDF exactly once per connection and then update their cache
    dict in place on every subsequent ``load_valuesets`` call, so a snapshot
    would make every ValueSet loaded after the first call invisible —
    membership then answered NULL (unknown) instead of true/false, diverging
    from the native C++ cache which is repopulated on each load.
    Normalization is memoized per URL on (identity, size) of that URL's entry
    set. ``FHIRDataLoader._refresh_in_valueset_udf`` replaces the sets on every
    load (``clear()`` then ``setdefault(url, set())``), which changes both; a
    caller that grows a set in place changes the size. Add a test before
    assuming any other mutation shape is observed.
    """
    normalized_by_url: Dict[str, tuple[Any, int, Set[tuple]]] = {}
    # Per URL, memoized on the same (identity, size) key: the SYSTEM-LESS
    # lookup index, code -> (distinct non-empty systems carrying it, whether an
    # empty-system entry carries it). Built on first use only, from the
    # normalized set, so a system-less source code is one dict lookup instead
    # of a scan of the whole value set (QA-D07-007: 100-120 ms per call at
    # one million codes).
    systemless_by_url: Dict[str, tuple[Any, int, Dict[str, tuple[FrozenSet[str], bool]]]] = {}

    def _systemless_index(url: str, entries: Set[tuple], normalized: Set[tuple]) -> Dict[str, tuple[FrozenSet[str], bool]]:
        cached = systemless_by_url.get(url)
        if cached is not None and cached[0] is entries and cached[1] == len(entries):
            return cached[2]
        systems_by_code: Dict[str, Set[str]] = {}
        empty_by_code: Set[str] = set()
        for cached_system, cached_code in normalized:
            if cached_system:
                systems_by_code.setdefault(cached_code, set()).add(cached_system)
            else:
                empty_by_code.add(cached_code)
        index = {
            code: (frozenset(systems), True) if code in empty_by_code else (frozenset(systems), False)
            for code, systems in systems_by_code.items()
        }
        for code in empty_by_code:
            index.setdefault(code, (frozenset(), True))
        systemless_by_url[url] = (entries, len(entries), index)
        return index

    def _normalized(url: str) -> Set[tuple] | None:
        """Normalized entries for ``url``, or None when NOT loaded.

        Distinguishes not-loaded (key absent -> None, membership NULL per
        CQL 3VL) from loaded-but-empty (key present, zero entries -> empty
        set, membership False), matching the native cache semantics where
        an url present in ``g_valueset_cache`` with zero entries answers
        False.
        """
        entries = valueset_codes_cache.get(url)
        if entries is None:
            return None
        cached = normalized_by_url.get(url)
        if cached is not None and cached[0] is entries and cached[1] == len(entries):
            return cached[2]
        if all(isinstance(entry, str) for entry in entries):
            normalized = {("", code) for code in entries}
        else:
            normalized = set(entries)
        normalized_by_url[url] = (entries, len(entries), normalized)
        return normalized

    def fhirpath_in_valueset(resource: str | None, path: str, valueset_url: str) -> bool | None:
        """Check if a code in the resource is in the specified valueset.

        Returns None (SQL NULL) for null inputs or unknown valueset data
        per CQL three-valued logic. Returns False only when codes are
        definitively not found in a loaded valueset.
        """
        if not resource or not valueset_url:
            return None

        try:
            vs_codes = _normalized(valueset_url)
            if vs_codes is None:
                if not valueset_codes_cache:
                    _logger.warning(
                        "in_valueset called but no valueset data is loaded. "
                        "Load valuesets first with registerValuesetUdfs()."
                    )
                return None

            # Use extractCodes which handles arrays (e.g. Encounter.type)
            codes = extractCodes(resource, path)
            ambiguous = False
            for system, code in codes:
                # Normalize system (OID → URL, SNOMED module → base)
                norm_system = _normalize_system(system)
                if (norm_system, code) in vs_codes:
                    return True
                # Also try the original system in case cache has unnormalized entries
                if norm_system != system and (system, code) in vs_codes:
                    return True
                # CQL §In (Valueset) String overload: when the source code has no
                # system (the only way a bare CQL String code can be encoded),
                # spec says: "if the given valueset contains a code with an
                # equivalent code element, the result is true." If multiple
                # distinct non-empty systems contain the code, the operation is
                # ambiguous (spec mandates a run-time error). We implement this
                # by scanning the cache: if only one distinct non-empty system
                # (or only empty-system entries) match the code, return True;
                # if multiple distinct non-empty systems match, mark ambiguous
                # and continue (the function returns None below instead of
                # silently returning False).
                if not system:
                    hit = _systemless_index(valueset_url, valueset_codes_cache[valueset_url], vs_codes).get(code)
                    if hit is not None:
                        distinct_systems, empty_entry = hit
                        if len(distinct_systems) <= 1:
                            # 0 distinct non-empty systems: an empty-system
                            # entry must match (caches that store ("", code)).
                            # 1 distinct non-empty system: unambiguous match
                            # per spec.
                            if distinct_systems or empty_entry:
                                return True
                        else:
                            ambiguous = True
                # Also match on code alone when valueset entry has no system
                if ("", code) in vs_codes or (None, code) in vs_codes:
                    return True

            # CQL §In (Valueset) String overload ambiguity: source code had no
            # system but appeared in multiple distinct non-empty systems in the
            # valueset cache. Spec mandates a run-time error; we surface this as
            # SQL NULL (three-valued logic uncertainty) rather than silently
            # returning False, so callers can detect the ambiguity.
            if ambiguous:
                return None

            # Fallback: QICore negation profiles (e.g. MedicationNotRequested) may
            # express the intended valueset via the qicore-notDoneValueSet extension
            # instead of actual medication codes.  When the element at *path* has this
            # extension and its valueCanonical matches the target valueset URL, the
            # resource is considered a match.
            if not codes:
                if _check_not_done_valueset(resource, path, valueset_url):
                    return True

            return False
        except (orjson.JSONDecodeError, ValueError, KeyError, TypeError, AttributeError) as e:
            _logger.warning("UDF fhirpath_in_valueset failed: %s", e)
            return None

    return fhirpath_in_valueset


# ========================================
# Registration
# ========================================

def _equivalence_key(value: str) -> str:
    """CQL Code/system equivalence key (CQL 1.5 §Equivalent, Code `~`).

    Code equivalence compares code and system elements using String
    equivalence: case-insensitive with per-whitespace-character
    normalization. We approximate the per-character whitespace rule with
    a whitespace-collapse (``' '.join(s.split())``) plus ``casefold`` —
    the same key the translator's clinical equivalence lowering uses
    (CQL-02 doctrine ``_cql_string_equivalence_key``).
    """
    return " ".join(value.split()).casefold()


def createEquivalentValuesetMembershipUdf(
    valueset_codes_cache: Dict[str, Set[str]]
) -> Callable[[str | None, str, str], bool]:
    """
    Create an EQUIVALENT valueset membership UDF (CQL 2.0 ``~in``/``~contains``).

    Mirrors :func:`createValuesetMembershipUdf` but matches codes and code
    systems using CQL Code ``~`` equivalence (case-insensitive,
    whitespace-normalized) instead of exact string equality. This backs the
    CQL 2.0 EquivalentIn (ValueSet) / EquivalentContains (ValueSet)
    operators (FHIR-31675 / FHIR-33247); the 1.5 ``in`` operator keeps the
    exact-match surface.

    The cache contract is identical to :func:`createValuesetMembershipUdf`
    (read LIVE, both bare-string and ``(system, code)`` entry shapes).
    """
    normalized_by_url: Dict[str, tuple[Any, int, Dict[tuple, Dict[tuple, tuple]]]] = {}

    def _normalized(url: str) -> Dict[tuple, Dict[tuple, tuple]] | None:
        """Map equivalence-keyed cache entries back to their raw pairs.

        Result shape: ``{ (syskey, codekey): { raw_sys_key: raw_pair } }``
        where ``raw_sys_key`` collapses entries that share an equivalence
        key so multi-system ambiguity detection stays exact.

        Returns None when the ValueSet is NOT loaded (key absent —
        membership NULL per CQL 3VL) and an empty dict when it is loaded
        with zero entries (membership False), matching the native
        EquivalentInValuesetFunc loaded-empty semantics.
        """
        entries = valueset_codes_cache.get(url)
        if entries is None:
            return None
        cached = normalized_by_url.get(url)
        if cached is not None and cached[0] is entries and cached[1] == len(entries):
            return cached[2]
        index: Dict[tuple, Dict[tuple, tuple]] = {}
        if all(isinstance(entry, str) for entry in entries):
            pairs = {("", code) for code in entries}
        else:
            pairs = set(entries)
        for system, code in pairs:
            key = (_equivalence_key(system or ""), _equivalence_key(code or ""))
            index.setdefault(key, {})[_equivalence_key(system or "")] = (system, code)
        normalized_by_url[url] = (entries, len(entries), index)
        return index

    def cql_equivalent_in_valueset(resource: str | None, path: str, valueset_url: str) -> bool | None:
        """Equivalent membership check (CQL 2.0 ``~in``/``~contains`` ValueSet).

        Returns None (SQL NULL) for null inputs or unknown valueset data per
        CQL three-valued logic. Null code arguments must be folded to False
        by the TRANSLATOR (spec: "If the code argument is null, the result
        is false") — this UDF only sees non-null synthetic resources.
        """
        if not resource or not valueset_url:
            return None

        try:
            index = _normalized(valueset_url)
            if index is None:
                if not valueset_codes_cache:
                    _logger.warning(
                        "cql_equivalent_in_valueset called but no valueset data "
                        "is loaded. Load valuesets first with "
                        "registerValuesetUdfs()."
                    )
                return None

            codes = extractCodes(resource, path)
            ambiguous = False
            for system, code in codes:
                code_key = _equivalence_key(code or "")
                system_key = _equivalence_key(system or "")
                norm_system = _normalize_system(system)
                # Direct equivalent match: same equivalence-keyed
                # (system, code) pair in the cache.
                for candidate_system in (system, norm_system):
                    cand_key = (_equivalence_key(candidate_system or ""), code_key)
                    if cand_key in index:
                        return True
                # String-overload scan (source code has no system): any
                # cache entry with an equivalent code element matches; if
                # entries under multiple DISTINCT systems match, the
                # operation is ambiguous per spec → NULL (3VL), mirroring
                # the exact-match UDF's doctrine.
                if not system:
                    distinct_systems = set()
                    empty_system_match = False
                    for (_, cached_code_key), by_system in index.items():
                        if cached_code_key != code_key:
                            continue
                        for syskey in by_system:
                            if syskey:
                                distinct_systems.add(syskey)
                            else:
                                empty_system_match = True
                    if len(distinct_systems) <= 1:
                        if distinct_systems or empty_system_match:
                            return True
                    else:
                        ambiguous = True
                # Code-only cache entries (empty system) match any source.
                if ("", code_key) in index:
                    return True

            if ambiguous:
                return None

            if not codes:
                if _check_not_done_valueset(resource, path, valueset_url):
                    return True

            return False
        except (orjson.JSONDecodeError, ValueError, KeyError, TypeError, AttributeError) as e:
            _logger.warning("UDF cql_equivalent_in_valueset failed: %s", e)
            return None

    return cql_equivalent_in_valueset


def registerValuesetUdfs(con: "duckdb.DuckDBPyConnection") -> None:
    """
    Register valueset UDFs with thread-safe design.

    No global state - all UDFs are pure functions that work
    with the valueset_codes table.

    Note: extractCodes returns List[Tuple[str, str]] which DuckDB
    cannot infer automatically. It's registered with explicit return type.

    Note: For valueset membership checking, use createValuesetMembershipUdf()
    to create a UDF with a pre-loaded codes cache, then register it separately.
    """
    # Register extractCodes with explicit return type.
    # SQL shape is VARCHAR[] entries formatted as "system|code", matching C++.
    con.create_function(
        "extractCodes",
        extractCodesSql,
        return_type="VARCHAR[]",
        null_handling="special"
    )
    con.create_function("extractFirstCode", extractFirstCodeSql, null_handling="special")
    con.create_function("extractFirstCodeSystem", extractFirstCodeSystem, null_handling="special")
    con.create_function("extractFirstCodeValue", extractFirstCodeValue, null_handling="special")
    con.create_function("coding_matches", codingMatches, null_handling="special")
    con.create_function("coding_matches_exact", codingMatchesExact, null_handling="special")
    con.create_function("resolveProfileUrl", resolveProfileUrl, null_handling="special")
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS valueset_codes (
            valueset_url VARCHAR,
            system VARCHAR,
            code VARCHAR,
            display VARCHAR
        )
        """
    )
    con.execute(
        """
        CREATE OR REPLACE MACRO ExpandValueSet(vs) AS (
            CASE
              WHEN vs IS NULL THEN NULL
              ELSE (
                SELECT list(
                    CAST(
                      CASE
                        WHEN display IS NULL THEN json_object('system', system, 'code', code)
                        ELSE json_object('system', system, 'code', code, 'display', display)
                      END
                      AS VARCHAR
                    )
                )
                FROM valueset_codes
                WHERE valueset_url = COALESCE(
                    CASE
                      WHEN json_extract_string(TRY_CAST(vs AS JSON), '$.id') IS NULL THEN NULL
                      WHEN json_extract_string(TRY_CAST(vs AS JSON), '$.version') IS NULL
                        THEN json_extract_string(TRY_CAST(vs AS JSON), '$.id')
                      ELSE
                        json_extract_string(TRY_CAST(vs AS JSON), '$.id')
                        || '|'
                        || json_extract_string(TRY_CAST(vs AS JSON), '$.version')
                    END,
                    CAST(vs AS VARCHAR)
                )
              )
            END
        )
        """
    )


__all__ = [
    "extractCodes",
    "extractCodesSql",
    "extractFirstCodeSql",
    "extractFirstCode",
    "extractFirstCodeSystem",
    "extractFirstCodeValue",
    "codingMatches",
    "resolveProfileUrl",
    "createValuesetMembershipUdf",
    "createEquivalentValuesetMembershipUdf",
    "registerValuesetUdfs",
]
