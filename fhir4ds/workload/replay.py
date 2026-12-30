"""Replay a proposed data change against a workload and compare population flags (plan §5.6).

A **baseline run** evaluates the workload on the ORIGINAL snapshot with the
conformance-harness shape (``CQLToSQLTranslator`` +
``prepare_population_metadata`` + ``translate_library_to_population_sql``)
and records per-patient population flags. A **replay** applies a proposed
change — a JSON file of resource edits in a small, explicit vocabulary — to
a SCRATCH copy in an attached in-memory database, for one patient at a time,
and compares the flags before and after. The snapshot file is opened
read-only and never written.

States written per finding: ``potential`` (the finding may matter and no
change was proposed), ``replay_confirmed`` (a flag moved), ``no_change``
(no flag moved) and ``undetermined`` (an edit outside the vocabulary, or a
failed evaluation; the reason is recorded, never defaulted).

The edit vocabulary (``EDIT_OPS``):

``set_field``      replace a field value: ``resource``, ``path``, ``value``
``add_coding``     append a coding to a CodeableConcept: ``resource``, ``path``, ``coding``
``delete_field``   delete a field: ``resource``, ``path``
``add_resource``   add a resource that must not exist: ``resource`` (a FHIR resource)
``remove_resource`` remove a resource that must exist: ``resource``
``add_field``      add ONE absent field: ``resource``, ``path``, ``value``
                   (the field must be absent, its parent present; the value is
                   validated against the field's FHIR type; FHIR4-191)

``resource`` is ``Type/id``. Anything else — an unknown op, a missing or
unknown key, a wrong type, a path or resource that is not there — is an
edit outside the vocabulary and yields ``undetermined``.
"""

from __future__ import annotations

import hashlib
import json
import typing as _t
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from ..sources.base import quote_identifier as quote_sql_identifier
from ..sources.base import quote_sql_literal
from .contract import WorkloadContract
from .extract import extract_workload, iter_nodes
from .field_values import FieldValueError, validate_field_value
from .identity import (
    IdentityError,
    LibraryLoader,
    WorkloadIdentity,
    file_snapshot_identity,
    population_definitions,
    verify_identity,
)

if _t.TYPE_CHECKING:
    from ..cql.parser.ast_nodes import ASTNode, Library
    from ..cql.translator.context import LibraryInfo

__all__ = [
    "EDIT_OPS",
    "REPLAY_STATES",
    "EditError",
    "IdentityError",
    "IMPACTS_SCHEMA_VERSION",
    "LibraryLoader",
    "PopulationRun",
    "ReplayError",
    "ReplayFinding",
    "ReplayResult",
    "load_valueset_resources",
    "read_edits",
    "referenced_valueset_urls",
    "run_baseline",
    "run_replay",
]

#: ``add_field`` is appended LAST (FHIR4-191): the existing order is pinned
EDIT_OPS = ("set_field", "add_coding", "delete_field", "add_resource", "remove_resource", "add_field")
#: schema 2 wraps the per-id mapping of schema 1 (``{finding_id: {state, before,
#: after[, error]}}``, which had no version key) in ``{schema_version, identity,
#: impacts, confirmed, counts}`` and adds keys BESIDE the four legacy ones in
#: every item; ``ReplayResult.measure_impacts()`` still returns the legacy mapping
IMPACTS_SCHEMA_VERSION = "2"
#: ``confirmation`` of a version-2 impact item
CONFIRMATIONS = (
    "confirmed", "not_confirmed_no_change", "flags_changed_not_as_predicted",
    "not_confirmable_by_this_operation", "not_applied",
)
REPLAY_STATES = ("potential", "replay_confirmed", "no_change", "undetermined")

_OP_KEYS: dict[str, frozenset[str]] = {
    "set_field": frozenset({"op", "resource", "path", "value"}),
    "add_coding": frozenset({"op", "resource", "path", "coding"}),
    "delete_field": frozenset({"op", "resource", "path"}),
    "add_resource": frozenset({"op", "resource"}),
    "remove_resource": frozenset({"op", "resource"}),
    "add_field": frozenset({"op", "resource", "path", "value"}),
}
_SNAPSHOT = "fhir4ds_replay_snapshot"
#: The ONE relation everything in a session reads and writes: the name the
#: translated population SQL reads (``resources``, patient column ``patient_ref``
#: — the layout ``FHIRDataLoader`` writes), the ``resolve()`` macro's table and
#: the scratch copy. The selected snapshot table is exposed under it (PR119-R05).
_RELATION = "resources"
_RELATION_SQL = quote_sql_identifier(_RELATION)


class EditError(ValueError):
    """An edit outside the vocabulary (or naming something the snapshot lacks)."""


class ReplayError(RuntimeError):
    """The baseline run itself failed; nothing can be replayed without it."""


@dataclass(frozen=True)
class PopulationRun:
    """Per-patient population flags of one evaluation of the workload.

    ``populations`` are the labels; ``flags[patient_id][label]`` is a plain
    Boolean. A patient the evaluation returned no row for is absent, never
    defaulted. ``identity`` is the envelope of what the run was computed from
    (workload, contract, snapshot, terminology, populations, parameters): an
    assessment accepts the flags only when it shares that identity
    (``assess_workload``), so a baseline of another snapshot is refused, never
    carried as current membership (PR119-R08)."""

    identity: WorkloadIdentity
    populations: tuple[str, ...]
    flags: dict[str, dict[str, bool]]

    def to_dict(self) -> dict[str, _t.Any]:
        return {
            "identity": self.identity.to_dict(),
            "populations": list(self.populations),
            "flags": {pid: dict(self.flags[pid]) for pid in sorted(self.flags)},
        }

    @classmethod
    def from_dict(cls, data: _t.Mapping[str, _t.Any]) -> PopulationRun:
        """Read a baseline mapping; one without an envelope (written before
        PR119-R08), or whose rows do not carry exactly its labels, is an
        :class:`IdentityError` / ``ValueError`` naming what is wrong."""
        if not isinstance(data, _t.Mapping):
            raise ValueError(f"not a population run: {data!r}")
        identity = WorkloadIdentity.from_dict(data.get("identity"), artifact="population run")
        try:
            populations = tuple(str(p) for p in data["populations"])
            flags = {
                str(pid): {str(label): _flag(value) for label, value in row.items()}
                for pid, row in data["flags"].items()
            }
        except (KeyError, TypeError, AttributeError) as exc:
            raise ValueError(f"not a population run: {exc!r}") from exc
        labels = identity.populations or {}
        if sorted(populations) != sorted(labels):
            raise IdentityError(
                f"the population run's labels {sorted(populations)!r} are not the labels of its own "
                f"identity envelope {sorted(labels)!r}"
            )
        for pid, row in flags.items():
            if sorted(row) != sorted(populations):
                raise ValueError(
                    f"population_flags for patient {pid!r} carries {sorted(row)!r}, not exactly the "
                    f"population labels {sorted(populations)!r}"
                )
        return cls(identity, populations, flags)


def _flag(value: _t.Any) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"population flag {value!r} is not a Boolean")
    return value


@dataclass(frozen=True)
class ReplayFinding:
    """What replay needs to know about a finding.

    ``potential`` is the report's relevance for THIS workload (the finding's
    ``workloads`` projection has a ``potential`` item for it)."""

    finding_id: str
    patient_id: str | None
    potential: bool


@dataclass(frozen=True)
class ReplayResult:
    baseline: PopulationRun
    #: ``finding_id -> {state, before, after[, error]}``, the report's ``measure_impacts``
    impacts: dict[str, dict[str, _t.Any]]
    #: per id, the keys schema 2 ADDS beside the legacy four (``ReplayResult.to_dict``):
    #: ``source`` (``finding`` | ``candidate``), ``category``, ``edit_basis``,
    #: ``predicted``, ``changed``, ``confirmation``, ``sufficiency``
    details: dict[str, dict[str, _t.Any]] = field(default_factory=dict)

    def measure_impacts(self) -> dict[str, dict[str, _t.Any]]:
        """The legacy mapping (schema 1): ONLY ``state``, ``before``, ``after``
        and ``error``. Unchanged by schema 2 (FHIR4-191)."""
        return {key: dict(item) for key, item in self.impacts.items()}

    def to_dict(self) -> dict[str, _t.Any]:
        """The version-2 impacts file. Every item carries the legacy keys with
        the values ``measure_impacts()`` gives, then the added keys. ``confirmed``
        and ``counts.confirmed.as_predicted`` hold ONLY the items whose
        ``confirmation`` is ``confirmed``: a replay moved a flag, and for a
        candidate exactly as the proposal predicted. The three ``counts``
        objects each count their own category; nothing is summed across them."""
        items: dict[str, dict[str, _t.Any]] = {}
        for key in sorted(self.impacts):
            item = dict(self.impacts[key])
            item["source"] = "finding"
            # a result built with the two-argument constructor has no details: its
            # items are then the legacy keys and the defaults of the added ones
            details = self.details.get(key, {})
            item.update({name: value for name, value in details.items() if name != "ops_proposed"})
            item["replayed"] = bool(details.get("ops_proposed", False))  # an operation was applied
            items[key] = item
        confirmed = [key for key, item in items.items() if item.get("confirmation") == "confirmed"]
        candidates = [key for key, item in items.items() if item["source"] == "candidate"]
        return {
            "schema_version": IMPACTS_SCHEMA_VERSION,
            "identity": self.baseline.identity.to_dict(),
            "impacts": items,
            "confirmed": confirmed,
            "counts": {
                "observed": {"findings_or_candidates": len(items) - len(candidates)},
                "candidate": {
                    "proposed": sum(1 for key in candidates if items[key]["replayed"]),
                    "not_proposed": sum(1 for key in candidates if not items[key]["replayed"]),
                },
                "confirmed": {
                    "as_predicted": len(confirmed),
                    "no_change": sum(1 for item in items.values() if item["state"] == "no_change"),
                    "undetermined": sum(1 for item in items.values() if item["state"] == "undetermined"),
                },
            },
        }


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------
def read_edits(data: _t.Any) -> dict[str, list[dict[str, _t.Any]]]:
    """``[{"finding_id": ..., "ops": [...]}]`` -> ``{finding_id: [ops]}``.

    Malformed structure is a ``ValueError``; the ops themselves are validated
    per finding by ``run_replay`` (an op outside the vocabulary is a state,
    not a failed run)."""
    if not isinstance(data, list):
        raise ValueError("edits must be a JSON list of {finding_id, ops} objects")
    edits: dict[str, list[dict[str, _t.Any]]] = {}
    for index, item in enumerate(data):
        if not isinstance(item, dict) or not isinstance(item.get("finding_id"), str) \
                or not isinstance(item.get("ops"), list):
            raise ValueError(f"edits[{index}] must be an object with a string finding_id and a list ops")
        if item["finding_id"] in edits:
            raise ValueError(f"edits name finding {item['finding_id']!r} twice")
        edits[item["finding_id"]] = list(item["ops"])
    return edits


def load_valueset_resources(paths: _t.Sequence[Path]) -> list[dict[str, _t.Any]]:
    """ValueSet resources from JSON files, NDJSON files or directories of either."""
    resources: list[dict[str, _t.Any]] = []
    for path in paths:
        if not path.exists():
            raise FileNotFoundError(f"no such ValueSet file or directory: {path}")
        files = sorted(path.glob("*.json")) + sorted(path.glob("*.ndjson")) if path.is_dir() else [path]
        for file in files:
            text = file.read_text(encoding="utf-8")
            for line in (text.splitlines() if file.suffix == ".ndjson" else [text]):
                if not line.strip():
                    continue
                try:
                    resource = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ValueError(f"{file} is not JSON: {exc.msg}") from exc
                if not isinstance(resource, dict) or resource.get("resourceType") != "ValueSet":
                    raise ValueError(f"{file} is not a ValueSet resource")
                resources.append(resource)
    return resources


# ---------------------------------------------------------------------------
# Evaluation (the conformance-harness shape; the public ``evaluate_measure``
# is NOT used — see the AMUX-308 M0 note)
# ---------------------------------------------------------------------------
class _Evaluator:
    def __init__(
        self,
        connection,
        *,
        cql_text: str,
        library_loader: LibraryLoader,
        populations: _t.Mapping[str, str | _t.Sequence[str]],
        parameters: _t.Mapping[str, _t.Any] | None,
        library_cache: dict | None = None,
    ) -> None:
        from ..cql import CQLToSQLTranslator, parse_cql

        parsed_loader = parse_libraries(library_loader)

        self._connection = connection
        self._populations = {}
        for label, definitions in populations.items():
            names = [definitions] if isinstance(definitions, str) else [str(d) for d in definitions]
            if len(names) != 1:
                raise ReplayError(
                    f"population {label!r} names {len(names)} definitions {names!r}; the baseline needs "
                    "one Boolean definition per label (supplemental data is not replayable as a population)"
                )
            self._populations[str(label)] = names[0]
        self._library = parse_cql(cql_text)
        self._library_loader = library_loader
        self._translator = CQLToSQLTranslator(
            connection=connection, library_loader=parsed_loader, audit_mode=False,
            strict_profiles=True, _library_cache=library_cache,
        )
        self._translator.prepare_population_metadata(self._library)
        self._parameters = dict(parameters or {})
        self._cache: dict[tuple[str, ...], str] = {}

    @property
    def library(self) -> Library:
        """The parsed main library."""
        return self._library

    @property
    def includes(self) -> dict[str, LibraryInfo]:
        """The main library's direct includes, by local alias (the context's
        own public accessor). Each carries the parsed library in
        ``library_ast``."""
        return self._translator.context.get_all_libraries()

    def sql(self, patient_ids: _t.Sequence[str]) -> str:
        key = tuple(sorted(patient_ids))
        if key not in self._cache:
            self._cache[key] = self._translator.translate_library_to_population_sql(
                library=self._library,
                output_columns=dict(self._populations),
                parameters=dict(self._parameters) if self._parameters else None,
                patient_ids=list(key),
            )
        return self._cache[key]

    def evaluate(self, patient_ids: _t.Sequence[str]) -> dict[str, dict[str, bool]]:
        """Flags per patient; raises ``ReplayError`` when a population is not Boolean."""
        if not patient_ids:
            return {}
        cursor = self._connection.execute(self.sql(patient_ids))
        columns = [column[0] for column in cursor.description]
        if "patient_id" not in columns:
            raise ReplayError("the population SQL returns no patient_id column")
        rows = cursor.fetchall()
        index = {name: columns.index(name) for name in columns}
        result: dict[str, dict[str, bool]] = {}
        for row in rows:
            flags: dict[str, bool] = {}
            for label in self._populations:
                if label not in index:
                    raise ReplayError(f"the population SQL returns no column {label!r}")
                value = row[index[label]]
                if not isinstance(value, bool):
                    raise ReplayError(
                        f"population {label!r} is not Boolean for patient {row[index['patient_id']]!r} "
                        f"(got {value!r}); replay needs Boolean population definitions"
                    )
                flags[label] = value
            result[str(row[index["patient_id"]])] = flags
        return result


# ---------------------------------------------------------------------------
# The replay connection: original attached read-only, scratch in memory
# ---------------------------------------------------------------------------
class _Session:
    def __init__(
        self,
        snapshot: Path,
        *,
        source_table: str,
        value_set_paths: _t.Sequence[Path],
        allow_unloaded_valuesets: bool = False,
        library_loader: LibraryLoader | None = None,
        schema_registry: _t.Any | None = None,
    ) -> None:
        import duckdb

        import fhir4ds

        from ..cql.translator.fhir_schema import FHIRSchemaRegistry

        self.snapshot = Path(snapshot)
        #: where ``add_field`` reads a field's type (injectable as ``extract_workload`` takes it)
        self.schema_registry = schema_registry if schema_registry is not None else FHIRSchemaRegistry()
        self.source_table = source_table
        self.connection = duckdb.connect(":memory:", config={"allow_unsigned_extensions": "true"})
        fhir4ds.register(self.connection)
        self.connection.execute(
            f"ATTACH {quote_sql_literal(str(self.snapshot.resolve(strict=True)))} AS {_SNAPSHOT} (READ_ONLY)"
        )
        original = f"{_SNAPSHOT}.main.{quote_sql_identifier(source_table)}"
        columns = [row[0] for row in self.connection.execute(f"DESCRIBE {original}").fetchall()]
        patient_column = next((c for c in ("patient_id", "patient_ref") if c in columns), None)
        if patient_column is None:
            raise ReplayError(f"{source_table} has neither a patient_id nor a patient_ref column")
        # The generated SQL reads the bare name ``resources`` and its patient column
        # as ``patient_ref``: the selected table is exposed under exactly that
        # name (whatever it is called in the snapshot, a snapshot table that is
        # itself called ``resources`` included), and nothing reads another table.
        self._original_rows = (
            f"SELECT id, resourceType, resource, {quote_sql_identifier(patient_column)} AS patient_ref "
            f"FROM {original}"
        )
        self.connection.execute(f"CREATE VIEW {_RELATION_SQL} AS {self._original_rows}")
        # Value sets the snapshot already carries are read, then files given
        # explicitly are loaded on top (one rule for replay and for assessment)
        self.loaded_valuesets = load_terminology(
            self.connection, snapshot_valueset_table=f"{_SNAPSHOT}.main.valueset_codes",
            value_set_paths=value_set_paths,
        )
        self.allow_unloaded_valuesets = allow_unloaded_valuesets
        self._library_loader = library_loader
        #: the loader whose attribution and identity rules replay reuses (lazy)
        self.loader: _t.Any = None

    def unloaded_valuesets(self, library: Library, includes: _t.Mapping[str, LibraryInfo]) -> list[str]:
        """URLs of value sets the workload references that this connection was
        not given: their membership is unknown, so a population reading them
        is not ground truth."""
        if self.allow_unloaded_valuesets:
            return []
        referenced = referenced_valueset_urls(library, includes, library_loader=self._library_loader)
        return sorted(url for url in referenced if url not in self.loaded_valuesets)

    def _snapshot_has_table(self, name: str) -> bool:
        found = self.connection.execute(
            "SELECT count(*) FROM duckdb_tables() WHERE database_name = ? AND schema_name = 'main' AND table_name = ?",
            [_SNAPSHOT, name],
        ).fetchone()
        return bool(found and found[0])

    def patient_ids(self) -> list[str]:
        rows = self.connection.execute(
            f"SELECT DISTINCT patient_ref FROM {_RELATION_SQL} WHERE patient_ref IS NOT NULL ORDER BY 1"
        ).fetchall()
        return [row[0] for row in rows]

    def materialise_scratch(self) -> None:
        """Replace the view by an in-memory scratch copy of the original rows (the
        same relation, so the population SQL and the edits keep reading one
        table); it lives in the connection's main schema."""
        self.connection.execute(f"DROP VIEW {_RELATION_SQL}")
        self.connection.execute(f"CREATE TABLE {_RELATION_SQL} AS {self._original_rows}")

    def row(self, resource: str) -> tuple[str, str, dict[str, _t.Any], str | None] | None:
        kind, separator, rid = resource.partition("/")
        found = self.connection.execute(
            f"SELECT id, resourceType, resource, patient_ref FROM {_RELATION_SQL} "
            "WHERE id = ? AND resourceType = ?",
            [rid, kind],
        ).fetchone()
        return None if found is None else (found[0], found[1], json.loads(found[2]), found[3])

    def write(self, rid: str, kind: str, resource: dict[str, _t.Any]) -> None:
        self.connection.execute(
            f"UPDATE {_RELATION_SQL} SET resource = ? WHERE id = ? AND resourceType = ?",
            [json.dumps(resource, ensure_ascii=False), rid, kind],
        )

    def insert(self, rid: str, kind: str, resource: dict[str, _t.Any], patient_ref: str) -> None:
        self.connection.execute(
            f"INSERT INTO {_RELATION_SQL} (id, resourceType, resource, patient_ref) "
            "VALUES (?, ?, ?, ?)",
            [rid, kind, json.dumps(resource, ensure_ascii=False), patient_ref],
        )

    def delete(self, rid: str, kind: str) -> None:
        self.connection.execute(
            f"DELETE FROM {_RELATION_SQL} WHERE id = ? AND resourceType = ?",
            [rid, kind],
        )


def _valuesets_in_table(connection, table: str) -> list[dict[str, _t.Any]]:
    """``{url, codes}`` objects for ``FHIRDataLoader.load_valuesets`` from a
    ``valueset_codes`` table (an unloaded URL keeps its entry with no codes, so
    membership there is measured False, not unknown)."""
    grouped: dict[str, list[dict[str, _t.Any]]] = {}
    for url, system, code, display in connection.execute(
        f"SELECT valueset_url, system, code, display FROM {table} ORDER BY valueset_url, system, code"
    ).fetchall():
        grouped.setdefault(url, []).append({"system": system, "code": code, "display": display})
    return [{"url": url, "codes": codes} for url, codes in grouped.items()]


# One part of a relation name: a bare SQL identifier or a double-quoted identifier.
_RELATION_PART = re.compile(r'"[^"]+"|[A-Za-z_][A-Za-z0-9_$]*')


def _require_relation_name(table: str) -> None:
    """The parts are read left to right, so a dot inside quotes stays in its part."""
    rest = table
    count = 0
    while isinstance(rest, str) and rest:
        match = _RELATION_PART.match(rest)
        if match is None:
            break
        count += 1
        rest = rest[match.end():]
        if rest:
            if not rest.startswith("."):
                break
            rest = rest[1:]
    if not isinstance(table, str) or not table or rest or not 1 <= count <= 3:
        raise ValueError(f"not a relation name (catalog.schema.table): {table!r}")


def table_exists(connection: _t.Any, table: str) -> bool:
    """Whether a FULLY QUALIFIED table (``catalog.schema.name``) exists: the name is
    never searched for in another catalog or schema. Each part must be an
    identifier or a double-quoted identifier (``ValueError`` otherwise), so the
    argument is always a name and can never be SQL."""
    import duckdb

    _require_relation_name(table)
    try:
        connection.execute(f"SELECT 1 FROM {table} LIMIT 0").fetchone()
    except (duckdb.CatalogException, duckdb.BinderException):
        # no such table, or no such catalog/schema in the qualified name
        return False
    return True


def load_terminology(
    connection: _t.Any,
    *,
    snapshot_valueset_table: str | None,
    value_set_paths: _t.Sequence[Path] = (),
    valueset_table: str = "valueset_codes",
) -> set[str]:
    """Load every value set this connection can answer membership for into its
    ``valueset_table`` and return their URLs.

    Sources, in order: (1) the snapshot's own ValueSet table, addressed by its
    fully qualified name so a same-named table in another catalog is never
    taken (``None`` or absent: no snapshot terminology); (2) the ValueSet files
    in ``value_set_paths``, loaded on top of it. Loading is additive, so a URL
    given by both carries the UNION of the two code sets. A URL that is loaded
    with an empty expansion is in the result too: its zero is measured, and a
    URL outside the result answers unknown.
    """
    from ..cql.loader import FHIRDataLoader

    loader = FHIRDataLoader(connection)
    loaded: set[str] = set()
    if snapshot_valueset_table is not None and table_exists(connection, snapshot_valueset_table):
        in_snapshot = _valuesets_in_table(connection, snapshot_valueset_table)
        loader.load_valuesets(in_snapshot, valueset_table)
        loaded.update(str(item["url"]) for item in in_snapshot)
    if value_set_paths:
        from_files = load_valueset_resources(value_set_paths)
        loader.load_valuesets(from_files, valueset_table)
        loaded.update(str(item["url"]) for item in from_files)
    return loaded


# ---------------------------------------------------------------------------
# The edit vocabulary
# ---------------------------------------------------------------------------
def _resource_key(op: dict[str, _t.Any]) -> tuple[str, str]:
    name = op["resource"] if op["op"] != "add_resource" else _reference_of(op["resource"])
    kind, separator, rid = name.partition("/")
    if not separator or not kind or not rid or "/" in rid:
        raise EditError(f"resource {name!r} is not Type/id")
    return kind, rid


def _reference_of(resource: _t.Any) -> str:
    if not isinstance(resource, dict) or not isinstance(resource.get("resourceType"), str) \
            or not isinstance(resource.get("id"), str) or not resource["resourceType"] or not resource["id"]:
        raise EditError("add_resource needs a FHIR resource object with resourceType and id")
    return f"{resource['resourceType']}/{resource['id']}"


def _segments(op: dict[str, _t.Any]) -> list[str | int]:
    path = op["path"]
    if not isinstance(path, str) or not path or any(not part for part in path.split(".")):
        raise EditError(f"path {path!r} must be a non-empty dotted path")
    segments: list[str | int] = []
    for part in path.split("."):
        if part.isdigit():
            segments.append(int(part))
        elif part.isidentifier():
            segments.append(part)
        else:
            raise EditError(f"path segment {part!r} is not a field name or an index")
    return segments


def _locate(resource: dict[str, _t.Any], segments: list[str | int]) -> _t.Any:
    node: _t.Any = resource
    for segment in segments:
        if isinstance(segment, int):
            if not isinstance(node, list) or segment >= len(node):
                raise EditError(f"index {segment} is outside the array at that path")
        else:
            if not isinstance(node, dict) or segment not in node:
                raise EditError(f"field {'.'.join(str(s) for s in segments)!r} is not present")
        node = node[segment]
    return node


def _locate_parent(resource: dict[str, _t.Any], segments: list[str | int]) -> tuple[_t.Any, str | int]:
    if not segments:
        raise EditError("the path names the resource itself; name a field")
    parent = _locate(resource, segments[:-1])
    last = segments[-1]
    if isinstance(last, int):
        if not isinstance(parent, list) or last >= len(parent):
            raise EditError(f"index {last} is outside the array at that path")
    elif not isinstance(parent, dict) or last not in parent:
        raise EditError(f"field {'.'.join(str(s) for s in segments)!r} is not present")
    return parent, last


def _validate(op: _t.Any) -> dict[str, _t.Any]:
    if not isinstance(op, dict) or op.get("op") not in EDIT_OPS:
        raise EditError(f"edit {op!r} is outside the vocabulary {EDIT_OPS}")
    keys = frozenset(op)
    if keys != _OP_KEYS[op["op"]]:
        raise EditError(f"{op['op']} takes exactly {sorted(_OP_KEYS[op['op']])}, got {sorted(keys)}")
    if not isinstance(op["resource"], (str, dict)):
        raise EditError("resource must be a Type/id string or a resource object")
    if "path" in op:
        _segments(op)
    if op["op"] == "add_coding":
        coding = op["coding"]
        if not isinstance(coding, dict) or not isinstance(coding.get("system"), str) \
                or not isinstance(coding.get("code"), str):
            raise EditError("add_coding needs a coding object with string system and code")
    if op["op"] in ("set_field", "add_field"):
        try:
            json.dumps(op["value"])
        except TypeError as exc:
            raise EditError(f"{op['op']} value is not JSON: {exc}") from exc
    return op


def _patient_ref(session: _Session, resource: dict[str, _t.Any]) -> str | None:
    """The patient a resource belongs to, by the loader's own attribution
    (``FHIRDataLoader._extract_patient_ref``: the Patient's id, or a Patient-typed
    ``subject`` / ``patient`` / ``beneficiary`` / ``for`` reference)."""
    from ..cql.loader import FHIRDataLoader

    if session.loader is None:
        session.loader = FHIRDataLoader(session.connection)  # the relation exists: nothing is created
    return session.loader._extract_patient_ref(resource)


def _identity_change(
    session: _Session, kind: str, rid: str, resource: dict[str, _t.Any],
    attributed: str | None, owner: str | None,
) -> str | None:
    """Why an edit's result cannot be replayed, else ``None``.

    The scratch row keeps its ``id`` / ``resourceType`` / ``patient_ref``; the
    edit vocabulary is single-patient and has no operation that moves a resource
    between rows or patients. So the edited resource must still be the resource
    the row names (identity by the loader's ``_validate_resource_identity``) and
    must not have moved to another patient: its attribution, re-derived by the
    loader, either is what it was before the edit (``attributed``) or is the
    patient the row already names (``owner``). A row may carry a ``patient_ref``
    its resource does not state; an edit is not refused for leaving that so, but
    it may not start naming somebody else."""
    from ..cql.loader.fhir_loader import _validate_resource_identity

    try:
        new_kind, new_id = _validate_resource_identity(resource)
    except ValueError as exc:
        return f"the edit leaves {kind}/{rid} without its identity ({exc})"
    if new_kind != kind or new_id != rid:
        return (
            f"the edit changes the identity of {kind}/{rid} to {new_kind}/{new_id}; the replay "
            "vocabulary corrects a resource's fields, it never renames or retypes it"
        )
    new_owner = _patient_ref(session, resource)
    if new_owner not in (attributed, owner):
        return (
            f"the edit moves {kind}/{rid} to another patient: the resource now belongs to "
            f"{new_owner!r} and the snapshot attributes it to {owner!r}; the replay vocabulary "
            "has no multi-patient operation"
        )
    return None


def _apply(session: _Session, op: dict[str, _t.Any], patient_id: str | None) -> str:
    """Apply one validated op to the scratch copy; return what it changed."""
    kind, rid = _resource_key(op)
    found = session.row(f"{kind}/{rid}")
    name = op["op"]
    if name == "add_resource":
        if found is not None:
            raise EditError(f"{kind}/{rid} already exists; remove it first to replace it")
        resource = op["resource"]
        owner = _patient_ref(session, resource)
        if owner is None or (patient_id is not None and owner != patient_id):
            raise EditError(
                f"{kind}/{rid} belongs to patient {owner!r}, not to the finding's patient {patient_id!r}"
            )
        session.insert(rid, kind, resource, owner)
        return f"added {kind}/{rid}"
    if found is None:
        raise EditError(f"{kind}/{rid} is not in the snapshot")
    _, _, resource, owner = found
    if patient_id is not None and owner != patient_id:
        raise EditError(f"{kind}/{rid} belongs to patient {owner!r}, not to the finding's patient {patient_id!r}")
    if name == "remove_resource":
        session.delete(rid, kind)
        return f"removed {kind}/{rid}"
    attributed = _patient_ref(session, resource)  # who the resource says it belongs to
    segments = _segments(op)
    if name == "delete_field":
        parent, last = _locate_parent(resource, segments)
        del parent[last]
        _write_kept(session, kind, rid, resource, attributed, owner)
        return f"deleted {'.'.join(str(s) for s in segments)} on {kind}/{rid}"
    if name == "add_field":
        _add_field(session, kind, rid, resource, segments, op["value"])
        _write_kept(session, kind, rid, resource, attributed, owner)
        return f"added {'.'.join(str(s) for s in segments)} on {kind}/{rid}"
    if name == "set_field":
        _locate(resource, segments)  # replace: the field must be there
        parent, last = _locate_parent(resource, segments)
        parent[last] = op["value"]
        _write_kept(session, kind, rid, resource, attributed, owner)
        return f"set {'.'.join(str(s) for s in segments)} on {kind}/{rid}"
    # add_coding
    concept = _locate(resource, segments)
    if not isinstance(concept, dict) or not isinstance(concept.get("coding"), list):
        raise EditError(f"{'.'.join(str(s) for s in segments)!r} is not a CodeableConcept with a coding array")
    concept["coding"].append(dict(op["coding"]))
    _write_kept(session, kind, rid, resource, attributed, owner)
    return f"added a coding to {'.'.join(str(s) for s in segments)} on {kind}/{rid}"


def _add_field(
    session: _Session, kind: str, rid: str, resource: dict[str, _t.Any],
    segments: list[str | int], value: _t.Any,
) -> None:
    """Add ONE absent field to ``resource`` in place (FHIR4-191 §4.2).

    Every step of the parent path must exist (a parent is never created: a
    backbone element holding one child would be structure whose own cardinality
    this tool does not check); the last segment is a field name; the field must
    be absent (a JSON ``null`` value is a present key: ``set_field`` repairs
    it); the value must be valid for the field's FHIR type. A repeated element
    stores ``[value]``: FHIR JSON writes repeated elements as arrays and the op
    never carries the array."""
    if not segments:
        raise EditError("add_field names a field: the path names the resource itself")
    shown = ".".join(str(s) for s in segments)
    if isinstance(segments[-1], int):
        raise EditError(f"add_field names a field: path {shown!r} does not (it ends in an index)")
    parent_segments, last = segments[:-1], str(segments[-1])
    node: _t.Any = resource
    walked: list[str | int] = []
    for segment in parent_segments:
        walked.append(segment)
        if not isinstance(node, dict if isinstance(segment, str) else list):
            raise EditError(
                f"path {shown!r} names a field inside a non-object "
                f"(at {'.'.join(str(s) for s in walked)!r})"
            )
        if segment not in range(len(node)) if isinstance(segment, int) else segment not in node:
            if isinstance(segment, int):
                raise EditError(f"index {segment} is outside the array at {'.'.join(str(s) for s in walked)!r}")
            raise EditError(
                f"parent path {'.'.join(str(s) for s in walked)!r} is not present on {kind}/{rid}; "
                "add_field adds one absent field and never creates a parent"
            )
        node = node[segment]
    parent = node
    if not isinstance(parent, dict):
        raise EditError(f"path {shown!r} names a field inside a non-object")
    if last in parent:
        raise EditError(
            f"field {shown!r} is present on {kind}/{rid}; use set_field to replace it"
        )
    element_path = ".".join(str(s) for s in segments if isinstance(s, str))
    try:
        validate_field_value(kind, element_path, value, session.schema_registry)
    except FieldValueError as exc:
        raise EditError(str(exc)) from exc
    repeated = session.schema_registry.is_multi_valued_element(kind, element_path)
    parent[last] = [value] if repeated else value


def _write_kept(session: _Session, kind: str, rid: str, resource: dict[str, _t.Any],
                attributed: str | None, owner: str | None) -> None:
    """Write an edited resource whose identity and patient did not change (the
    row's ``id`` / ``resourceType`` / ``patient_ref`` stay what they are)."""
    change = _identity_change(session, kind, rid, resource, attributed, owner)
    if change is not None:
        raise EditError(change)
    session.write(rid, kind, resource)


def _undetermined(error: str, before: dict[str, bool] | None) -> dict[str, _t.Any]:
    return {"state": "undetermined", "before": before, "after": None, "error": error}


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------
def run_baseline(
    snapshot: Path,
    *,
    contract: WorkloadContract,
    cql_text: str,
    library_loader: LibraryLoader | None,
    populations: _t.Mapping[str, str | _t.Sequence[str]],
    parameters: _t.Mapping[str, _t.Any] | None = None,
    source_table: str = "resources",
    value_set_paths: _t.Sequence[Path] = (),
    allow_unloaded_valuesets: bool = False,
    schema_registry: _t.Any | None = None,
) -> PopulationRun:
    """Evaluate ``contract``'s workload on the original snapshot (opened
    read-only) and return per-patient population flags with their identity
    envelope (:class:`WorkloadIdentity`). A failure raises ``ReplayError``.

    ``cql_text`` and ``library_loader`` (the included libraries' CQL text) are
    the sources ``contract`` was extracted from; the baseline re-extracts the
    contract from them and refuses (``IdentityError``) one whose hash differs:
    the flags would otherwise not be the evaluation of that contract.

    A value set the CQL references that was neither in the snapshot nor in
    ``value_set_paths`` answers unknown in the membership UDFs, so the run
    raises ``ReplayError`` naming each such URL unless the caller passes
    ``allow_unloaded_valuesets=True`` and accepts unknown membership."""
    selected = _check_contract(contract, cql_text, library_loader, populations)
    with _session(
        snapshot, source_table, value_set_paths, cql_text, library_loader, populations, parameters,
        allow_unloaded_valuesets, schema_registry,
    ) as (session, evaluator):
        return _baseline(
            session, evaluator, selected, parameters or {},
            identity=_identity_of(contract, snapshot, session, selected, parameters),
        )


#: ``(alias, declared version) -> parsed Library`` or ``None`` when the library is missing
ParsedLibraryLoader = _t.Callable[[str, "str | None"], "Library | None"]


def _text_loader(loader: LibraryLoader | None, cql_text: str) -> LibraryLoader | None:
    """The loader as the extractor must see it: it returns an included library's
    CQL text. A parsed library (the loader shape before PR119-R08) is refused
    by name, never skipped: its text is what the contract is extracted from."""
    def load(alias: str, version: str | None = None) -> str | None:
        if loader is None:
            return None
        text = loader(alias, version)
        if text is not None and not isinstance(text, str):
            raise IdentityError(
                f"library_loader returned {type(text).__name__} for include {alias!r}: it must return the "
                "included library's CQL text (the extract_workload loader shape), so the contract can be "
                "re-extracted from it"
            )
        return text

    del cql_text  # the main source is the contract's own; only includes go through the loader
    return load


def _identity_of(
    contract: WorkloadContract, snapshot: Path, session: _Session,
    selected: dict[str, tuple[str, ...]], parameters: _t.Mapping[str, _t.Any] | None,
) -> WorkloadIdentity:
    """The envelope of a baseline on ``session``: the file's sha256, every value
    set the session loaded, the populations and parameters it evaluated with."""
    return WorkloadIdentity(
        contract.workload.id, contract.workload.version, contract.contract_hash,
        file_snapshot_identity(snapshot), tuple(sorted(session.loaded_valuesets)),
        selected, _canonical_parameters(parameters) or None,
    )


def _canonical_parameters(parameters: _t.Mapping[str, _t.Any] | None) -> dict[str, _t.Any]:
    """The parameters as plain JSON (what the envelope records); a value that is
    not JSON is an :class:`IdentityError`: it could not be recorded."""
    try:
        return json.loads(json.dumps(dict(parameters or {}), sort_keys=True))
    except TypeError as exc:
        raise IdentityError(f"parameters must be JSON to be recorded in the identity envelope: {exc}") from exc


def _check_contract(
    contract: WorkloadContract, cql_text: str, library_loader: LibraryLoader | None,
    populations: _t.Mapping[str, str | _t.Sequence[str]],
) -> dict[str, tuple[str, ...]]:
    """``contract`` is the contract of ``cql_text`` + ``library_loader`` +
    ``populations``: re-extract it with the contract's own workload identity
    and compare hashes. The selected populations are returned as the envelope
    records them. The extraction's own errors propagate (``ParseError``: the
    text is not CQL; ``ConservationError``: never passed silently)."""
    selected = population_definitions(populations)
    extracted = extract_workload(
        cql_text, _text_loader(library_loader, cql_text), workload_id=contract.workload.id,
        workload_version=contract.workload.version, canonical=contract.workload.canonical,
        kind=contract.workload.kind, library_path=contract.libraries[0].path,
        populations={label: names[0] if len(names) == 1 else list(names)
                     for label, names in selected.items()},
    )
    if extracted.contract_hash != contract.contract_hash:
        raise IdentityError(
            "contract_hash: the given contract is not the contract of this CQL and these populations "
            f"(re-extracting the CQL gives {extracted.contract_hash!r}, the contract says "
            f"{contract.contract_hash!r}); extract the contract from the same sources, or evaluate the "
            "sources it was extracted from"
        )
    return selected


def referenced_valueset_urls(
    library: Library,
    includes: _t.Mapping[str, LibraryInfo],
    *,
    library_loader: LibraryLoader | None = None,
) -> set[str]:
    """URLs of the value sets the workload references.

    A value set is referenced wherever its declaration name is read: a bare
    identifier (a retrieve's terminology, the right operand of ``in`` / ``~in``
    / ``=`` / ``~``, the left operand of ``contains`` / ``~contains``), a
    property over a library alias (``HH."W"``) and the argument of
    ``ExpandValueSet``. The rule is the name, not the operator, so a form this
    list does not enumerate is still found. Resolution is by name over the
    owning library's own declarations; the main library and every included
    library are walked, the includes of includes through ``library_loader``
    (a nested include that cannot be loaded is a ``ReplayError``: its value
    sets cannot be known). A definition alias (``define A: "W"``) is followed
    through its expression, chains included (a loop or a chain past
    ``_ALIAS_DEPTH_CAP`` is a ``ReplayError``).
    """
    urls: set[str] = set()
    for owner, libraries in _referencing_libraries(library, includes, library_loader):
        for node in iter_nodes(owner):
            url = _valueset_url(node, owner, libraries, (), library_loader)
            if url is not None:
                urls.add(url)
    return urls


def parse_libraries(loader: LibraryLoader | None) -> ParsedLibraryLoader:
    """A parsed-library loader over a text loader (each include parsed once):
    what the translator reads. ``referenced_valueset_urls`` and the edit session
    load the same texts through ``_load_nested_include``."""
    from ..cql import parse_cql

    cache: dict[str, Library] = {}

    def load(alias: str, version: str | None = None) -> Library | None:
        if loader is None:
            return None
        text = loader(alias, version)
        if text is None:
            return None
        if alias not in cache:
            cache[alias] = parse_cql(text)
        return cache[alias]

    return load


def _referencing_libraries(
    library: Library, includes: _t.Mapping[str, LibraryInfo], library_loader: LibraryLoader | None,
) -> list[tuple[Library, dict[str, Library]]]:
    """``(library, {local alias: included library})`` for the main library and
    every library reachable through its includes."""
    ordered: list[tuple[Library, dict[str, Library]]] = []
    seen: set[tuple[str, str | None]] = set()
    pending: list[tuple[Library, dict[str, Library]]] = [
        (library, {alias: info.library_ast for alias, info in includes.items()
                   if info.library_ast is not None})
    ]
    while pending:
        owner, libraries = pending.pop(0)
        key = (str(owner.identifier), owner.version)
        if key in seen:
            continue
        seen.add(key)
        ordered.append((owner, libraries))
        for include in owner.includes:
            nested = _load_nested_include(owner, include, library_loader)
            pending.append((nested, _loaded_includes(nested, library_loader)))
    return ordered


def _loaded_includes(library: Library, library_loader: LibraryLoader | None) -> dict[str, Library]:
    """``{local alias: parsed library}`` for a library's own include declarations."""
    return {str(include.alias): _load_nested_include(library, include, library_loader)
            for include in library.includes}


def _load_nested_include(owner: Library, include: ASTNode, library_loader: LibraryLoader | None) -> Library:
    """The parsed library of one include declaration, as the translator loads it
    (by path, by its short name, then by alias). The loader returns the
    library's CQL text (the ``extract_workload`` loader shape)."""
    from ..cql import parse_cql

    path = str(include.path)
    candidates = list(dict.fromkeys([path, path.rsplit(".", 1)[-1], str(include.alias)]))
    if library_loader is not None:
        for candidate in candidates:
            text = library_loader(candidate, include.version)
            if text is not None:
                if not isinstance(text, str):
                    raise ReplayError(
                        f"the library loader returned {type(text).__name__} for {candidate!r}; "
                        "replay needs the included library's CQL text"
                    )
                return parse_cql(text)
    raise ReplayError(
        f"library {str(owner.identifier)!r} includes {path!r} (alias {str(include.alias)!r}), "
        "which the library loader did not resolve; the value sets it references cannot be known"
    )


_ALIAS_DEPTH_CAP = 32


def _valueset_url(
    node: ASTNode, owner: Library, libraries: _t.Mapping[str, Library], chain: tuple[str, ...],
    library_loader: LibraryLoader | None,
) -> str | None:
    """The URL of the value set ``node`` names in ``owner``, else ``None``.

    A bare identifier names a declaration of its own library; a property whose
    source is a library alias (``HH."W"``) names a declaration of that library;
    ``ExpandValueSet`` names what its argument names. A name that is a
    DEFINITION and not a value-set declaration is followed through that
    definition's expression (``define A: "W"``, ``define B: A``), so the alias
    chain counts as a reference. ``chain`` is the definition names followed so
    far: a chain that revisits one (a cycle) or grows past ``_ALIAS_DEPTH_CAP``
    is a ``ReplayError`` — whether a value set hides at its end cannot be
    known, and that is never skipped silently."""
    cname = type(node).__name__
    if cname == "Property" and type(node.source).__name__ == "Identifier":
        target = libraries.get(str(node.source.name))
        if target is None:
            return None
        return _named_valueset_url(target, str(node.path), chain, library_loader)
    if cname == "FunctionRef" and node.name == "ExpandValueSet" and len(node.arguments) == 1:
        return _valueset_url(node.arguments[0], owner, libraries, chain, library_loader)
    if cname == "Identifier":
        return _named_valueset_url(owner, str(node.name), chain, library_loader)
    return None


def _named_valueset_url(
    library: Library, name: str, chain: tuple[str, ...], library_loader: LibraryLoader | None,
) -> str | None:
    """The URL of the value set ``name`` declares in ``library``; ``None`` when
    ``name`` is not a value-set reference (not declared there, or a definition
    whose expression names no value set)."""
    for valueset in library.valuesets:
        if valueset.name == name:
            return str(valueset.id) if valueset.id else None
    expression = _definition_expression(library, name)
    if expression is None:
        return None
    step = f"{library.identifier}.{name}"
    if step in chain:
        raise ReplayError(
            "cannot know the value sets the workload references: the definition alias chain loops at "
            + " -> ".join((*chain, step))
        )
    if len(chain) >= _ALIAS_DEPTH_CAP:
        raise ReplayError(
            f"cannot know the value sets the workload references: the definition alias chain is deeper "
            f"than {_ALIAS_DEPTH_CAP} (" + " -> ".join(chain) + " -> ...)"
        )
    return _valueset_url(expression, library, _loaded_includes(library, library_loader), (*chain, step), library_loader)


def _definition_expression(library: Library, name: str) -> ASTNode | None:
    """The expression of the expression definition called ``name`` in ``library``
    (a function definition is not a value: it names no value set)."""
    from ..cql.parser.ast_nodes import Definition

    for statement in library.statements:
        if type(statement) is Definition and str(statement.name) == name:
            return statement.expression
    return None


@contextmanager
def _session(
    snapshot: Path, source_table: str, value_set_paths: _t.Sequence[Path],
    cql_text: str | None = None, library_loader: LibraryLoader | None = None,
    populations: _t.Mapping[str, str | _t.Sequence[str]] | None = None,
    parameters: _t.Mapping[str, _t.Any] | None = None,
    allow_unloaded_valuesets: bool = False,
    schema_registry: _t.Any | None = None,
) -> Iterator[tuple[_Session, _Evaluator | None]]:
    session = _Session(snapshot, source_table=source_table, value_set_paths=value_set_paths,
                       allow_unloaded_valuesets=allow_unloaded_valuesets, library_loader=library_loader,
                       schema_registry=schema_registry)
    try:
        evaluator = (
            _Evaluator(session.connection, cql_text=cql_text, library_loader=library_loader,
                       populations=populations, parameters=parameters)
            if cql_text is not None else None
        )
        yield session, evaluator
    finally:
        session.connection.close()


def _baseline(
    session: _Session, evaluator: _Evaluator | None, populations: _t.Mapping[str, str | _t.Sequence[str]],
    parameters: _t.Mapping[str, _t.Any], identity: WorkloadIdentity,
) -> PopulationRun:
    if not evaluator:
        raise ReplayError("internal: the session has no evaluator")
    if not populations:
        raise ReplayError("no populations given; the baseline has nothing to record")
    unloaded = session.unloaded_valuesets(evaluator.library, evaluator.includes)
    if unloaded:
        raise ReplayError(
            "the baseline would not be ground truth: the workload references value sets that were "
            "neither in the snapshot nor given as value-set files (membership is unknown): "
            + ", ".join(repr(url) for url in unloaded)
            + "; load them, or pass allow_unloaded_valuesets=True to accept unknown membership"
        )
    patients = session.patient_ids()
    try:
        flags = evaluator.evaluate(patients)
    except Exception as exc:  # the baseline is the ground the replays stand on: no default
        raise ReplayError(f"the baseline run failed: {type(exc).__name__}: {exc}") from exc
    if patients and not flags:
        raise ReplayError(
            f"the baseline run returned no row for any of its {len(patients)} patients: the population "
            "SQL does not read the snapshot's rows (an empty baseline is never recorded)"
        )
    return PopulationRun(identity, tuple(sorted(populations)), flags)


def run_replay(
    snapshot: Path,
    *,
    contract: WorkloadContract,
    cql_text: str,
    library_loader: LibraryLoader | None,
    populations: _t.Mapping[str, str | _t.Sequence[str]],
    findings: _t.Sequence[ReplayFinding],
    edits: _t.Mapping[str, _t.Sequence[_t.Mapping[str, _t.Any]]],
    parameters: _t.Mapping[str, _t.Any] | None = None,
    source_table: str = "resources",
    value_set_paths: _t.Sequence[Path] = (),
    allow_unloaded_valuesets: bool = False,
    candidates: _t.Sequence[_t.Any] = (),
    candidates_identity: WorkloadIdentity | None = None,
    schema_registry: _t.Any | None = None,
) -> ReplayResult:
    """Baseline on the original, then one replay per edited finding on a scratch copy.

    ``contract`` is the workload's contract; ``run_baseline`` documents how it
    is bound to ``cql_text`` (re-extracted, hashes compared) and how the
    baseline carries the identity of this snapshot.

    ``findings`` are the findings to write an impact for; ``edits`` maps a
    finding id to the proposed change. A finding without an edit keeps
    ``potential`` when it is potentially relevant, else ``undetermined``.
    The snapshot file is attached read-only; edits go to an in-memory copy
    and are rolled back after each replay. The run raises only when the
    baseline fails (``ReplayError``).

    ``candidates`` (FHIR4-191) are
    :class:`fhir4ds.workload.evidence.MissingFieldCandidate` objects, with
    ``candidates_identity`` the envelope of the file they were read from: it is
    verified against this replay's own (workload, contract hash, snapshot,
    terminology) and refused by field name. Each is replayed on its own scratch
    copy under its own id; an id that is also a findings-file id is a
    ``ValueError``. A candidate with no ops is ``not_proposed`` and gets the
    no-edit answer. Only a candidate whose flags moved as it predicted is
    ``confirmed``; ``measure_impacts()`` still returns the legacy mapping."""
    if candidates and candidates_identity is None:
        raise ValueError(
            "candidates need candidates_identity (the envelope of the CANDIDATES.json they were read "
            "from): the replay verifies it against its own before applying anything"
        )
    candidate_ids = [str(candidate.id) for candidate in candidates]
    if len(set(candidate_ids)) != len(candidate_ids):
        raise ValueError("candidates name the same id twice")
    unknown = sorted(set(edits) - {f.finding_id for f in findings})
    if unknown:
        raise ValueError(f"edits name findings the run was not given: {unknown}")
    clash = sorted(set(candidate_ids) & {f.finding_id for f in findings})
    if clash:
        raise ValueError(f"candidate ids that are also ids of the findings given: {clash}")

    selected = _check_contract(contract, cql_text, library_loader, populations)
    with _session(
        snapshot, source_table, value_set_paths, cql_text, library_loader, populations, parameters,
        allow_unloaded_valuesets, schema_registry,
    ) as (session, evaluator):
        before = file_digest(snapshot)
        baseline = _baseline(
            session, evaluator, selected, parameters or {},
            identity=_identity_of(contract, snapshot, session, selected, parameters),
        )
        if candidates:
            verify_identity(baseline.identity, candidates_identity, artifact="candidates file")
        session.materialise_scratch()
        impacts: dict[str, dict[str, _t.Any]] = {}
        details: dict[str, dict[str, _t.Any]] = {}
        replayed = [
            (f.finding_id, f.patient_id, list(edits.get(f.finding_id, ())), None)
            for f in sorted(findings, key=lambda f: f.finding_id)
        ]
        replayed += [
            (candidate.id, candidate.observed.patient_id, [dict(op) for op in candidate.ops], candidate)
            for candidate in candidates
        ]
        for finding_id, patient_id, ops, candidate in replayed:
            flags = baseline.flags.get(patient_id) if patient_id else None
            if not ops:
                # the no-edit answer. A candidate is potentially relevant by construction
                # (its requirement fails for this patient through this record)
                potential = flags is not None and (candidate is not None or any(
                    f.finding_id == finding_id and f.potential for f in findings))
                impacts[finding_id] = {
                    "state": "potential" if potential else "undetermined",
                    "before": flags, "after": None,
                }
                if not potential:
                    impacts[finding_id]["error"] = _no_edit_reason(
                        ReplayFinding(finding_id, patient_id, candidate is not None), flags)
                details[finding_id] = {
                    "source": "candidate" if candidate is not None else "finding",
                    "category": "candidate" if candidate is not None else "observed",
                    "confirmation": "not_applied",
                    "ops_proposed": False,
                }
                continue
            impacts[finding_id], details[finding_id] = _replay_one(
                session, evaluator, ReplayFinding(finding_id, patient_id, True), flags, ops,
                predicted=tuple(candidate.predicted) if candidate is not None else None,
                sufficiency=_enum_value(candidate.sufficiency) if candidate is not None else None,
            )
        if file_digest(snapshot) != before:
            raise ReplayError("the snapshot file changed during the replay; it must be read-only")
        return ReplayResult(baseline, impacts, details)


def _no_edit_reason(finding: ReplayFinding, flags: dict[str, bool] | None) -> str:
    if finding.patient_id is None:
        return "no edit proposed and the finding names no patient"
    if flags is None:
        return "no edit proposed and the patient has no row in the baseline run"
    return "no edit proposed and the finding is not potentially relevant"


def file_digest(path: Path) -> str:
    """sha256 of the snapshot file: what ``before`` / ``after`` compare, so the
    replay proves the original was never written."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as file:
        for block in iter(lambda: file.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _changed(before: dict[str, bool], after: dict[str, bool] | None) -> list[dict[str, _t.Any]]:
    """Every population label whose flag differs, in label order."""
    if after is None:
        return []
    return [
        {"population": label, "before": before.get(label), "after": after.get(label)}
        for label in sorted(set(before) | set(after))
        if before.get(label) is not after.get(label)
    ]


#: the ops that reason a field value, and the basis each names
_BASIS_OF_OP = {"set_field": "replaced_value", "add_coding": "replaced_value", "add_field": "added_value"}


def _edit_basis(ops: _t.Sequence[_t.Mapping[str, _t.Any]]) -> str:
    """How the replayed ops reasoned their values: ``replaced_value``
    (``set_field`` / ``add_coding``), ``added_value`` (``add_field``) or
    ``mixed``. A resource op reasons no value and contributes nothing; when
    nothing does, the basis is ``replaced_value`` (nothing was added)."""
    kinds = {_BASIS_OF_OP[op["op"]] for op in ops if op["op"] in _BASIS_OF_OP}
    return "mixed" if len(kinds) > 1 else kinds.pop() if kinds else "replaced_value"


def _enum_value(value: _t.Any) -> _t.Any:
    """An enum's value, or the value itself (``str`` of an enum class is not
    its value on every Python this package supports)."""
    return getattr(value, "value", value)


def _origin(source: str) -> str:
    """The evidence category of an item that confirms nothing: where its id
    comes from (an observed finding, or a candidate)."""
    return "observed" if source == "finding" else "candidate"


def _replay_one(
    session: _Session, evaluator: _Evaluator, finding: ReplayFinding,
    flags: dict[str, bool] | None, ops: list[_t.Mapping[str, _t.Any]],
    *, predicted: tuple[str, ...] | None = None, sufficiency: str | None = None,
) -> tuple[dict[str, _t.Any], dict[str, _t.Any]]:
    """One replay: ``(the legacy item, the keys schema 2 adds)``.

    ``predicted`` / ``sufficiency`` are ``None`` for an authored edit. An
    authored edit is ``confirmed`` when any flag moved (the documented meaning
    of ``replay_confirmed``). A candidate is ``confirmed`` only when flags
    moved AND every label it predicted went False -> True (it predicted at
    least one); flags that moved otherwise stay ``replay_confirmed`` with
    ``flags_changed_not_as_predicted``. Nothing moved: ``not_confirmed_no_change``,
    or ``not_confirmable_by_this_operation`` when the proposal itself said the
    add is not known to be enough (``sufficiency`` is not ``alone``)."""
    source = "finding" if predicted is None else "candidate"
    details: dict[str, _t.Any] = {
        "source": source, "edit_basis": _edit_basis(ops), "ops_proposed": True,
        "predicted": list(predicted or ()), "changed": [],
    }
    if finding.patient_id is None:
        details |= {"category": _origin(source), "confirmation": "not_applied"}
        return _undetermined("the finding names no patient", None), details
    if flags is None:
        details |= {"category": _origin(source), "confirmation": "not_applied"}
        return _undetermined(f"patient {finding.patient_id!r} has no row in the baseline run", None), details
    try:
        validated = [_validate(dict(op)) for op in ops]
    except EditError as exc:
        details |= {"category": _origin(source), "confirmation": "not_applied"}
        return _undetermined(f"edit outside the vocabulary: {exc}", flags), details
    connection = session.connection
    connection.execute("BEGIN TRANSACTION")
    try:
        for op in validated:
            _apply(session, op, finding.patient_id)
        after = evaluator.evaluate([finding.patient_id]).get(finding.patient_id)
        if after is None:
            raise ReplayError(f"the replay returned no row for patient {finding.patient_id!r}")
    except Exception as exc:  # every failure is RECORDED as undetermined, never defaulted
        connection.execute("ROLLBACK")
        kind = "edit outside the vocabulary" if isinstance(exc, EditError) else "evaluation failed"
        details |= {"category": _origin(source), "confirmation": "not_applied"}
        return _undetermined(f"{kind}: {type(exc).__name__}: {exc}", flags), details
    connection.execute("ROLLBACK")
    changed = _changed(flags, after)
    details["changed"] = changed
    if not changed:
        details |= {"category": _origin(source), "confirmation": (
            "not_confirmable_by_this_operation"
            if source == "candidate" and sufficiency != "alone"
            else "not_confirmed_no_change"
        )}
        return {"state": "no_change", "before": flags, "after": after}, details
    if source == "finding":
        confirmation = "confirmed"
    else:
        moved = {(item["population"], item["before"], item["after"]) for item in changed}
        confirmation = (
            "confirmed" if bool(predicted) and all(
                (label, False, True) in moved for label in predicted or ()
            )
            else "flags_changed_not_as_predicted"
        )
    details |= {"category": "confirmed" if confirmation == "confirmed" else _origin(source),
                "confirmation": confirmation}
    if sufficiency is not None:
        details["sufficiency"] = sufficiency
    return {"state": "replay_confirmed", "before": flags, "after": after}, details
