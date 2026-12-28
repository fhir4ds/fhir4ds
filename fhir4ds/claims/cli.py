"""CLI for claims ingestion: preflight, convert, status (AMUX-314)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from .convert import (
    PROVENANCE_EXTENSION_URL,
    RESOURCE_ORDER,
    SOURCE_VALUE_EXTENSION_URL,
    ConversionError,
    convert_tables,
)
from .lifecycle import ClaimVersion, active_state
from .mapping import load_mapping_file
from .sources import FileProvider, PostgresProvider, fetch_tables, provider_from_spec

if TYPE_CHECKING:  # imported for a return annotation only: enrichment stays optional
    from fhir4ds.enrichment.records import EnrichmentRun

_NDJSON_TYPES = RESOURCE_ORDER
#: The other owned artifacts of an enriched conversion (AMUX-315).
_ENRICHMENT_FILES = ("enrichment_run.json", "conceptmap.json")
_STATE_COLUMNS = (
    "claim_id",
    "version",
    "status",
    "resource_id",
    "mapping_id",
    "source_system",
    "source_kind",
)
_LEGACY_STATE_ERROR = (
    "Legacy claims ingestion data lacks complete claim versions or coverage identity. "
    "Replay the retained source deliveries into a fresh claims database with this "
    "converter. The existing database was not modified."
)


def configure_parser(parser: argparse.ArgumentParser) -> None:
    sub = parser.add_subparsers(dest="claims_command")

    preflight = sub.add_parser("preflight", help="Run diagnostics over a mapped claims feed")
    _add_mapping(preflight)
    preflight.add_argument("--db", default=None, help="DuckDB database file containing source tables")

    convert = sub.add_parser("convert", help="Deterministically convert a claims feed to FHIR R4")
    _add_mapping(convert)
    convert.add_argument("--out", required=True, help="output directory for NDJSON")
    convert.add_argument(
        "--load",
        action="store_true",
        help="load the produced NDJSON through FHIRDataLoader after writing it",
    )
    convert.add_argument(
        "--db", default=None, help="DuckDB database file for --load (default: in-memory)"
    )
    convert.add_argument(
        "--enrich",
        action="store_true",
        help="run terminology enrichment (AMUX-315) over the converted resources: source "
        "codings are preserved, auto-enriched targets are added with provenance, and "
        "every other outcome joins the conversion report as a MEDIUM/LOW finding",
    )
    convert.add_argument(
        "--enrich-policy",
        default=None,
        help="JSON file with the enrichment policy for --enrich (catalogue, "
        "automatic_max_targets, resolve_mode)",
    )
    convert.add_argument(
        "--no-normalize-formats",
        action="store_true",
        help="with --enrich: send codes exactly as written instead of normalizing "
        "undotted ICD-10-CM and non-5-4-2 NDC spellings for lookup",
    )
    convert.add_argument(
        "--terminology-db",
        default=None,
        help="medterm4ds terminology DuckDB file (required with --enrich)",
    )
    convert.add_argument(
        "--no-preflight",
        action="store_true",
        help="omit advisory preflight findings (blocking checks still run)",
    )

    status = sub.add_parser("status", help="Show active claim state from a loaded run")
    status.add_argument("--db", required=True, help="DuckDB database file")


def _add_mapping(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("mapping", nargs="?", help="path to a JSON or YAML mapping config")
    group.add_argument("--mapping", dest="mapping_option", help="path to mapping config")


def _mapping_path(args: argparse.Namespace) -> str:
    return args.mapping or getattr(args, "mapping_option", None)


def run(args: argparse.Namespace) -> int:
    import duckdb

    try:
        if args.claims_command == "preflight":
            return _run_preflight(args)
        if args.claims_command == "convert":
            # DuckDB creates its own database and WAL files. For this CLI command
            # set private creation permissions, including the WAL, and restore
            # the caller's process umask on every exit path.
            previous_umask = os.umask(0o077)
            try:
                return _run_convert(args)
            finally:
                os.umask(previous_umask)
        if args.claims_command == "status":
            return _run_status(args)
    except (ValueError, OSError, duckdb.Error) as exc:
        print(f"claims: {exc}", file=sys.stderr)
        return 2 if _is_invalid_input(exc) else 1
    return 2


#: A path the user named that cannot be what the command needs.
_INPUT_PATH_ERRORS = (FileNotFoundError, NotADirectoryError, IsADirectoryError)


def _is_invalid_input(exc: BaseException) -> bool:
    import duckdb

    """Exit 2 is for invalid command-line or config input; a failure of the run
    itself (a completed preflight with findings, a full disk) keeps exit 1."""
    if isinstance(exc, OSError) and not isinstance(exc, _INPUT_PATH_ERRORS):
        return False
    if isinstance(exc, duckdb.IOException):
        # A read or write that failed while the command ran (a full disk, an
        # unreadable database) is a run failure, not something the user typed.
        return False
    return True


def _connection(args: argparse.Namespace):
    import duckdb

    db = getattr(args, "db", None)
    if db and getattr(args, "load", False):
        # This explicitly chosen destination will contain claims data. Existing
        # database files need the same permissions as newly created ones.
        for path in (Path(db), Path(f"{db}.wal")):
            if path.is_file():
                os.chmod(path, 0o600)
    return duckdb.connect(db) if db else duckdb.connect()


def _run_preflight(args: argparse.Namespace) -> int:
    import duckdb

    from .preflight import run_preflight

    mapping = load_mapping_file(_mapping_path(args))
    provider = provider_from_spec(mapping.source)
    db = getattr(args, "db", None)
    con = duckdb.connect(db, read_only=True) if db else duckdb.connect()
    try:
        report = run_preflight(con, provider, mapping)
    finally:
        con.close()
    print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    return 0 if report.ok else 1


def _enrichment_policy(args: argparse.Namespace):
    """``(policy, policy_data)``: medterm4ds's policy and the validated JSON it came from,
    both None without --enrich. An invalid one stops the conversion here (WP-69: the
    strategy lists live in the JSON, not in medterm4ds's policy model)."""
    from fhir4ds.enrichment.normalize import policy_from_dict

    if not getattr(args, "enrich", False):
        if getattr(args, "enrich_policy", None):
            raise ConversionError("--enrich-policy needs --enrich")
        return None, None
    if not args.terminology_db:
        raise ConversionError("--enrich needs --terminology-db (a medterm4ds terminology database)")
    try:
        policy_data = _read_policy(args.enrich_policy) if args.enrich_policy else None
        policy = policy_from_dict(policy_data) if policy_data is not None else None
    except ValueError as exc:
        raise ConversionError(f"invalid enrichment policy: {exc}") from exc
    return policy, policy_data


def _enrich(resources: list, args: argparse.Namespace, policy, policy_data) -> EnrichmentRun:
    """Terminology enrichment over the converted resources, in place (AMUX-315).

    ``policy_data`` is the validated policy object: the strategy lists it names are
    fhir4ds-side settings (WP-69) that medterm4ds's policy model does not carry.
    """
    from fhir4ds.enrichment.apply import enrich_resources
    from fhir4ds.enrichment.service import (
        MedtermEnricher,
        MedtermStrategyEngine,
        open_terminology_engine,
    )

    engine = open_terminology_engine(args.terminology_db)
    return enrich_resources(
        resources,
        MedtermEnricher(engine, policy=policy),
        normalize_formats=not args.no_normalize_formats,
        policy_data=policy_data,
        strategy_engine=MedtermStrategyEngine(engine),
    )


def _read_policy(path: str) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ConversionError("the enrichment policy must be a JSON object")
    return data


def _enrichment_artifacts(enrichment: EnrichmentRun) -> list[tuple[str, str]]:
    """The enrichment artifacts of one enriched conversion, as (name, text) to stage."""
    from fhir4ds.enrichment.concept_map import build_concept_map

    return [
        (
            "enrichment_run.json",
            json.dumps(enrichment.to_dict(), indent=2, sort_keys=True) + "\n",
        ),
        (
            "conceptmap.json",
            json.dumps(build_concept_map(enrichment), indent=2, sort_keys=True) + "\n",
        ),
    ]


def _run_convert(args: argparse.Namespace) -> int:
    from .preflight import run_preflight

    mapping = load_mapping_file(_mapping_path(args))
    provider = provider_from_spec(mapping.source)
    _validate_output_inputs(args, provider)
    enrichment_policy, enrichment_policy_data = _enrichment_policy(args)  # refused here, first
    con = _connection(args)
    try:
        # Preflight and conversion use exactly the same normalized input rows.
        rows = fetch_tables(con, provider, mapping)
        preflight = run_preflight(con, provider, mapping, rows_by_table=rows)
        if not preflight.ok:
            print(json.dumps(preflight.to_dict(), indent=2, sort_keys=True), file=sys.stderr)
            return 1
        result = convert_tables(rows, mapping)
        if args.enrich:
            from fhir4ds.enrichment.findings import to_claims_findings

            enrichment = _enrich(result.resources, args, enrichment_policy, enrichment_policy_data)
            result.findings.extend(to_claims_findings(enrichment, feed=mapping.source_system))
        if not args.no_preflight:
            known = {finding.id for finding in result.findings}
            result.findings.extend(
                finding for finding in preflight.findings if finding.id not in known
            )
        if any(finding.severity in ("CRITICAL", "HIGH") for finding in result.findings):
            print(result.report(mapping).to_json(), file=sys.stderr)
            return 1

        # Close the source attachment before opening the local write transaction.
        if isinstance(provider, PostgresProvider):
            provider.detach(con)
        out_dir = Path(args.out)
        report = result.report(mapping, output_dir=str(out_dir))
        # The enrichment artifacts are owned destinations of the same publication:
        # staged with the resources, committed and rolled back with them. A plain
        # conversion stages none, so a previous enriched run's files are removed.
        extra = _enrichment_artifacts(enrichment) if args.enrich else []

        if args.load:
            from fhir4ds.cql.loader.fhir_loader import FHIRDataLoader

            # FHIRDataLoader performs delete-before-insert and processes each
            # file separately. One transaction protects all resource types,
            # accumulated provenance and the claims state when a later step fails.
            con.execute("BEGIN TRANSACTION")
            try:
                loader = FHIRDataLoader(con)
                _ensure_active_state(con)
                _merge_provenance(con, result.resources, mapping)
                if not _valid_resources(result.resources):
                    con.execute("ROLLBACK")
                    return 1
                _write_active_state(con, result.active_state)
                total = _materialize_and_load(out_dir, result.resources, report, loader,
                                              commit=lambda: con.execute("COMMIT"),
                                              extra=extra)
            except BaseException:
                con.execute("ROLLBACK")
                raise
            print(json.dumps({"loaded_resources": total}, indent=2))
        else:
            if not _valid_resources(result.resources):
                return 1
            _materialize_and_load(out_dir, result.resources, report, extra=extra)
        print(report.to_json())
        return 0
    finally:
        con.close()


def _valid_resources(resources: list[dict]) -> bool:
    from fhir4ds.operations import validate_resource

    failures = []
    seen = set()
    for resource in resources:
        identity = (resource["resourceType"], resource.get("id"))
        verdict = validate_resource(resource)
        if not verdict.ok or not verdict.valid:
            failures.append((*identity, verdict.to_dict()))
        if identity in seen:
            failures.append((*identity, {"error": "duplicate generated resource identity"}))
        seen.add(identity)
    if failures:
        print(
            json.dumps({"validation_failures": failures[:20], "count": len(failures)}, indent=2),
            file=sys.stderr,
        )
    return not failures


def _validate_output_inputs(args, provider) -> None:
    """Prevent publication from replacing an input file, database or configuration."""
    protected = [Path(_mapping_path(args))]
    if args.db:
        protected.extend((Path(args.db), Path(f"{args.db}.wal")))
    if isinstance(provider, FileProvider):
        protected.extend(Path(value) for value in provider.table_map.values())
    for option in ("terminology_db", "enrich_policy"):
        if getattr(args, option, None):
            protected.append(Path(getattr(args, option)))
    output = Path(args.out)
    names = (
        [f"{kind}.ndjson" for kind in _NDJSON_TYPES]
        + ["conversion_report.json", "enrichment_run.json", "conceptmap.json"]
    )
    for destination in (output / name for name in names):
        for source in protected:
            if destination.resolve() == source.resolve() or (
                destination.exists() and source.exists() and destination.samefile(source)
            ):
                raise ConversionError(f"output destination aliases an input: {destination}")


@contextmanager
def _publication_lock(out_dir):
    lock = out_dir / ".claims-publication"
    try:
        lock.mkdir(mode=0o700)
    except FileExistsError:
        raise ConversionError(f"another publication or recovery is pending at {lock}") from None
    try:
        yield lock
    finally:
        # Keep any remaining backups after an interrupted restoration.
        try:
            if not any(lock.iterdir()):
                lock.rmdir()
        except OSError as exc:
            print(f"claims publication cleanup pending at {lock}: {exc}", file=sys.stderr)


def _materialize_and_load(out_dir, resources, report, loader=None, commit=None, extra=()) -> int:
    """Stage the current delivery privately and load only its manifest.

    ``extra`` are further owned destinations as (name, text): they are staged and
    published with the resources and the report. Every owned name is a destination
    even when this delivery stages none for it: a stale file of an earlier run is
    then replaced (removed), never left next to newer resources.
    """
    _prepare_private_dir(out_dir)
    with _publication_lock(out_dir) as backup, TemporaryDirectory(prefix=".claims-", dir=out_dir, ignore_cleanup_errors=True) as staging:
        stage = Path(staging)
        paths = []
        for rtype in _NDJSON_TYPES:
            typed = [r for r in resources if r["resourceType"] == rtype]
            if not typed:
                continue
            path = stage / f"{rtype}.ndjson"
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                for resource in typed:
                    fh.write(json.dumps(resource, separators=(",", ":"), allow_nan=False))
                    fh.write("\n")
            os.chmod(path, 0o600)
            paths.append(path)
        report_path = stage / "conversion_report.json"
        report_path.write_text(report.to_json(), encoding="utf-8")
        os.chmod(report_path, 0o600)
        extra_paths = []
        for name, text in extra:
            path = stage / name
            path.write_text(text, encoding="utf-8")
            os.chmod(path, 0o600)
            extra_paths.append(path)
        # NDJSON already exists before loading. Never re-read the previous
        # output directory, even if paths for a resource type are absent here.
        total = sum(loader.load_ndjson(path, strict=True) for path in paths) if loader else 0
        destinations = [out_dir / f"{kind}.ndjson" for kind in _NDJSON_TYPES]
        destinations.append(out_dir / report_path.name)
        destinations.extend(out_dir / name for name in _ENRICHMENT_FILES)
        for destination in destinations:
            if destination.is_symlink() or (destination.exists() and not destination.is_file()):
                raise ConversionError(f"output destination is not a regular file: {destination}")
        moved = []
        published = []
        pending = backup / "pending"
        pending.touch(mode=0o600)
        try:
            for destination in destinations:
                if destination.exists():
                    os.replace(destination, backup / destination.name)
                    moved.append(destination)
            for path in [*paths, report_path, *extra_paths]:
                destination = out_dir / path.name
                os.replace(path, destination)
                published.append(destination)
            if commit is not None:
                commit()
        except BaseException:
            from fhir4ds.enrichment.publish import rollback_publication

            # The pending marker and the lock directory stay: the next run
            # recovers from the backups that could not be put back.
            if not rollback_publication("claims", backup, published, moved):
                pending.unlink()
            raise
        try:
            pending.unlink()
        except OSError as exc:
            print(f"claims publication cleanup pending at {backup}: {exc}", file=sys.stderr)
        for destination in moved:
            try:
                (backup / destination.name).unlink()
            except OSError as exc:
                print(f"claims publication cleanup pending at {backup}: {exc}", file=sys.stderr)
        return total


def _provenance(resource: dict) -> list[dict]:
    return [
        ext for ext in resource.get("extension", []) if ext.get("url") == PROVENANCE_EXTENSION_URL
    ]


def _provenance_values(extension: dict) -> dict:
    return {entry["url"]: entry.get("valueString") for entry in extension["extension"]}


def _merge_provenance(con, resources: list[dict], mapping=None) -> None:
    """Accumulate entire delivery/record associations on re-delivered resources."""
    by_identity = {(r["id"], r["resourceType"]): r for r in resources}
    if not by_identity:
        return
    rows = con.execute(
        "SELECT id, resourceType, resource FROM resources "
        "WHERE id IN (SELECT unnest(?::VARCHAR[]))",
        [sorted({key[0] for key in by_identity})],
    ).fetchall()
    seen = set()
    for rid, rtype, raw in rows:
        identity = (rid, rtype)
        if identity not in by_identity:
            continue
        if identity in seen:
            raise ConversionError(f"multiple existing resources share generated id {rtype}/{rid}")
        seen.add(identity)
        resource = by_identity[identity]
        previous = json.loads(raw)
        old = _provenance(previous)
        new = _provenance(resource)
        # Hash identities are namespaced by mapping and source. A resource
        # without matching provenance can be a collision with unrelated data.
        namespace = ("mapping-id", "source-system")
        if (
            not old
            or not new
            or any(
                any(
                    _provenance_values(entry).get(key) != _provenance_values(new[0]).get(key)
                    for key in namespace
                )
                for entry in old
            )
        ):
            raise ConversionError(
                f"existing resource {rtype}/{rid} has different claims provenance"
            )
        if mapping is not None and rtype == "ExplanationOfBenefit":
            missing = []
            source_kind = _provenance_values(new[0]).get("claim-source-kind")
            if source_kind == "medical_header":
                for field, table in (("item", "medical_line"), ("diagnosis", "diagnosis"),
                                     ("procedure", "procedure")):
                    if previous.get(field) and table not in mapping.tables:
                        missing.append(table)
            if "eligibility" not in mapping.tables and previous.get("insurance") != resource.get("insurance"):
                missing.append("eligibility")
            if "provider" not in mapping.tables and (previous.get("careTeam") != resource.get("careTeam")
                    or previous.get("provider") != resource.get("provider")):
                missing.append("provider")
            if missing:
                raise ConversionError(f"incomplete replacement of {rtype}/{rid}: supply {', '.join(missing)}; "
                                      "partial claim-version updates are unsupported")
        _preserve_entity_details(resource, previous)
        serialized_new = {json.dumps(ext, sort_keys=True) for ext in new}
        historical = {json.dumps(ext, sort_keys=True): ext for ext in old}
        resource.setdefault("extension", []).extend(
            historical[key] for key in sorted(historical.keys() - serialized_new)
        )


def _preserve_entity_details(resource: dict, previous: dict) -> None:
    """Retain known entity facts when a claim-only delivery supplies references."""
    kind = resource["resourceType"]
    if kind not in ("Patient", "Organization", "Practitioner"):
        return

    # Only converter-authored fields are carried forward. An explicitly
    # supplied value replaces the old value, including identifier updates
    # within the same coding system. Source-value extensions represent
    # explicitly supplied values that could not be mapped to a FHIR element.
    def source_fields(entity: dict) -> dict:
        return {
            _provenance_values(ext)["field"]: ext
            for ext in entity.get("extension", [])
            if ext.get("url") == SOURCE_VALUE_EXTENSION_URL
        }

    supplied = source_fields(resource)
    fields = ("gender", "birthDate", "deceasedDateTime") if kind == "Patient" else ("name",)
    for field in fields:
        if field in previous and field not in resource and field not in supplied:
            resource[field] = previous[field]
    identifiers = resource.setdefault("identifier", [])
    systems = {identifier.get("system") for identifier in identifiers}
    identifiers.extend(
        identifier
        for identifier in previous.get("identifier", [])
        if identifier.get("system") not in systems
    )
    for field, ext in source_fields(previous).items():
        if field not in supplied and field not in resource:
            resource.setdefault("extension", []).append(ext)


def _ensure_active_state(con) -> None:
    """Initialize namespaced state, rejecting legacy lossy claim artifacts."""
    exists = con.execute(
        "SELECT count(*) FROM information_schema.tables WHERE table_catalog=current_database() "
        "AND table_schema=current_schema() AND table_name='claims_active_state'"
    ).fetchone()[0]
    if exists:
        cols = tuple(
            row[1] for row in con.execute("PRAGMA table_info('claims_active_state')").fetchall()
        )
        if cols != _STATE_COLUMNS and (
            cols != _STATE_COLUMNS[:4]
            or con.execute("SELECT count(*) FROM claims_active_state").fetchone()[0]
        ):
            raise ConversionError(_LEGACY_STATE_ERROR)
        con.execute("DROP TABLE claims_active_state")

    recovered = _recovered_active_state(con)
    con.execute(
        "CREATE TABLE claims_active_state (claim_id VARCHAR, version VARCHAR NOT NULL, "
        "status VARCHAR NOT NULL, resource_id VARCHAR NOT NULL, mapping_id VARCHAR, "
        "source_system VARCHAR, source_kind VARCHAR, "
        "PRIMARY KEY (mapping_id, source_system, source_kind, claim_id))"
    )
    if recovered:
        columns = list(zip(*(
            (v.claim_id, v.version, v.status, v.resource_id,
             v.mapping_id, v.source_system, v.source_kind) for v in recovered
        )))
        con.execute(
            "INSERT INTO claims_active_state SELECT "
            "unnest(?::VARCHAR[]), unnest(?::VARCHAR[]), unnest(?::VARCHAR[]), "
            "unnest(?::VARCHAR[]), unnest(?::VARCHAR[]), unnest(?::VARCHAR[]), unnest(?::VARCHAR[])",
            [list(column) for column in columns],
        )


def _recovered_active_state(con) -> list[ClaimVersion]:
    # A database with past generated EOBs can lack the table (e.g. NDJSON was
    # loaded separately). Recover versions only from explicit claim provenance.
    existing = con.execute(
        "SELECT r.resource FROM resources r WHERE r.resourceType='ExplanationOfBenefit' "
        "AND EXISTS (SELECT 1 FROM json_each(r.resource, '$.extension') e "
        "WHERE json_extract_string(e.value, '$.url') = ?)",
        [PROVENANCE_EXTENSION_URL],
    ).fetchall()
    groups: dict[tuple, list[ClaimVersion]] = {}
    versions_seen = set()
    for (raw,) in existing:
        resource = json.loads(raw)
        values = _provenance_values(_provenance(resource)[0])
        if not all(
            values.get(key)
            for key in (
                "mapping-id",
                "source-system",
                "claim-source-kind",
                "claim-id",
                "claim-version",
            )
        ):
            raise ConversionError(_LEGACY_STATE_ERROR)
        version = ClaimVersion(
            values["claim-id"],
            values["claim-version"],
            resource["status"],
            resource["id"],
            source_kind=values["claim-source-kind"],
            mapping_id=values["mapping-id"],
            source_system=values["source-system"],
        )
        identity = (*_claim_key(version), version.version)
        if identity in versions_seen:
            raise ConversionError(f"duplicate generated claim version {version.resource_id}")
        versions_seen.add(identity)
        groups.setdefault(_claim_key(version), []).append(version)
    return [active_state(versions) for versions in groups.values()]


def _claim_key(version: ClaimVersion) -> tuple[str, str, str, str]:
    return version.mapping_id, version.source_system, version.source_kind, version.claim_id


def _write_active_state(con, versions: list[ClaimVersion]) -> None:
    """Merge state over delivered versions; older deliveries cannot demote it."""
    if not versions:
        return
    namespaces = {(v.mapping_id, v.source_system) for v in versions}
    prior = {}
    for mapping_id, source_system in namespaces:
        rows = con.execute(
            "SELECT claim_id, version, status, resource_id, source_kind FROM claims_active_state "
            "WHERE mapping_id = ? AND source_system = ?",
            [mapping_id, source_system],
        ).fetchall()
        for claim, version, status, resource, source_kind in rows:
            previous = ClaimVersion(
                claim, version, status, resource, source_kind, mapping_id, source_system
            )
            prior[_claim_key(previous)] = previous
    changes = []
    for v in versions:
        previous = prior.get(_claim_key(v))
        if previous and v.sort_key[0] == previous.sort_key[0] and v.version != previous.version:
            raise ConversionError(f"claim {v.claim_id!r} has ambiguous numeric version spellings")
        if previous is None or v.sort_key >= previous.sort_key:
            changes.append(
                [
                    v.claim_id,
                    v.version,
                    v.status,
                    v.resource_id,
                    v.mapping_id,
                    v.source_system,
                    v.source_kind,
                ]
            )
    if changes:
        con.executemany(
            "INSERT INTO claims_active_state VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (mapping_id, source_system, source_kind, claim_id) DO UPDATE SET "
            "version=excluded.version, status=excluded.status, resource_id=excluded.resource_id",
            changes,
        )


def _run_status(args: argparse.Namespace) -> int:
    import duckdb

    if not args.db or not Path(args.db).is_file():
        print(f"database file not found: {args.db}", file=sys.stderr)
        return 2
    con = duckdb.connect(args.db, read_only=True)
    try:
        cols = tuple(
            row[1] for row in con.execute("PRAGMA table_info('claims_active_state')").fetchall()
        )
        if cols != _STATE_COLUMNS:
            raise ConversionError(_LEGACY_STATE_ERROR)
        rows = con.execute(
            "SELECT claim_id, version, status, resource_id, mapping_id, source_system, source_kind "
            "FROM claims_active_state ORDER BY claim_id, mapping_id, source_system, source_kind"
        ).fetchall()
        expected = {(v.claim_id, v.version, v.status, v.resource_id, v.mapping_id, v.source_system, v.source_kind)
                    for v in _recovered_active_state(con)}
        stale = set(rows) != expected
    except (duckdb.Error, ConversionError) as exc:
        # Not a claims database, or one an earlier converter wrote: invalid input.
        print(f"claims_active_state in {args.db}: {exc}", file=sys.stderr)
        return 2
    finally:
        con.close()
    if stale:
        print(
            f"claims_active_state in {args.db} is stale; reconcile with the next "
            "claims convert --load",
            file=sys.stderr,
        )
        return 1
    print(json.dumps([list(map(str, r)) for r in rows], indent=2))
    return 0


def _prepare_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)


__all__ = ["configure_parser", "run"]
