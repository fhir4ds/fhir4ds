"""The translator seam adapter (FDD §4.8, F-2, acceptance §10.2).

The referee is PARITY, not an expectation table: a library resolved from a
package must translate to SQL identical to the same library resolved from a
directory of ``.cql`` files.
"""

from __future__ import annotations

import pytest

from ...errors import TranslationError
from ...parser import parse_cql
from ...tests.integration.helpers import make_cql_library_loader
from ...translator import CQLToSQLTranslator
from ..errors import ArtifactResolutionError
from ..loader import PackageLibraryLoader
from ..resolve import resolve_closure
from ..store import Store
from .fixtures import ROOT_REF, two_package_closure

LIBRARY = """library Demo version '1.0.0'
using FHIR version '4.0.1'
include FHIRHelpers version '4.0.1'
context Patient
define "One": 1
define "Two": 2
"""


def _resolved(tmp_path):
    transport, _, _ = two_package_closure(tmp_path)
    return resolve_closure(
        ROOT_REF, store=Store.open(tmp_path / "store"), transport=transport,
        registry_base=transport.registry_base,
    )


def test_package_loader_translates_to_the_same_sql_as_the_filesystem_loader(tmp_path):
    closure = _resolved(tmp_path)
    cql_dir = tmp_path / "cql"
    cql_dir.mkdir()
    (cql_dir / "Demo.cql").write_text(LIBRARY, encoding="utf-8")
    # The same CQL the package fixture ships, so the comparison is about the
    # LOADER and not about two hand-written helper libraries drifting apart.
    from .fixtures import cql_library

    (cql_dir / "FHIRHelpers.cql").write_text(cql_library("FHIRHelpers"), encoding="utf-8")

    from_package = CQLToSQLTranslator(library_loader=PackageLibraryLoader(closure)).translate_library(
        parse_cql(LIBRARY)
    )
    from_files = CQLToSQLTranslator(library_loader=make_cql_library_loader(cql_dir)).translate_library(
        parse_cql(LIBRARY)
    )

    assert set(from_package) == set(from_files)
    assert {key: expr.to_sql() for key, expr in from_package.items()} == {
        key: expr.to_sql() for key, expr in from_files.items()
    }


def test_an_unknown_include_raises_and_the_translation_error_names_it(tmp_path):
    closure = _resolved(tmp_path)
    loader = PackageLibraryLoader(closure)
    with pytest.raises(ArtifactResolutionError, match="NotInTheClosure"):
        loader("NotInTheClosure")

    body = LIBRARY.replace("include FHIRHelpers version '4.0.1'", "include NotInTheClosure version '1.0.0'")
    with pytest.raises(TranslationError) as excinfo:
        CQLToSQLTranslator(library_loader=loader).translate_library(parse_cql(body))
    assert "NotInTheClosure" in str(excinfo.value)


def test_the_loader_is_version_blind_and_refuses_to_choose_between_versions(tmp_path):
    """The seam carries one string; two versions of a name is an ambiguity."""
    transport, _, _ = two_package_closure(tmp_path)
    closure = resolve_closure(
        ROOT_REF, store=Store.open(tmp_path / "store"), transport=transport,
        registry_base=transport.registry_base,
    )
    # Fabricate a second version of the same library name in the graph.
    from ..types import LibraryNode, LibrarySource
    from ..types import PackageRef as Ref

    duplicate = LibrarySource(
        resource={**closure.graph.nodes[0].source.resource, "version": "9.9.9"},
        package=Ref("other.pkg", "1.0.0"),
        path="package/Library-dup.json",
        sha256="0" * 64,
    )
    graph = closure.graph
    graph.nodes = graph.nodes + (
        LibraryNode(
            source=duplicate,
            kind="readable",
            url=duplicate.url,
            version="9.9.9",
        ),
    )
    from ..errors import ArtifactAmbiguityError

    with pytest.raises(ArtifactAmbiguityError, match="carries no version"):
        PackageLibraryLoader(graph)("FHIRHelpers")


def test_an_opaque_target_cannot_be_translated(tmp_path):
    from ..types import ClosureGraph, LibraryNode, LibrarySource, PackageRef

    opaque = LibrarySource(
        resource={"resourceType": "Library", "id": "Opaque", "url": "http://x/Library/Opaque"},
        package=PackageRef("p", "1"),
        path="package/Library-Opaque.json",
        sha256="1" * 64,
    )
    graph = ClosureGraph(
        root=PackageRef("p", "1"),
        nodes=(
            LibraryNode(source=opaque, kind="opaque", url=opaque.url, version=None),
        ),
    )
    with pytest.raises(ArtifactResolutionError, match="opaque leaf"):
        PackageLibraryLoader(graph)("Opaque")
