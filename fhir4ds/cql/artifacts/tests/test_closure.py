"""The pure include-closure walk (FDD §4.5, F-1, E11/E12/E13).

Pure by construction: every case below builds ``LibrarySource`` objects in
memory, so a dangling edge, an ambiguity and a cycle are all reachable with no
network and no disk.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from ..closure import walk_closure
from ..errors import ArtifactResolutionError
from ..types import EdgeKind, LibrarySource, PackageManifest, PackageRef
from .fixtures import cql_library, library_resource

ROOT = PackageRef("test.pkg", "1.0.0")
OTHER = PackageRef("dep.pkg", "2.0.0")


def source(
    resource: dict,
    *,
    package: PackageRef = ROOT,
    path: str | None = None,
) -> LibrarySource:
    payload = json.dumps(resource, sort_keys=True).encode("utf-8")
    return LibrarySource(
        resource=resource,
        package=package,
        path=path or f"package/Library-{resource.get('id')}.json",
        sha256=hashlib.sha256(payload).hexdigest(),
    )


def manifests(*refs: PackageRef) -> dict[PackageRef, PackageManifest]:
    return {ref: PackageManifest(ref=ref) for ref in refs}


def test_declared_edges_are_primary_even_when_the_cql_declares_nothing():
    """E11/F-9: the graph is declared; the CQL is a fallback, not the source."""
    leaf = source(library_resource("Leaf", "1.0.0", cql=cql_library("Leaf")), package=OTHER)
    root = source(
        library_resource(
            "Root",
            "1.0.0",
            # declares the edge AND carries CQL with no include: declared wins
            cql=cql_library("Root"),
            depends_on=[f"{leaf.resource['url']}|1.0.0"],
        )
    )
    graph = walk_closure(ROOT, manifests(ROOT, OTHER), [root, leaf])

    names = sorted(n.name for n in graph.nodes)
    assert names == ["Leaf", "Root"]
    assert graph.dangling_edges == ()
    assert graph.nodes[0].includes == ()


def test_cql_include_is_the_fallback_when_a_library_declares_nothing():
    leaf = source(
        library_resource("FHIRHelpers", "4.0.1", cql=cql_library("FHIRHelpers")),
        package=OTHER,
    )
    root = source(
        library_resource(
            "Root",
            "1.0.0",
            cql=cql_library("Root", includes=[("FHIRHelpers", "4.0.1")]),
        )
    )
    graph = walk_closure(ROOT, manifests(ROOT, OTHER), [root, leaf])
    assert sorted(n.name for n in graph.nodes) == ["FHIRHelpers", "Root"]
    assert graph.dangling_edges == ()


def test_elm_includes_are_used_when_cql_is_absent():
    elm = {"library": {"includes": [{"path": "ElmLeaf", "version": "1.0.0"}]}}
    leaf = source(library_resource("ElmLeaf", "1.0.0", cql=cql_library("ElmLeaf")), package=OTHER)
    root = source(library_resource("Root", "1.0.0", elm=elm))
    graph = walk_closure(ROOT, manifests(ROOT, OTHER), [root, leaf])
    assert sorted(n.name for n in graph.nodes) == ["ElmLeaf", "Root"]


def test_target_kind_classification_matches_e12():
    """One package's depends-on targets span Library, ModelInfo, VS and CS."""
    model_info = source(
        library_resource(
            "FHIR-ModelInfo",
            "4.0.1",
            library_type="model-definition",
            depends_on=[],
        ),
        package=OTHER,
    )
    # A model-definition carries no readable CQL/ELM (E9) -> opaque leaf.
    root = source(
        library_resource(
            "Root",
            "1.0.0",
            cql=cql_library("Root"),
            depends_on=[
                f"{model_info.resource['url']}|4.0.1",
                "http://example.org/ValueSet/antithrombotic-therapy-example",
                "http://loinc.org",
                "urn:oid:2.16.840.1.113883.6.238",
                "http://example.org/StructureDefinition/NotAClassification",
            ],
        )
    )
    graph = walk_closure(ROOT, manifests(ROOT, OTHER), [root, model_info])

    kinds = {(t.url, t.kind) for t in graph.terminology}
    assert ("http://example.org/ValueSet/antithrombotic-therapy-example", EdgeKind.VALUE_SET) in kinds
    assert ("http://loinc.org", EdgeKind.CODE_SYSTEM) in kinds
    assert ("urn:oid:2.16.840.1.113883.6.238", EdgeKind.CODE_SYSTEM) in kinds
    # StructuredDefinition is not a Library/VS/CS/terminology host -> reported, not dropped
    assert [row["target"] for row in graph.unclassified_edges] == [
        "http://example.org/StructureDefinition/NotAClassification"
    ]
    model_node = next(n for n in graph.nodes if n.name == "FHIR-ModelInfo")
    assert model_node.edge_kind == EdgeKind.MODEL_INFO


def test_a_version_uri_as_a_version_and_a_date_style_version_both_parse():
    root = source(
        library_resource(
            "Root",
            "1.0.0",
            cql=cql_library("Root"),
            depends_on=[
                "http://snomed.info/sct|http://snomed.info/sct/731000124108/version/20250301",
                "http://example.org/ValueSet/encounter-inpatient|20160929",
            ],
        )
    )
    graph = walk_closure(ROOT, manifests(ROOT), [root])
    versions = {t.url: t.version for t in graph.terminology}
    assert versions["http://snomed.info/sct"] == (
        "http://snomed.info/sct/731000124108/version/20250301"
    )
    assert versions["http://example.org/ValueSet/encounter-inpatient"] == "20160929"


def test_the_e13_dangling_edge_is_named_and_never_silently_resolved():
    """HL7's own package: ELMExample asks FHIRHelpers|2.0.0, only 4.0.1 exists."""
    helpers = source(
        library_resource("FHIRHelpers", "4.0.1", cql=cql_library("FHIRHelpers")),
        package=ROOT,
    )
    elm_example = source(
        library_resource(
            "ELMExample",
            "2.0.0",
            cql=cql_library("ELMExample"),
            depends_on=[f"{helpers.resource['url']}|2.0.0"],
        ),
        package=ROOT,
    )
    graph = walk_closure(ROOT, manifests(ROOT), [helpers, elm_example])

    assert len(graph.dangling_edges) == 1
    diagnostic = graph.dangling_edges[0]
    assert diagnostic["edge"].endswith("/Library/FHIRHelpers|2.0.0")
    assert diagnostic["version"] == "2.0.0"
    # declared_in is a list so a transitive defect can name the whole chain
    assert diagnostic["declared_in"] == ["ELMExample"]
    assert any(entry.endswith("|4.0.1") for entry in diagnostic["available"])
    assert "FHIRHelpers|4.0.1" in " ".join(diagnostic["available"])
    # And it did NOT quietly pull in 4.0.1 as the target of that edge.
    assert [n.name for n in graph.nodes if n.name == "FHIRHelpers"] == ["FHIRHelpers"]


def test_an_edge_targeting_nothing_reports_what_the_closure_holds():
    root = source(
        library_resource(
            "Root",
            "1.0.0",
            cql=cql_library("Root"),
            depends_on=["http://example.org/test.pkg/Library/Ghost|1.0.0"],
        )
    )
    graph = walk_closure(ROOT, manifests(ROOT), [root])
    assert len(graph.dangling_edges) == 1
    assert "resolves nowhere" in graph.dangling_edges[0]["message"]
    assert graph.dangling_edges[0]["available"]


def test_an_ambiguous_identity_is_an_error_not_a_guess():
    url = "http://example.org/test.pkg/Library/Dup"
    first = source(library_resource("Dup", "1.0.0", url=url, cql=cql_library("Dup")))
    second = source(
        library_resource("Dup", "1.0.0", url=url, cql=cql_library("Dup") + "\ndefine \"Two\": 2\n")
    )
    root = source(
        library_resource("Root", "1.0.0", cql=cql_library("Root"), depends_on=[f"{url}|1.0.0"])
    )
    graph = walk_closure(ROOT, manifests(ROOT), [root, first, second])
    assert len(graph.ambiguities) == 1
    assert "different contents" in graph.ambiguities[0]["message"]


def test_a_cycle_is_named():
    a_url = "http://example.org/test.pkg/Library/A"
    b_url = "http://example.org/test.pkg/Library/B"
    a = source(library_resource("A", "1.0.0", url=a_url, cql=cql_library("A"), depends_on=[f"{b_url}|1.0.0"]))
    b = source(library_resource("B", "1.0.0", url=b_url, cql=cql_library("B"), depends_on=[f"{a_url}|1.0.0"]))
    with pytest.raises(ArtifactResolutionError, match="circular include reference"):
        walk_closure(ROOT, manifests(ROOT), [a, b])


def test_an_opaque_leaf_is_a_terminal_but_an_opaque_logic_library_is_reported():
    """FDD §4.5.1: a model-definition is legitimate; a required opaque logic library is not."""
    model_info = source(
        library_resource("FHIR-ModelInfo", "4.0.1", library_type="model-definition"),
        package=OTHER,
    )
    opaque_logic = source(
        library_resource("NoContent", "1.0.0", url="http://example.org/dep.pkg/Library/NoContent"),
        package=OTHER,
    )
    root = source(
        library_resource(
            "Root",
            "1.0.0",
            cql=cql_library("Root"),
            depends_on=[
                f"{model_info.resource['url']}|4.0.1",
                "http://example.org/dep.pkg/Library/NoContent|1.0.0",
            ],
        )
    )
    graph = walk_closure(ROOT, manifests(ROOT, OTHER), [root, model_info, opaque_logic])
    assert [row["url"] for row in graph.unresolved_opaque_required] == [
        "http://example.org/dep.pkg/Library/NoContent"
    ]
    # the model-definition is a node, not a failure
    assert any(n.name == "FHIR-ModelInfo" for n in graph.nodes)


def test_seeds_are_the_root_packages_libraries_only():
    root_lib = source(library_resource("RootLib", "1.0.0", cql=cql_library("RootLib")))
    unrelated = source(
        library_resource("Unrelated", "1.0.0", cql=cql_library("Unrelated")), package=OTHER
    )
    graph = walk_closure(ROOT, manifests(ROOT, OTHER), [root_lib, unrelated])
    assert [n.name for n in graph.nodes] == ["RootLib"]


def test_includes_resolve_by_name_within_the_closure_with_their_version():
    helpers_4 = source(
        library_resource("FHIRHelpers", "4.0.1", cql=cql_library("FHIRHelpers")), package=OTHER
    )
    helpers_2 = source(
        library_resource("FHIRHelpers", "2.0.0", cql=cql_library("FHIRHelpers")), package=OTHER
    )
    root = source(
        library_resource(
            "Root",
            "1.0.0",
            cql=cql_library("Root", includes=[("FHIRHelpers", "4.0.1")]),
        )
    )
    graph = walk_closure(ROOT, manifests(ROOT, OTHER), [root, helpers_4, helpers_2])
    assert sorted(n.version for n in graph.nodes if n.name == "FHIRHelpers") == ["4.0.1"]
    assert graph.dangling_edges == ()


def test_a_library_whose_cql_does_not_parse_is_opaque_not_a_silent_leaf():
    """REV-139-001: a typo'd library must not look resolvable.

    Before the fix, content classification keyed on the content TYPE, so a
    library carrying broken ``text/cql`` was called ``readable`` while its edges
    silently vanished — an edge targeting it then looked resolved. Folding the
    parse into classification makes it ``opaque``, which routes it to the
    existing ``unresolved_opaque_required`` diagnostic.
    """
    # In a DEPENDENCY package, where the shape is a real edge to a broken library
    # (a root-package library is a seed and legitimately a node).
    broken = source(
        library_resource(
            "Broken",
            "1.0.0",
            package=OTHER.id,
            url="http://example.org/dep.pkg/Library/Broken",
            cql="library Broken\ninclude FHIRHelpers version '4.0.1'\nthis is not CQL\n",
        ),
        package=OTHER,
    )
    root = source(
        library_resource(
            "Root",
            "1.0.0",
            cql=cql_library("Root"),
            depends_on=["http://example.org/dep.pkg/Library/Broken|1.0.0"],
        )
    )
    graph = walk_closure(ROOT, manifests(ROOT, OTHER), [root, broken])

    assert [row["url"] for row in graph.unresolved_opaque_required] == [
        "http://example.org/dep.pkg/Library/Broken"
    ]
    # and the broken library contributed no silently-dropped edge
    assert all(n.name != "Broken" for n in graph.nodes)


def test_an_elm_only_library_is_readable_and_contributes_edges():
    elm = {"library": {"includes": [{"path": "Leaf", "version": "1.0.0"}]}}
    leaf = source(library_resource("Leaf", "1.0.0", cql=cql_library("Leaf")), package=OTHER)
    root = source(library_resource("Root", "1.0.0", elm=elm))
    graph = walk_closure(ROOT, manifests(ROOT, OTHER), [root, leaf])
    assert sorted(n.name for n in graph.nodes) == ["Leaf", "Root"]


def test_library_type_is_read_from_a_codeable_concept_not_a_dict_repr():
    """Measured on hl7.fhir.uv.cql 2.0.0: `type` is a CodeableConcept (E9).

    Reading it with ``str()`` produced a dict repr that never equalled
    ``model-definition``, so every ModelInfo looked like a logic library whose CQL
    had failed to parse and was reported ``unresolved_opaque_required``.
    """
    model_info = library_resource("FHIR-ModelInfo", "4.0.1")
    model_info["type"] = {
        "coding": [
            {"system": "http://terminology.hl7.org/CodeSystem/library-type", "code": "model-definition"}
        ]
    }
    model_info.pop("content", None)  # a model definition ships only application/xml
    model_info["content"] = [{"contentType": "application/xml", "data": "PFN0cnVjdHVyZURlZmluaXRpb24vPg=="}]
    target = source(model_info, package=OTHER)
    root = source(
        library_resource(
            "Root",
            "1.0.0",
            cql=cql_library("Root"),
            depends_on=[f"{model_info['url']}|4.0.1"],
        )
    )
    graph = walk_closure(ROOT, manifests(ROOT, OTHER), [root, target])

    assert graph.unresolved_opaque_required == (), graph.unresolved_opaque_required
    assert any(n.name == "FHIR-ModelInfo" for n in graph.nodes)
    assert next(n for n in graph.nodes if n.name == "FHIR-ModelInfo").edge_kind == "model-info"


def test_an_edge_with_no_version_resolves_to_the_single_available_version():
    """A missing constraint is not a version fallback (measured: FHIRCommonTests)."""
    declared = source(
        library_resource("FHIRCommon", "2.0.0", cql=cql_library("FHIRCommon")), package=OTHER
    )
    root = source(
        library_resource(
            "Root",
            "1.0.0",
            cql=cql_library("Root"),
            depends_on=[declared.resource["url"]],  # no "|version"
        )
    )
    graph = walk_closure(ROOT, manifests(ROOT, OTHER), [root, declared])
    assert graph.dangling_edges == ()
    assert sorted(n.name for n in graph.nodes) == ["FHIRCommon", "Root"]


def test_a_versionless_edge_with_two_available_versions_is_ambiguous():
    one = source(library_resource("Dup", "1.0.0", cql=cql_library("Dup")), package=OTHER)
    two = source(
        library_resource("Dup", "2.0.0", cql=cql_library("Dup") + "\ndefine \"B\": 2\n"),
        package=ROOT,
    )
    root = source(
        library_resource("Root", "1.0.0", url=one.resource["url"], cql=cql_library("Root"),
                         depends_on=[one.resource["url"]])
    )
    graph = walk_closure(ROOT, manifests(ROOT, OTHER), [root, one, two])
    assert len(graph.ambiguities) == 1
    assert "pins no version" in graph.ambiguities[0]["message"]


def test_fhir_core_code_systems_are_classified_not_reported_as_unrecognised():
    """Measured edges: `hl7.org/fhir/observation-status`, `…/fhir/sid/icd-10-cm`."""
    root = source(
        library_resource(
            "Root",
            "1.0.0",
            cql=cql_library("Root"),
            depends_on=[
                "http://hl7.org/fhir/observation-status",
                "http://hl7.org/fhir/sid/icd-10-cm",
                "http://hl7.org/fhir/request-intent",
            ],
        )
    )
    graph = walk_closure(ROOT, manifests(ROOT), [root])
    assert graph.unclassified_edges == ()
    assert {t.url for t in graph.terminology} == {
        "http://hl7.org/fhir/observation-status",
        "http://hl7.org/fhir/sid/icd-10-cm",
        "http://hl7.org/fhir/request-intent",
    }
    assert all(t.kind == "code-system" for t in graph.terminology)


def test_identical_bytes_in_two_packages_are_not_an_ambiguity():
    """No "same-package preference" exists, and none is needed.

    FDD §3.2/§4.5 step 5 forbid resolving by package id or name, so when two
    packages carry the SAME canonical at the same version the resolution key
    cannot (and must not) prefer either — the bytes are identical, so either is
    the same answer. Differing bytes are an error instead (pinned by
    ``test_an_ambiguous_identity_is_an_error_not_a_guess``). This test exists so a
    future "prefer the declaring package" change has to argue with the doctrine.
    """
    url = "http://example.org/test.pkg/Library/Shared"
    in_root = source(library_resource("Shared", "1.0.0", url=url, cql=cql_library("Shared")))
    # Same resource, same bytes, filed in the dependency package.
    in_dep = source(
        library_resource("Shared", "1.0.0", url=url, cql=cql_library("Shared")),
        package=OTHER,
    )
    assert in_root.sha256 == in_dep.sha256

    root = source(
        library_resource("Root", "1.0.0", cql=cql_library("Root"), depends_on=[f"{url}|1.0.0"])
    )
    graph = walk_closure(ROOT, manifests(ROOT, OTHER), [root, in_root, in_dep])
    assert graph.ambiguities == ()
    assert graph.dangling_edges == ()
    assert [n.name for n in graph.nodes].count("Shared") == 1


def test_a_qualified_include_resolves_by_its_short_name_too():
    """`include_handler` tries path then short name, so the walker must as well.

    Without this, `include HL7.FHIRHelpers version '4.0.1'` (a qualified path) was
    reported dangling although `_load_required_library` loads it fine — the
    closure would have refused content the translator accepts.
    """
    helpers = source(
        library_resource("FHIRHelpers", "4.0.1", cql=cql_library("FHIRHelpers")), package=OTHER
    )
    root = source(
        library_resource(
            "Root",
            "1.0.0",
            cql=cql_library("Root", includes=[("HL7.FHIRHelpers", "4.0.1")]),
        )
    )
    graph = walk_closure(ROOT, manifests(ROOT, OTHER), [root, helpers])
    assert graph.dangling_edges == ()
    assert sorted(n.name for n in graph.nodes) == ["FHIRHelpers", "Root"]
