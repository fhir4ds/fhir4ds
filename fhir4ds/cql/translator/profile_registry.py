"""
Profile registry for FHIR profile resolution.

Consolidates profile knowledge from JSON config, replacing former hardcoded dicts
in retrieve.py and cte_builder.py.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional, Tuple

from ..paths import get_resource_path

logger = logging.getLogger(__name__)


_UNIFIED_WITH_CACHE: Optional[Dict[str, list]] = None


def _load_unified_with() -> Dict[str, list]:
    """Load profile URL equivalences from ``profile_equivalences.json``.

    Kept as DATA rather than a Python literal: which profiles are
    interchangeable is a clinical authoring decision, not a derived fact, and
    every fixture that pins it is named in the file's ``_comment``.
    """
    global _UNIFIED_WITH_CACHE
    if _UNIFIED_WITH_CACHE is not None:
        return _UNIFIED_WITH_CACHE
    table: Dict[str, list] = {}
    try:
        path = Path(get_resource_path("profiles", "profile_equivalences.json"))
        if path.exists():
            with open(path, encoding="utf-8") as handle:
                raw = json.load(handle).get("unified_with", {})
            if isinstance(raw, dict):
                table = {
                    key: list(value)
                    for key, value in raw.items()
                    if isinstance(value, list)
                }
    except (OSError, ValueError) as exc:
        logger.warning("Could not load profile equivalences: %s", exc)
    _UNIFIED_WITH_CACHE = table
    return table

# Default JSON config path (relative to this file's package)
_DEFAULT_CONFIG = get_resource_path("profiles", "qicore-profiles.json")


@dataclass
class ExtensionInfo:
    """Metadata for a QICore property extension."""
    url: str
    value_type: str  # e.g. "DateTime", "Boolean", "CodeableConcept"


class ProfileRegistry:
    """Registry for FHIR profile resolution.

    Loads profile data from a JSON config file and provides lookup methods
    that replace the 4 hardcoded profile dicts.
    """

    # The model namespace of the primary (QI-Core) profile config's entries.
    _PRIMARY_MODEL_NAMESPACE = "QICore"

    # Configurable profile-name prefixes to strip during fallback resolution.
    # Loaded from JSON config key "profile_name_prefixes" (default: QICore patterns).
    _FALLBACK_PREFIXES: tuple = ("QICore-", "QICore")

    def __init__(
        self,
        generic_profiles: Dict[str, str],
        named_profiles: Dict[str, dict],
        url_to_type: Dict[str, str],
        profiles_requiring_suffix: Dict[str, str],
        property_extensions: Optional[Dict[str, dict]] = None,
    ):
        self._generic_profiles = generic_profiles
        self._named_profiles = named_profiles
        # FHIR4-116: named profiles keyed by (model NAMESPACE, name). The flat
        # `_named_profiles` map cannot answer a model-qualified retrieve: two models
        # define profiles of the same name (13 such names between QI-Core and the US
        # Quality Core models) and the flat map keeps only one of them. Filled by
        # `from_json`; empty for a registry built directly, in which case the qualified
        # lookup scans the flat map for entries that carry a namespace.
        self._model_profiles: Dict[Tuple[str, str], dict] = {}
        self._url_to_type = url_to_type
        self._profiles_requiring_suffix = profiles_requiring_suffix
        self._property_extensions: Dict[str, dict] = property_extensions or {}
        # Profile URL equivalences (see resources/profiles/profile_equivalences.json)
        self._unified_with: Dict[str, list] = _load_unified_with()
        self._model_config = None  # set by from_model_config
        self._extension_paths: Optional[dict] = None
        self._raw_component_profile_keywords: Optional[list] = None
        self._component_profile_keywords: Optional[list] = None
        self._raw_component_resource_types: Optional[list] = None
        self._component_resource_types_set: Optional[set] = None
        self._fallback_prefixes: tuple = self._FALLBACK_PREFIXES

    @classmethod
    def from_json(cls, path: Optional[str] = None) -> ProfileRegistry:
        """Load a ProfileRegistry from a JSON config file.

        Args:
            path: Path to JSON config. Uses bundled default if None.
        """
        config_path = Path(path) if path else _DEFAULT_CONFIG
        with open(config_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        registry = cls(
            generic_profiles=data.get("generic_profiles", {}),
            named_profiles=data.get("named_profiles", {}),
            url_to_type=data.get("url_to_type", {}),
            profiles_requiring_suffix=data.get("profiles_requiring_suffix", {}),
            property_extensions=data.get("property_extensions", {}),
        )
        # FHIR4-116: the primary config IS the QI-Core model's profile file (also when
        # `from_model_config` loads a versioned qicore-profiles.json, whose entries
        # carry no `namespace` key), so an entry without one belongs to QICore.
        for name, info in registry._named_profiles.items():
            if isinstance(info, dict):
                namespace = info.get("namespace") or cls._PRIMARY_MODEL_NAMESPACE
                registry._model_profiles[(namespace, name)] = info
        registry._raw_component_profile_keywords = (
            data.get("component_profile_keywords", {}).get("keywords", [])
        )
        registry._raw_component_resource_types = (
            data.get("component_resource_types", {}).get("types", [])
        )
        raw_prefixes = data.get("profile_name_prefixes")
        if raw_prefixes:
            registry._fallback_prefixes = tuple(raw_prefixes)
        # Merge US Core / USQualityCore named profiles (GENERATED from the
        # dqm-content-cms-2025 modelinfos; see the JSON's _comment). The
        # primary config stays the authority on name collisions. Loaded from
        # the packaged resources dir (the primary config may be a versioned
        # qicore-profiles.json elsewhere).
        uscore_path = Path(get_resource_path(
            "profiles", "uscore-usqualitycore-profiles.json"
        ))
        if uscore_path.exists():
            try:
                with open(uscore_path, encoding="utf-8") as f:
                    extra = json.load(f).get("named_profiles", {})
                # FHIR4-116: index BEFORE the flat merge below, which keeps only one
                # entry per NAME; the model index keeps every model's own entry.
                for name, info in extra.items():
                    if isinstance(info, dict) and info.get("namespace"):
                        registry._model_profiles[(info["namespace"], name)] = info
                merged = dict(extra)
                # Collision handling: the primary (QI-Core) config stays the
                # authority, BUT the CMS 2025 US Core suite's test data
                # carries the USQualityCore canonical URLs in meta.profile —
                # dropping the alternate entirely made profiled retrieves
                # (USQualityCore.ConditionEncounterDiagnosis) filter on the
                # QI-Core URL and match ZERO resources (CMS137 IP empty for
                # every patient). Keep the primary entry and record the
                # alternate URLs so the meta.profile filter can OR-chain.
                for name, primary in registry._named_profiles.items():
                    if name in extra:
                        alts = list(primary.get("alternate_urls") or [])
                        alt_url = extra[name].get("url")
                        if alt_url and alt_url != primary.get("url") and alt_url not in alts:
                            alts.append(alt_url)
                        primary["alternate_urls"] = alts

                merged.update(registry._named_profiles)
                registry._named_profiles = merged
            except (OSError, ValueError) as exc:
                logger.warning("Could not load %s: %s", uscore_path, exc)
        return registry

    @classmethod
    def from_model_config(cls, config: "ModelConfig") -> ProfileRegistry:
        """Load ProfileRegistry from the versioned QI Core directory.

        Falls back to the legacy profiles/ path if versioned file not found.
        """
        versioned = config.qicore_dir / "qicore-profiles.json"
        legacy = _DEFAULT_CONFIG
        path = versioned if versioned.exists() else legacy
        registry = cls.from_json(str(path))
        registry._model_config = config
        return registry

    # --- Lazy properties for versioned config loading ---

    @property
    def extension_paths(self) -> dict:
        """QI Core virtual property → US Core extension URL mappings."""
        if self._extension_paths is None:
            if self._model_config is not None:
                versioned = self._model_config.us_core_dir / "extension_paths.json"
                if versioned.exists():
                    with open(versioned, encoding="utf-8") as f:
                        data = json.load(f)
                    data.pop("_comment", None)
                    data.pop("_version", None)
                    self._extension_paths = data
                    return self._extension_paths
            # Fallback to legacy profiles/ dir
            legacy = get_resource_path("profiles", "extension_paths.json")
            if legacy.exists():
                with open(legacy, encoding="utf-8") as f:
                    data = json.load(f)
                data.pop("_comment", None)
                self._extension_paths = data
            else:
                self._extension_paths = {}
        return self._extension_paths

    @property
    def component_profile_keywords(self) -> list:
        """Profile URL keywords indicating BP-like composite observations."""
        if self._component_profile_keywords is None:
            self._component_profile_keywords = self._raw_component_profile_keywords or []
        return self._component_profile_keywords

    @property
    def component_resource_types(self) -> set:
        """Resource types that support component elements for composite observations."""
        if self._component_resource_types_set is None:
            self._component_resource_types_set = set(self._raw_component_resource_types or [])
        return self._component_resource_types_set

    # --- Lookups replacing QICORE_PROFILE_PATTERNS ---

    def get_generic_profile_url(self, resource_type: str) -> Optional[str]:
        """Get the generic QICore profile URL for a FHIR resource type.

        Replaces: ``QICORE_PROFILE_PATTERNS[resource_type]``
        """
        return self._generic_profiles.get(resource_type)

    # --- Lookups replacing QICORE_TO_FHIR_TYPE ---

    def resolve_named_profile(self, profile_name: str) -> Optional[Tuple[str, Optional[str]]]:
        """Resolve a named profile to (base_type, profile_url).

        Replaces: ``QICORE_TO_FHIR_TYPE[profile_name]``

        Falls back to stripping common QICore prefixes (e.g., "QICoreCondition"
        -> "Condition") when the profile name is not explicitly registered.

        Returns:
            Tuple of (base_type, profile_url) or None if unknown.
        """
        info = self._named_profiles.get(profile_name)
        if info is not None:
            return (info["base_type"], info.get("url"))
        # Some authored content retrieves profile types by their modelinfo
        # LABEL in quoted form (e.g. ["Vital Signs Profile"] for
        # VitalSignsProfile) — resolve through the label alias map.
        if info is None and profile_name:
            for candidate in self._named_profiles.values():
                if candidate.get("label") == profile_name:
                    return (candidate["base_type"], candidate.get("url"))
        # Fallback: strip known profile-name prefixes (configurable via JSON)
        for prefix in self._fallback_prefixes:
            if profile_name.startswith(prefix):
                return (profile_name[len(prefix):], None)
        return None

    def resolve_qualified_profile(
        self, model_qualifier: str, local_name: str
    ) -> Optional[Tuple[str, Optional[str]]]:
        """Resolve a MODEL-QUALIFIED retrieve type (e.g. USQualityCore +
        MedicationRequest) to (base_type, profile_url).

        Only considers named-profile entries whose ``namespace`` equals the
        model qualifier (skipping plain FHIR): a profiled-model retrieve maps
        to that model's profile URL, so e.g.
        ``[USQualityCore.MedicationRequest]`` filters on the US Quality Core
        medicationrequest profile and does NOT match resources profiled as
        ``us-quality-core-medicationnotrequested`` (doNotPerform negations,
        CMS144). Unqualified ``[MedicationRequest]`` keeps base-type
        semantics via resolve_named_profile.
        """
        def _matches(_name: str) -> bool:
            candidates = {_name}
            if _name.endswith("Profile"):
                candidates.add(_name[: -len("Profile")])
            if _name.startswith(model_qualifier):
                candidates.add(_name[len(model_qualifier):])
            return local_name in candidates

        # FHIR4-116: the model index first — a qualified name is resolved in its own
        # namespace, never through the flat name map (see `_model_profiles`).
        for (_namespace, _name), info in self._model_profiles.items():
            if _namespace == model_qualifier and _matches(_name):
                return (info["base_type"], info.get("url"))
        for _name, info in self._named_profiles.items():
            if info.get("namespace") == model_qualifier and _matches(_name):
                return (info["base_type"], info.get("url"))
        return None

    # --- Lookups replacing USCORE_PROFILE_TO_FHIR_TYPE ---

    def resolve_url_to_type(self, url: str) -> Optional[str]:
        """Resolve a profile URL to its FHIR base resource type.

        Replaces: ``USCORE_PROFILE_TO_FHIR_TYPE[url]``
        """
        return self._url_to_type.get(url)

    def get_type_alias(self, profile_url: str) -> Optional[str]:
        """Reverse lookup: profile URL → CQL type alias.

        Returns the registered named-profile alias for a given profile URL,
        e.g. ``"http://...qicore-condition-encounter-diagnosis"`` →
        ``"ConditionEncounterDiagnosis"``.
        """
        for alias, info in self._named_profiles.items():
            if info.get("url") == profile_url:
                return alias
        return None

    def lookup_profile_url(
        self,
        url: str,
        preferred_models: Optional[set] = None,
    ) -> Optional[Tuple[Optional[str], Optional[str]]]:
        """Look up a known FHIR profile canonical URL across all registry maps.

        Strips optional FHIR canonical ``#fragment`` and ``|version`` suffixes
        before matching. When ``preferred_models`` (e.g. from
        ``context.models_in_scope()``) is supplied, matching entries in those
        models are preferred so hints match the library's declared ``using``.
        Checks named profiles (primary and ``alternate_urls``), model-qualified
        profiles, generic profiles, ``url_to_type``, and
        ``profiles_requiring_suffix``.

        Returns:
            ``(base_type, type_alias)`` when ``url`` is a registered FHIR
            profile canonical, or ``None`` if unknown.
        """
        if not url:
            return None
        canonical = url.split("#", 1)[0].split("|", 1)[0]
        if preferred_models:
            for (namespace, name), info in self._model_profiles.items():
                if namespace in preferred_models and info.get("url") == canonical:
                    return (info.get("base_type"), f"{namespace}.{name}")
            for (namespace, name), info in self._model_profiles.items():
                if namespace in preferred_models and canonical in (
                    info.get("alternate_urls") or ()
                ):
                    return (info.get("base_type"), f"{namespace}.{name}")
        for alias, info in self._named_profiles.items():
            if info.get("url") == canonical:
                return (info.get("base_type"), alias)
        for (namespace, name), info in self._model_profiles.items():
            if info.get("url") == canonical:
                qualified = f"{namespace}.{name}" if namespace else name
                return (info.get("base_type"), qualified)
        for alias, info in self._named_profiles.items():
            if canonical in (info.get("alternate_urls") or ()):
                return (info.get("base_type"), alias)
        for (namespace, name), info in self._model_profiles.items():
            if canonical in (info.get("alternate_urls") or ()):
                qualified = f"{namespace}.{name}" if namespace else name
                return (info.get("base_type"), qualified)
        for base_type, gen_url in self._generic_profiles.items():
            if gen_url == canonical:
                return (base_type, base_type)
        if canonical in self._url_to_type:
            base_type = self._url_to_type[canonical]
            return (base_type, base_type)
        if canonical in self._profiles_requiring_suffix:
            return (None, self._profiles_requiring_suffix[canonical])
        return None

    # --- Profile suffix lookups ---

    def get_all_profile_urls(self, type_name: str) -> list:
        """Return the profile URL(s) for a given type/profile name.

        For named profiles (e.g. ``MedicationNotRequested``), returns only
        the specific profile URL so that ``is`` type-checks distinguish
        between profiles of the same base type.  Falls back to the generic
        profile URL only when no named-profile entry exists.
        """
        # Named profile entry — return specific URL only
        info = self._named_profiles.get(type_name)
        if info is not None and info.get("url"):
            return [info["url"]]
        # Fallback: generic profile for the base type
        base_type = info["base_type"] if info else type_name
        generic = self._generic_profiles.get(base_type)
        return [generic] if generic else []

    def get_negation_info(self, profile_name: str) -> Optional[Tuple[str, str]]:
        """Return (base_type, negation_field) for negation profiles.

        Negation profiles like ``MedicationNotRequested`` share a FHIR base
        type with a positive profile (``MedicationRequest``) and are
        distinguished by a boolean field (``doNotPerform``) or status value.

        Returns:
            Tuple of (base_type, negation_filter) or None if not a negation
            profile.
        """
        info = self._named_profiles.get(profile_name)
        if info is not None and info.get("negation_filter"):
            return (info["base_type"], info["negation_filter"])
        return None

    def get_suffix(self, url: str) -> Optional[str]:
        """Get the distinguishing suffix for a profile URL, if any.

        Returns a suffix for:
        1. Profiles explicitly registered in profiles_requiring_suffix (e.g., vital signs)
        2. Named profiles marked with ``meta_profile_filter`` — these need separate
           CTEs so that meta.profile WHERE-clause filtering can be applied.
        3. Negation profiles (profiles with ``negation_filter``) — these need
           separate CTEs from their positive counterparts.
        """
        # Check explicit suffix registration first
        explicit = self._profiles_requiring_suffix.get(url)
        if explicit is not None:
            return explicit

        # Check named profiles for meta_profile_filter or negation_filter
        # (alternate-aware: the resolved profile URL may be a registry
        # alternate — e.g. the US Quality Core canonical preferred for
        # USQualityCore-model libraries)
        for _name, info in self._named_profiles.items():
            if info.get("url") == url or url in (info.get("alternate_urls") or []):
                if info.get("meta_profile_filter") or info.get("negation_filter"):
                    last_segment = url.rsplit("/", 1)[-1]
                    # Strip common implementation-guide prefixes for readability
                    for prefix in self._fallback_prefixes:
                        p = prefix.lower().rstrip("-") + "-"
                        if last_segment.startswith(p):
                            last_segment = last_segment[len(p):]
                            break
                    return last_segment

        return None

    def needs_profile_filter(self, resource_type: str, profile_url: str) -> bool:
        """Check if a retrieve with this profile_url needs meta.profile filtering.

        Returns True only when the profile is explicitly marked with
        ``"meta_profile_filter": true`` in the configuration.  This flag is set
        for profiles whose test data reliably declares the specific profile URL
        in ``meta.profile`` (e.g., QI-Core Condition sub-profiles).
        """
        if not profile_url:
            return False
        for _name, info in self._named_profiles.items():
            if info.get("url") == profile_url or profile_url in (
                info.get("alternate_urls") or []
            ):
                return bool(info.get("meta_profile_filter"))
        return False

    def profile_filter_urls(self, profile_url: str) -> list:
        """All meta.profile URLs a retrieve with this profile_url should match.

        Returns the primary URL plus same-family ``alternate_urls``
        (registry name-collision alternates — e.g. the USQualityCore
        canonical for a QI-Core-primary name). The meta.profile filter
        OR-chains these. Alternates from a DIFFERENT IG family are dropped
        so QI-Core retrieves stay strict while US Quality Core retrieves
        match their unified sibling flavor.
        """
        if not profile_url:
            return []
        for _name, info in self._named_profiles.items():
            urls = [profile_url]
            if info.get("url") == profile_url or profile_url in (
                info.get("alternate_urls") or []
            ):
                for alt in [info.get("url")] + list(info.get("alternate_urls") or []):
                    if alt and alt not in urls:
                        urls.append(alt)
                for unified in self._unified_with.get(profile_url, []):
                    if unified not in urls:
                        urls.append(unified)
                return urls
        return [profile_url]

    # --- Compatibility helpers ---

    @property
    def qicore_profile_patterns(self) -> Dict[str, str]:
        """Backward-compatible access to generic_profiles dict."""
        return dict(self._generic_profiles)

    @property
    def qicore_to_fhir_type(self) -> Dict[str, Tuple[str, Optional[str]]]:
        """Backward-compatible access matching QICORE_TO_FHIR_TYPE format."""
        result = {}
        for name, info in self._named_profiles.items():
            result[name] = (info["base_type"], info.get("url"))
        return result

    @property
    def uscore_profile_to_fhir_type(self) -> Dict[str, str]:
        """Backward-compatible access to url_to_type dict."""
        return dict(self._url_to_type)

    @property
    def profiles_requiring_suffix(self) -> Dict[str, str]:
        """Backward-compatible access to profiles_requiring_suffix dict."""
        return dict(self._profiles_requiring_suffix)

    def get_extension_info(self, resource_type: str, property_name: str) -> Optional["ExtensionInfo"]:
        """Return extension metadata for a QICore property extension, or None for standard FHIR elements.

        Args:
            resource_type: FHIR resource type (e.g. "ServiceRequest").
            property_name: CQL/FHIR property name (e.g. "recorded").

        Returns:
            ExtensionInfo with url and value_type, or None if not an extension property.
        """
        key = f"{resource_type}.{property_name}"
        entry = self._property_extensions.get(key)
        if entry is None:
            return None
        return ExtensionInfo(url=entry["url"], value_type=entry["value_type"])


# Lazily-initialized default instance (thread-safe via lock)
import threading
_default_registry: Optional[ProfileRegistry] = None
_default_registry_lock = threading.Lock()


def get_default_profile_registry() -> ProfileRegistry:
    """Get the default ProfileRegistry using the default ModelConfig (versioned paths).

    Thread-safe: uses a lock to prevent duplicate initialization in concurrent
    contexts (e.g., DuckDB vectorized UDF threads).
    """
    global _default_registry
    if _default_registry is None:
        with _default_registry_lock:
            if _default_registry is None:
                from ..translator.model_config import DEFAULT_MODEL_CONFIG
                _default_registry = ProfileRegistry.from_model_config(DEFAULT_MODEL_CONFIG)
    return _default_registry
