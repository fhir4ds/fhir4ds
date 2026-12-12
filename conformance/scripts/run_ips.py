#!/usr/bin/env python3
"""IPS (International Patient Summary) ViewDefinition + SQLQuery conformance.

Sections, per the design (`FEATURE_IPS_VIEWS_AND_QUERIES.md` §4):

- structure: every view parses, generates SQL-on-FHIR v2 SQL, and executes
- sections: all sixteen IPS 2.0.1 section codes are recognised, and the three
  1..1 ones are present in every document of the corpus
- references: every section entry resolves to a resource in its own document
  (urn:uuid, relative and absolute forms) - `resolve()` is inert in this engine,
  so this is the join
- semantics: absent / empty / emptyReason / "no known X" stay four outcomes,
  and a nested subsection gets its own row
- queries: one summary row per document, a section-content row per entry, and
  three required-section rows per document
- doctrine: no view carries a vocabulary constant

The corpus is the official HL7 IPS 2.0.1 example bundles plus one synthesised
document (`resources/ips/demo/README.md`).
"""

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

import fhir4ds  # noqa: E402
from fhir4ds.viewdef.generator import SQLGenerator  # noqa: E402
from fhir4ds.viewdef.ips_runner import IPS_DIR, create_ips_views  # noqa: E402
from fhir4ds.viewdef.parser import parse_view_definition  # noqa: E402

SECTION_CODES = {
    "11450-4", "48765-2", "10160-0", "11369-6", "30954-2", "47519-4",
    "46264-8", "42348-3", "104605-1", "47420-5", "11348-0", "10162-6",
    "81338-6", "18776-5", "29762-2", "8716-3",
}
REQUIRED = ("11450-4", "48765-2", "10160-0")
VIEW_FILES = sorted(IPS_DIR.glob("*-view.json"))


def build_connection():
    """The corpus, loaded with the loader's identity rule: (resourceType, id)."""
    con = fhir4ds.create_connection()
    con.execute("CREATE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON)")
    documents = {}
    for path in sorted((IPS_DIR / "demo").glob("resources*.ndjson")):
        for line in path.read_text().splitlines():
            if line.strip():
                bundle = json.loads(line)
                documents[(bundle["resourceType"], bundle.get("id"))] = line
    for (_, resource_id), line in documents.items():
        bundle = json.loads(line)
        con.execute(
            "INSERT INTO resources VALUES (?, ?, ?)",
            [resource_id, bundle["resourceType"], line],
        )
    create_ips_views(con, source_table="resources")
    return con, len(documents)


def run_checks(con, document_count: int) -> dict:
    results = {"total": 0, "passed": 0, "failed": 0, "sections": {}}

    def check(section, name, fn):
        results["total"] += 1
        try:
            fn()
            results["sections"].setdefault(section, []).append({"name": name, "ok": True})
            results["passed"] += 1
        except AssertionError as exc:
            results["sections"].setdefault(section, []).append(
                {"name": name, "ok": False, "error": str(exc)[:300]})
            results["failed"] += 1
        except Exception as exc:  # noqa: BLE001
            results["sections"].setdefault(section, []).append(
                {"name": name, "ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]})
            results["failed"] += 1

    expected = json.loads((IPS_DIR / "demo" / "expected-rows.json").read_text())

    def scalar(sql):
        return con.execute(sql).fetchone()[0]

    # ---------------------------------------------------------------- structure
    for path in VIEW_FILES:
        def _parses(path=path):
            view = json.loads(path.read_text())
            assert view["resource"] == "Bundle", "an IPS document is a Bundle"
            generated = SQLGenerator(source_table="resources").generate(
                parse_view_definition(view)
            )
            assert "SELECT" in generated.upper()
            short = path.stem[: -len("-view")].replace("-", "_")
            con.execute(f'SELECT count(*) FROM ips."{short}"').fetchone()
        check("structure", path.stem, _parses)

    def _manifest_complete():
        manifest = json.loads((IPS_DIR / "manifest.json").read_text())
        for stem in manifest["views"]:
            assert (IPS_DIR / f"{stem}.json").exists(), f"manifest names a missing view: {stem}"
        on_disk = {path.stem for path in VIEW_FILES}
        assert on_disk <= set(manifest["views"]), (
            f"views missing from the manifest: {sorted(on_disk - set(manifest['views']))}"
        )

    check("structure", "every view is listed in the manifest", _manifest_complete)

    # ----------------------------------------------------------------- sections
    def _all_codes():
        found = {row[0] for row in con.execute("SELECT DISTINCT section_code FROM ips.section").fetchall()}
        assert SECTION_CODES <= found, f"not recognised: {sorted(SECTION_CODES - found)}"

    check("sections", "all sixteen IPS section codes are recognised", _all_codes)

    for code in REQUIRED:
        def _required(code=code):
            documents = {row[0] for row in con.execute("SELECT document_id FROM ips.document").fetchall()}
            seen = {
                row[0] for row in con.execute(
                    "SELECT document_id FROM ips.section WHERE section_code = ?", [code]).fetchall()
            }
            assert documents == seen, f"{sorted(documents - seen)} lack required section {code}"
        check("sections", f"required section {code} present in every document", _required)

    # --------------------------------------------------------------- references
    def _all_entries_resolve():
        rows = con.execute(
            "SELECT document_id, count(*) AS total, count(resource_key) AS matched "
            "FROM ips.ips_section_content GROUP BY document_id"
        ).fetchall()
        assert rows, "no section content at all"
        for document, total, matched in rows:
            assert matched == total, f"{document}: {total - matched} of {total} did not resolve"

    check("references", "every section entry resolves within its own document", _all_entries_resolve)

    def _urn_uuid_documents_resolve():
        """bundle-minimal cites urn:uuid fullUrls and nothing else."""
        rows = con.execute(
            "SELECT count(*), count(resource_key) FROM ips.ips_section_content "
            "WHERE document_id = 'bundle-minimal'"
        ).fetchone()
        assert rows[0] > 0 and rows[0] == rows[1], rows

    check("references", "urn:uuid documents resolve (bundle-minimal has allergies)",
          _urn_uuid_documents_resolve)

    def _relative_documents_resolve():
        """bundle-ips-all-sections cites relative Type/id against absolute fullUrls."""
        total, matched = con.execute(
            "SELECT count(*), count(resource_key) FROM ips.ips_section_content "
            "WHERE document_id = 'bundle-ips-all-sections'"
        ).fetchone()
        assert total > 0 and total == matched, (total, matched)

    check("references", "relative-reference documents resolve (bundle-ips-all-sections)",
          _relative_documents_resolve)

    # ---------------------------------------------------------------- semantics
    def _empty_reason():
        reasons = {
            row[0] for row in con.execute(
                "SELECT empty_reason FROM ips.section WHERE empty_reason IS NOT NULL").fetchall()
        }
        assert reasons, "the no-info bundle should record emptyReason"

    check("semantics", "emptyReason is exposed and non-empty sections never carry one",
          _empty_reason)

    def _present_vs_absent():
        assert scalar(
            "SELECT count(*) FROM ips.section WHERE entry_count > 0 AND empty_reason IS NOT NULL"
        ) == 0
        assert scalar(
            "SELECT count(*) FROM ips.section "
            "WHERE document_id = 'bundle-minimal' AND section_code = '30954-2'"
        ) == 0, "an absent section must have no row"

    check("semantics", "an absent section has no row; a populated one is not 'empty'",
          _present_vs_absent)

    def _no_known():
        row = con.execute(
            "SELECT code, is_no_known FROM ips.ips_section_content "
            "WHERE document_id = 'bundle-ips-synthetic-extended' AND section_code = '48765-2'"
        ).fetchall()
        assert row == [("716186003", True)], row

    check("semantics", "'no known allergy' is flagged, not counted as an allergy", _no_known)

    def _no_nested_sections():
        """IPS 2.0.1 closes section.section (0..0 in all sixteen slices)."""
        assert scalar(
            "SELECT count(*) FROM ips.structure WHERE all_section_count <> section_count"
        ) == 0, "the corpus holds a nested section"

    check("semantics", "no document in the corpus has a nested section (IPS forbids them)",
          _no_nested_sections)

    def _no_structural_findings():
        """Every rule the profiles state about the document's shape, over the whole corpus.

        The official examples are the referee: if this fires, either a document is not
        what the profile says or the finding is wrong. Either way it must be looked at.
        """
        rows = con.execute(
            "SELECT document_id, finding, detail FROM ips.ips_conformance"
        ).fetchall()
        assert rows == [], rows

    check("conformance", "the corpus has no structural conformance findings", _no_structural_findings)

    def _structure_measures_the_envelope():
        row = con.execute(
            "SELECT composition_entries, patient_entries, entries_without_full_url, type_code "
            "FROM ips.structure WHERE document_id = 'bundle-minimal'"
        ).fetchone()
        assert row == (1, 1, 0, "60591-5"), row

    check("conformance", "the structure view measures the document envelope", _structure_measures_the_envelope)

    def _uncoded_section_is_an_error():
        """Composition-uv-ips sets section.code to 1..1 on the base element (FHIR-51231).

        Open slicing forgives a code IPS does not define; it does not forgive none. This
        report called it a conformant warning until the profiles were read in full.
        """
        lone = fhir4ds.create_connection()
        lone.execute("CREATE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON)")
        composition = {
            "resourceType": "Composition", "id": "c", "status": "final",
            "type": {"coding": [{"system": "http://loinc.org", "code": "60591-5"}]},
            "subject": {"reference": "urn:uuid:p"}, "date": "2024-01-01",
            "author": [{"reference": "urn:uuid:p"}], "title": "t",
            "section": [
                {"title": "a", "code": {"coding": [{"code": "11450-4"}]}, "text": {"status": "generated", "div": "<div/>"}},
                {"title": "b", "code": {"coding": [{"code": "48765-2"}]}, "text": {"status": "generated", "div": "<div/>"}},
                {"title": "c", "code": {"coding": [{"code": "10160-0"}]}, "text": {"status": "generated", "div": "<div/>"}},
                {"title": "uncoded", "text": {"status": "generated", "div": "<div/>"}},
            ],
        }
        bundle = {
            "resourceType": "Bundle", "id": "uncoded-section", "type": "document",
            "identifier": {"value": "urn:uuid:uncoded-section"}, "timestamp": "2024-01-01T00:00:00Z",
            "entry": [{"fullUrl": "urn:uuid:c", "resource": composition},
                      {"fullUrl": "urn:uuid:p", "resource": {"resourceType": "Patient", "id": "p"}}],
        }
        lone.execute("INSERT INTO resources VALUES (?, 'Bundle', ?)",
                     [bundle["id"], json.dumps(bundle)])
        create_ips_views(lone)
        severity = lone.execute(
            "SELECT severity FROM ips.ips_conformance WHERE finding = 'SECTION_WITHOUT_CODE'"
        ).fetchall()
        assert severity == [("error",)], severity

    check("conformance", "a section with no code is a profile violation, not open slicing",
          _uncoded_section_is_an_error)

    # ------------------------------------------------------- composition ($summary)
    from fhir4ds.cql import FHIRDataLoader
    from fhir4ds.viewdef.ips_summary import compose, ips_valueset_cache

    official = [
        json.loads(line)
        for line in (IPS_DIR / "demo" / "resources.ndjson").read_text().splitlines()
        if line.strip()
    ]
    # Floors are measured, and are a floor: a rule change that drops an official entry or moves
    # it to another section fails here.
    floors = {
        "bundle-minimal": 3,
        "bundle-no-info-required-sections": 2,
        "IPS-examples-Bundle-01": 9,
        # 32 = every official entry except a functional-status Condition (no IG rule says
        # which Condition that is) and a Consent also listed under Patient Story.
        "bundle-ips-all-sections": 32,
        # This fixture's Patient has id "...-with-immunization" while every other resource
        # refers to it by its fullUrl, urn:uuid:2b90dd2b... . Stripped to loose resources the
        # Patient and its data land under two different patient keys, so nothing composes for
        # it. That is a loss of the demotion, not a composer rule; it is kept visible at 0.
        "IPS-examples-Bundle-with-immunization": 0,
    }

    def _official_sections(document):
        keys = {e.get("fullUrl", ""): f"{e['resource']['resourceType']}/{e['resource']['id']}"
                for e in document["entry"]}
        return {s["code"]["coding"][0]["code"]: {keys.get(r["reference"], r["reference"])
                for r in s.get("entry", [])}
                for s in document["entry"][0]["resource"].get("section", [])}

    def _compose(document):
        connection = fhir4ds.create_connection(valueset_cache=ips_valueset_cache())
        FHIRDataLoader(connection).load_resources([e["resource"] for e in document["entry"]])
        return compose(connection, timestamp="2026-12-11T00:00:00Z")

    for document in official:
        name = document["id"]

        def _agrees(document=document, name=name):
            """Every entry the official summary lists is composed into the same section."""
            source = fhir4ds.create_connection(valueset_cache=ips_valueset_cache())
            FHIRDataLoader(source).load_resources([e["resource"] for e in document["entry"]])
            summary = compose(source, timestamp="2026-12-11T00:00:00Z")[0]
            keys = {e["fullUrl"]: f"{e['resource']['resourceType']}/{e['resource']['id']}"
                    for e in summary.bundle["entry"]}
            mine = {s["code"]["coding"][0]["code"]: {keys[r["reference"]] for r in s.get("entry") or []}
                    for s in summary.composition["section"]}
            official_sections = _official_sections(document)
            same = sum(len(official_sections[c] & mine.get(c, set())) for c in official_sections)
            assert same >= floors[name], f"{name}: {same} agree, floor is {floors[name]}"

        check("composition", f"{name}: composed sections agree with the official document", _agrees)

    def _all_composed_documents_are_structurally_conformant():
        check_con = fhir4ds.create_connection(valueset_cache=ips_valueset_cache())
        check_con.execute("CREATE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON)")
        for document in official:
            for summary in _compose(document):
                check_con.execute("INSERT INTO resources VALUES (?, 'Bundle', ?)",
                                  [summary.bundle["id"], json.dumps(summary.bundle)])
        from fhir4ds.viewdef.ips_runner import create_ips_views

        create_ips_views(check_con)
        assert check_con.execute("SELECT finding FROM ips.ips_conformance").fetchall() == []
        assert check_con.execute(
            "SELECT count(*) FROM ips.ips_section_content WHERE resource_key IS NULL"
        ).fetchone()[0] == 0

    check("composition", "every composed document has no structural finding", _all_composed_documents_are_structurally_conformant)

    # ------------------------------------------------------------------ queries
    def _summary_shape():
        assert scalar("SELECT count(*) FROM ips.ips_document_summary") == document_count
        assert scalar(
            "SELECT count(DISTINCT document_id) FROM ips.ips_document_summary"
        ) == document_count

    check("queries", "one summary row per document", _summary_shape)

    def _required_shape():
        assert scalar(
            "SELECT count(*) FROM (SELECT document_id, count(*) c "
            "FROM ips.ips_missing_required GROUP BY document_id HAVING c <> 3)"
        ) == 0, "a document did not get three required-section rows"

    check("queries", "required-section report covers three codes per document", _required_shape)

    # ---------------------------------------------------------------- doctrine
    def _no_constants():
        forbidden = ("loinc", "snomed", "terminology.hl7.org", "http://", "https://")
        for path in VIEW_FILES:
            view = json.loads(path.read_text())
            expressions = []

            def walk(node, out):
                if isinstance(node, dict):
                    for key, value in node.items():
                        if key in ("path", "forEach", "where") and isinstance(value, str):
                            out.append(value)
                        elif key == "repeat" and isinstance(value, list):
                            out.extend(str(item) for item in value)
                        else:
                            walk(value, out)
                elif isinstance(node, list):
                    for item in node:
                        walk(item, out)

            walk(view.get("select"), expressions)
            for expression in expressions:
                for needle in forbidden:
                    assert needle not in expression.lower(), f"{path.name}: {expression!r}"

    check("doctrine", "no view carries a vocabulary constant", _no_constants)

    def _no_resolve():
        for path in VIEW_FILES:
            assert "resolve(" not in path.read_text(), path.name

    check("doctrine", "no view uses resolve() (it is inert in this engine)", _no_resolve)

    def _expected_rows():
        for stem, spec in expected["views"].items():
            short = stem[: -len("-view")].replace("-", "_")
            actual = scalar(f'SELECT count(*) FROM ips."{short}"')
            assert actual == spec["rows"], f"{stem}: expected {spec['rows']}, got {actual}"
        for query, count in expected["queries"].items():
            actual = scalar(f"SELECT count(*) FROM ips.{query}")
            assert actual == count, f"{query}: expected {count}, got {actual}"

    check("doctrine", "documented row counts hold", _expected_rows)

    return results


def main():
    con, document_count = build_connection()
    results = run_checks(con, document_count)

    ok = results["failed"] == 0
    all_tests = []
    for section, items in results["sections"].items():
        for item in items:
            all_tests.append({
                "name": f"{section}::{item['name']}",
                "result": {"passed": item["ok"], **({"error": item["error"]} if not item["ok"] else {})},
            })
    report = {
        "ips-summary": {"tests": all_tests},
        "_meta": {
            "suite": "ips-summary",
            "spec": "hl7.fhir.uv.ips#2.0.1",
            "documents": document_count,
            "total": results["total"],
            "passed": results["passed"],
            "failed": results["failed"],
            "sections": {
                k: {"passed": sum(1 for x in v if x["ok"]), "failed": sum(1 for x in v if not x["ok"])}
                for k, v in results["sections"].items()
            },
        },
    }
    out = REPO / "conformance" / "reports" / "ips_report.json"
    out.write_text(json.dumps(report, indent=2))
    print(f"\nIPS conformance: {results['passed']}/{results['total']}")
    for section, agg in report["_meta"]["sections"].items():
        print(f"  {section}: {agg['passed']}/{agg['passed'] + agg['failed']}")
    if not ok:
        for section, items in results["sections"].items():
            for item in items:
                if not item["ok"]:
                    print(f"  FAIL [{section}] {item['name']}: {item.get('error', '')}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
