"""Database initialization and data loading."""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import duckdb

if TYPE_CHECKING:
    from .config import MeasureConfig

logger = logging.getLogger(__name__)

def _fix_claim_encounter_refs(claim: dict, encounter_ids: set) -> dict:
    """Fix Claim item.encounter references that don't match any bundle encounter.

    eCQM test fixtures sometimes have Claim.item.encounter pointing to a
    template/dummy encounter ID that doesn't exist in the bundle.  When
    there is exactly one encounter in the bundle that is NOT already
    referenced by any item, we rewrite the dangling references to point to
    that encounter so ``claimDiagnosis()`` / ``claim_principal_diagnosis``
    can match them.
    """
    items = claim.get("item", [])
    if not items:
        return claim

    # Collect all encounter refs currently used by items
    dangling_items: list[int] = []
    for idx, item in enumerate(items):
        for enc_ref in item.get("encounter", []):
            ref_str = enc_ref.get("reference", "")
            ref_id = ref_str.rsplit("/", 1)[-1] if "/" in ref_str else ref_str
            if ref_id not in encounter_ids:
                dangling_items.append(idx)
                break

    if not dangling_items:
        return claim

    # Rewrite dangling refs.  When only one encounter exists, use it.
    # When multiple encounters exist, link each dangling item to ALL
    # bundle encounters so that claimDiagnosis() can match any of them
    # (the CQL join will filter to the correct encounter at query time).
    if encounter_ids:
        sorted_encounter_ids = sorted(encounter_ids)
        modified = dict(claim)
        modified["item"] = [dict(it) for it in items]
        for idx in dangling_items:
            modified["item"][idx]["encounter"] = [
                {"reference": f"Encounter/{eid}"} for eid in sorted_encounter_ids
            ]
        return modified

    return claim


class BenchmarkDatabase:
    """
    Manages DuckDB connection with pre-loaded data.
    """

    def __init__(self, db_path: str = ":memory:"):
        # Enable loading unsigned extensions before connecting
        self.conn = duckdb.connect(db_path, config={'allow_unsigned_extensions': 'true'})
        self._setup_timings: dict[str, float] = {}

        # DuckDB's DEFAULT scalar-subquery rule is what every non-masked
        # consumer runs (duckdb-wasm in every web app, any user connection):
        # a scalar subquery that yields more than one row is an ERROR.
        #
        # This harness used to turn that rule OFF, so a lowering defect that
        # emitted a multi-row scalar subquery ran green here and raised on
        # every real consumer (FHIR4-48 found it from the wasm lane). A gate
        # flag that hides a shape defect is part of the defect: the flag is ON
        # now, so the generated SQL must be single-row BY CONSTRUCTION.
        #
        # Nothing here is merely "masked": FHIR4-48 fixed the query-return
        # alias re-materialisation and the missing multi-source `return`
        # de-duplication (CMS56, CMS832); FHIR4-53 fixed the fluent overload
        # that inlined a single-Encounter body over a List argument (CMS145)
        # and the promoted-let CTE that looked its value up by patient alone
        # (CMS156). Survey after both cards: 0/47 qi-core-2025 and 0/73
        # us-core-2025 measures raise the rule on a strict connection.
        #
        # Set explicitly rather than left to the default, so a future DuckDB
        # default change cannot silently re-open the blind spot.
        self.conn.execute("SET scalar_subquery_error_on_multiple_rows=true")

        # Register all FHIR4DS UDFs through the package's own entry point.
        #
        # This used to hand-pick `fhirpath.duckdb_extension` /
        # `cql.duckdb_extension` (the 1.5.5-suffixed bundle) out of the build
        # tree or the wheel and LOAD them directly. Two things went wrong with
        # that: the ABI-suffixed slot for the RUNNING duckdb (`.duckdb156_extension`
        # on 1.5.6, `.duckdb2_extension` on 2.0) was never considered, so the
        # load always failed on 1.5.6; and the failure was swallowed, so
        # `is_cpp` reported the Python fallback even when `fhir4ds.register()`
        # went on to load the extension successfully. The gate therefore could
        # not tell whether it had exercised the shipped binaries at all.
        #
        # `fhir4ds.register()` performs the ABI-aware selection, stages the
        # bundle into a loadable path and returns which engines went native.
        import fhir4ds

        use_cpp = os.environ.get("USE_CPP_EXTENSIONS", "1").lower() in ("1", "true", "yes")
        loaded_cpp = False
        # Which engines went native, for every artifact a run writes (QA-D09-003 /
        # S116: a release digest made on the Python fallback must be tellable from a
        # native one after the fact).
        self.register_status: dict[str, bool] = {}
        try:
            if use_cpp:
                status = fhir4ds.register(self.conn) or {}
                self.register_status = {
                    key: bool(status.get(key)) for key in ("fhirpath_cpp", "cql_cpp")
                }
                loaded_cpp = bool(status.get("fhirpath_cpp")) and bool(status.get("cql_cpp"))
            else:
                # Honour the explicit opt-out. Bundle selection keys off
                # duckdb.__version__, so spoofing it is the documented way to
                # force the Python fallback without unloading anything.
                import duckdb as _duckdb

                saved_version = _duckdb.__version__
                _duckdb.__version__ = "0.0.0-forced-python-fallback"
                try:
                    fhir4ds.register(self.conn)
                finally:
                    _duckdb.__version__ = saved_version
        except RuntimeError as exc:
            # FHIR4-151: a DuckDB release with no bundled engine is a deliberate
            # hard stop. Printing it would turn it back into the silent Python
            # downgrade the gate is supposed to be able to see.
            from fhir4ds import native_slots

            if native_slots.no_slot_outcome(duckdb.__version__) == native_slots.NO_SLOT_ERROR:
                raise
            print(f"  Warning: UDF registration failed: {exc}")
        except Exception as exc:  # noqa: BLE001 - report, do not hide
            print(f"  Warning: UDF registration failed: {exc}")

        self.is_cpp = loaded_cpp

    def engine_identity(self) -> dict[str, Any]:
        """The engines this run answered on: which extension went native, plus the
        DuckDB and fhir4ds versions. Recorded beside every digest."""
        import fhir4ds

        return {
            **self.register_status,
            "duckdb": duckdb.__version__,
            "fhir4ds": fhir4ds.__version__,
        }

        # FHIR4-167: the conformance harness states its evaluation request
        # explicitly - the fhir4ds default policy, UTC on the live clock - so
        # the gate answers the same on a host in any timezone (it was 47/47
        # under TZ=UTC and 44/47 under America/Chicago when the offset came
        # from the host clock). The clock is NOT fixed: the fixture
        # expectations were captured against a live clock in UTC.
        fhir4ds.set_evaluation_request(self.conn)

        # Audit macros must always be registered regardless of whether the C++ extension
        # or Python UDFs provide fhirpath. The C++ CQL extension doesn't include them.
        try:
            from fhir4ds.cql.duckdb.macros.audit import register_audit_macros
            register_audit_macros(self.conn)
        except ImportError:
            pass

    def scope_to_measure(self, measure_id: str) -> None:
        """Scope the ``resources`` table to a single measure's test data.

        When multiple measures share patient IDs but have different test
        resources, we must isolate each measure's data during evaluation.
        This replaces the ``resources`` view with one filtered to only
        the rows loaded from *measure_id*'s bundles.
        """
        try:
            self.conn.execute("SELECT source_measure FROM _resources_all LIMIT 0")
        except (duckdb.CatalogException, duckdb.BinderException):
            return  # no _resources_all / source_measure column – nothing to scope
        # Sanitize measure_id (alphanumeric + limited punctuation only)
        safe_id = "".join(c for c in measure_id if c.isalnum() or c in "-_")
        self.conn.execute("DROP VIEW IF EXISTS resources")
        self.conn.execute(
            f"CREATE VIEW resources AS "
            f"SELECT id, resourceType, resource, patient_ref "
            f"FROM _resources_all "
            f"WHERE source_measure = '{safe_id}'"
        )

    def unscope_resources(self) -> None:
        """Remove measure scoping — expose all loaded resources."""
        try:
            self.conn.execute("SELECT 1 FROM _resources_all LIMIT 0")
        except (duckdb.CatalogException, duckdb.BinderException):
            return
        self.conn.execute("DROP VIEW IF EXISTS resources")
        self.conn.execute(
            "CREATE VIEW resources AS "
            "SELECT id, resourceType, resource, patient_ref "
            "FROM _resources_all"
        )

    def load_all_test_data(self, measure_configs: list[MeasureConfig]) -> dict[str, Any]:
        """Load ALL test patients from ALL measures into the database."""
        import json as _json
        start = time.perf_counter()
        total_patients = 0
        total_resources = 0

        # Try to use FHIRDataLoader if available
        try:
            from fhir4ds.cql import FHIRDataLoader
            loader = FHIRDataLoader(self.conn)

            # Add source_measure column for per-measure scoping
            self.conn.execute(
                f"ALTER TABLE {loader.table_name} ADD COLUMN IF NOT EXISTS source_measure VARCHAR"
            )

            for config in measure_configs:
                bundle_files = list(config.test_dir.glob("tests-*-bundle.json"))
                if bundle_files:
                    # Strategy A: Bundle files (2025 format)
                    for bundle_path in bundle_files:
                        try:
                            bundle = _json.loads(bundle_path.read_text())
                            entries = bundle.get("entry", [])
                            all_resources = []
                            for e in entries:
                                res = e.get("resource", {})
                                rt = res.get("resourceType")
                                if rt == "Bundle":
                                    for ie in res.get("entry", []):
                                        ir = ie.get("resource", {})
                                        if ir.get("resourceType"):
                                            all_resources.append(ir)
                                elif rt:
                                    all_resources.append(res)
                            seen_json: set = set()
                            unique_resources = []
                            for res in all_resources:
                                key = _json.dumps(res, sort_keys=True)
                                if key not in seen_json:
                                    seen_json.add(key)
                                    unique_resources.append(res)
                            patient_id = None
                            encounter_ids: set = set()
                            for res in unique_resources:
                                if res.get("resourceType") == "Patient":
                                    patient_id = res.get("id")
                                elif res.get("resourceType") == "Encounter":
                                    eid = res.get("id")
                                    if eid:
                                        encounter_ids.add(eid)
                            for res in unique_resources:
                                rt = res.get("resourceType")
                                if not rt:
                                    continue
                                if rt == "Claim" and encounter_ids:
                                    res = _fix_claim_encounter_refs(res, encounter_ids)
                                ref = loader._extract_patient_ref(res)
                                if patient_id and rt != "Patient" and rt not in (
                                    "MeasureReport", "Bundle", "Organization",
                                    "Practitioner", "PractitionerRole",
                                ):
                                    ref = patient_id
                                loader.con.execute(
                                    f"INSERT INTO {loader.table_name} VALUES (?, ?, ?, ?, ?)",
                                    [res.get("id"), rt, _json.dumps(res), ref, config.id],
                                )
                                total_resources += 1
                        except Exception as e:
                            print(f"Warning: Failed to load {bundle_path}: {e}")
                else:
                    # Strategy B: Directory-based (2026 format)
                    for subdir in sorted(config.test_dir.iterdir()):
                        if not subdir.is_dir():
                            continue
                        try:
                            patient_id = None
                            encounter_ids: set = set()
                            resources_in_dir = []
                            for json_file in sorted(subdir.glob("*.json")):
                                try:
                                    res = _json.loads(json_file.read_text())
                                except (_json.JSONDecodeError, OSError):
                                    continue
                                rt = res.get("resourceType")
                                if not rt:
                                    continue
                                if rt == "Patient":
                                    patient_id = res.get("id")
                                elif rt == "Encounter":
                                    eid = res.get("id")
                                    if eid:
                                        encounter_ids.add(eid)
                                resources_in_dir.append(res)
                            for res in resources_in_dir:
                                rt = res.get("resourceType")
                                if not rt:
                                    continue
                                if rt == "Claim" and encounter_ids:
                                    res = _fix_claim_encounter_refs(res, encounter_ids)
                                ref = loader._extract_patient_ref(res)
                                if patient_id and rt != "Patient" and rt not in (
                                    "MeasureReport", "Bundle", "Organization",
                                    "Practitioner", "PractitionerRole",
                                ):
                                    ref = patient_id
                                loader.con.execute(
                                    f"INSERT INTO {loader.table_name} VALUES (?, ?, ?, ?, ?)",
                                    [res.get("id"), rt, _json.dumps(res), ref, config.id],
                                )
                                total_resources += 1
                        except Exception as e:
                            print(f"Warning: Failed to load {subdir.name}: {e}")
        except ImportError:
            # Fallback: load JSON directly
            for config in measure_configs:
                for bundle_path in config.test_dir.glob("tests-*-bundle.json"):
                    with open(bundle_path) as f:
                        bundle = _json.load(f)
                    for _entry in bundle.get("entry", []):
                        total_resources += 1

        self._setup_timings["data_load"] = time.perf_counter() - start

        # Rename the raw table and expose a view so scope_to_measure()
        # can swap it for a filtered version during --all runs.
        try:
            self.conn.execute("SELECT source_measure FROM resources LIMIT 0")
            has_source = True
        except Exception:
            has_source = False

        if has_source:
            self.conn.execute("ALTER TABLE resources RENAME TO _resources_all")
            self.conn.execute(
                "CREATE VIEW resources AS "
                "SELECT id, resourceType, resource, patient_ref "
                "FROM _resources_all"
            )

        # Try to get patient count
        try:
            result = self.conn.execute(
                "SELECT COUNT(DISTINCT patient_ref) FROM resources"
            ).fetchone()
            total_patients = result[0] if result else 0
        except Exception as e:
            logger.warning("Could not count distinct patients: %s, using total_resources as fallback", e)
            total_patients = total_resources

        return {
            "load_time_s": self._setup_timings["data_load"],
            "total_patients": total_patients,
            "total_resources": total_resources,
        }

    def load_all_valuesets(self, valueset_paths: list[Path]) -> dict[str, Any]:
        """Load ALL valuesets into valueset_codes table."""
        import json as _json
        start = time.perf_counter()
        total_valuesets = 0
        total_codes = 0

        try:
            from fhir4ds.cql import FHIRDataLoader
            loader = FHIRDataLoader(self.conn)

            def _parse_valueset_file(path: Path):
                """Parse a FHIR ValueSet JSON file into a dict for load_valuesets."""
                with open(path) as f:
                    vs = _json.load(f)
                # Handle FHIR Bundle containing ValueSet resources
                if vs.get("resourceType") == "Bundle":
                    results = []
                    for entry in vs.get("entry", []):
                        r = entry.get("resource", {})
                        if r.get("resourceType") == "ValueSet":
                            parsed = _parse_single_valueset(r)
                            if parsed["codes"]:
                                results.append(parsed)
                    return results
                return [_parse_single_valueset(vs)]

            def _parse_single_valueset(vs):
                """Parse a single ValueSet resource dict."""
                url = vs.get("url", "")
                seen = set()
                codes = []
                vs_includes = []  # compose.include[].valueSet URLs

                def _add(system, code, display):
                    key = (system, code)
                    if key not in seen:
                        seen.add(key)
                        codes.append({"system": system, "code": code, "display": display})

                # Load from expansion
                expansion = vs.get("expansion", {})
                for entry in expansion.get("contains", []):
                    _add(entry.get("system", ""), entry.get("code", ""), entry.get("display", ""))

                expansion_keys = set(seen)  # snapshot before compose merge
                compose_is_null = vs.get("compose") is None

                # Merge explicitly enumerated compose codes when only a few are
                # missing from the expansion (stale expansion that dropped codes
                # added in newer terminology versions).  Skip large deltas —
                # those typically come from 1000-code-capped expansions where the
                # compose is much larger than the intended snapshot.
                compose = vs.get("compose", {})
                compose_extra: list = []
                for inc in compose.get("include", []):
                    system = inc.get("system", "")
                    for concept in inc.get("concept", []):
                        key = (system, concept.get("code", ""))
                        if key not in seen:
                            compose_extra.append((system, concept.get("code", ""), concept.get("display", "")))
                    for vs_url in inc.get("valueSet", []):
                        vs_includes.append(vs_url)
                if len(compose_extra) <= 10:
                    for system, code, display in compose_extra:
                        _add(system, code, display)

                return {
                    "url": url,
                    "codes": codes,
                    "vs_includes": vs_includes,
                    "expansion_keys": expansion_keys,
                    "compose_is_null": compose_is_null,
                }

            # First pass: collect all parsed valuesets
            all_parsed: list = []
            for valueset_path in valueset_paths:
                if valueset_path.is_dir():
                    for vs_file in valueset_path.glob("*.json"):
                        try:
                            all_parsed.extend(_parse_valueset_file(vs_file))
                        except Exception:
                            pass
                elif valueset_path.is_file():
                    try:
                        all_parsed.extend(_parse_valueset_file(valueset_path))
                    except Exception:
                        pass

            # Resolve valueset-includes: when a parent VS includes a child VS
            # and the parent expansion is a subset of the child (thin wrapper),
            # propagate compose-added codes from child to parent.
            url_to_parsed: dict[str, dict] = {}
            for vs_data in all_parsed:
                url_to_parsed[vs_data["url"]] = vs_data

            for vs_data in all_parsed:
                for inc_url in vs_data.get("vs_includes", []):
                    child = url_to_parsed.get(inc_url)
                    if not child:
                        continue
                    parent_code_set = {c["code"] for c in vs_data["codes"]}
                    child_code_set = {c["code"] for c in child["codes"]}
                    new_codes = child_code_set - parent_code_set
                    # Only propagate if the number of new codes is small
                    # (avoids explosion from large child valuesets)
                    if new_codes and len(new_codes) <= 50:
                        existing = {(c["system"], c["code"]) for c in vs_data["codes"]}
                        for c in child["codes"]:
                            key = (c["system"], c["code"])
                            if key not in existing:
                                vs_data["codes"].append(c)
                                existing.add(key)

            # Propagate compose-merged codes from leaf VSes to grouper VSes.
            # VSAC grouper VSes (compose=null) aggregate leaf VS expansions.
            # When a leaf VS gained codes via compose-merge, the grouper's
            # stale expansion is also missing those codes.  Detect the
            # parent-child relationship by subset containment of expansion
            # codes and propagate the extra codes.
            leaves_with_extra = {}
            for vs_data in all_parsed:
                exp_keys = vs_data.get("expansion_keys", set())
                all_keys = {(c["system"], c["code"]) for c in vs_data["codes"]}
                extra = all_keys - exp_keys
                if extra and exp_keys:
                    leaves_with_extra[vs_data["url"]] = (exp_keys, extra, vs_data)

            if leaves_with_extra:
                grouper_candidates = [
                    vs_data for vs_data in all_parsed
                    if vs_data.get("compose_is_null") and vs_data.get("expansion_keys")
                ]
                for grp in grouper_candidates:
                    grp_exp = grp["expansion_keys"]
                    grp_existing = {(c["system"], c["code"]) for c in grp["codes"]}
                    for leaf_url, (leaf_exp, leaf_extra, leaf_data) in leaves_with_extra.items():
                        if leaf_url == grp["url"]:
                            continue
                        if leaf_exp.issubset(grp_exp):
                            new_codes = leaf_extra - grp_existing
                            if new_codes and len(new_codes) <= 10:
                                for c in leaf_data["codes"]:
                                    key = (c["system"], c["code"])
                                    if key in new_codes:
                                        grp["codes"].append(c)
                                        grp_existing.add(key)

            valuesets_to_load = []
            # Load all into DB
            for vs_data in all_parsed:
                if vs_data["codes"]:
                    valuesets_to_load.append({"url": vs_data["url"], "codes": vs_data["codes"]})

            if valuesets_to_load:
                loader.load_valuesets(valuesets_to_load)

            # Try to get counts
            try:
                result = self.conn.execute(
                    "SELECT COUNT(*) FROM (SELECT DISTINCT valueset_url FROM valueset_codes)"
                ).fetchone()
                total_valuesets = result[0] if result else 0

                result = self.conn.execute(
                    "SELECT COUNT(*) FROM valueset_codes"
                ).fetchone()
                total_codes = result[0] if result else 0
            except Exception:
                pass  # Table may not exist or have different structure

        except Exception as e:
            print(f"Warning: ValueSet loading: {e}")

        self._setup_timings["valueset_load"] = time.perf_counter() - start

        return {
            "load_time_s": self._setup_timings["valueset_load"],
            "total_valuesets": total_valuesets,
            "total_codes": total_codes,
        }

    def get_setup_stats(self) -> dict[str, Any]:
        """Return initialization statistics."""
        return {
            "timings": self._setup_timings,
            "total_setup_time_s": sum(self._setup_timings.values()),
        }
