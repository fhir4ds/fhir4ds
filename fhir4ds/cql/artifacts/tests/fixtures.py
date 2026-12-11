"""Fixture builders for the artifact-distribution tests (FDD §6).

Everything is synthesised per test in ``tmp_path``: a package is a real
``package.tgz`` written with stdlib ``tarfile`` and a feed is real XML bytes, so
the tests exercise the production parsers without a single committed fixture
blob (INV-6) and without the network.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import tarfile
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from ..transport import BinaryResponse
from ..types import PackageRef


def library_resource(
    name: str,
    version: str | None = None,
    *,
    package: str = "test.pkg",
    url: str | None = None,
    library_type: str = "logic-library",
    cql: str | None = None,
    elm: Mapping[str, Any] | None = None,
    depends_on: Sequence[str] = (),
    data_requirements: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Build a FHIR ``Library`` resource the way the IG Publisher emits one."""
    resource: dict[str, Any] = {
        "resourceType": "Library",
        "id": name,
        "url": url or f"http://example.org/{package}/Library/{name}",
        "type": library_type,
    }
    if version:
        resource["version"] = version
    content: list[dict[str, Any]] = []
    if cql is not None:
        content.append(
            {
                "contentType": "text/cql",
                "data": base64.b64encode(cql.encode("utf-8")).decode("ascii"),
            }
        )
    if elm is not None:
        content.append(
            {
                "contentType": "application/elm+json",
                "data": base64.b64encode(
                    json.dumps(elm).encode("utf-8")
                ).decode("ascii"),
            }
        )
    if content:
        resource["content"] = content
    if depends_on:
        resource["relatedArtifact"] = [
            {"type": "depends-on", "resource": target} for target in depends_on
        ]
    if data_requirements:
        resource["dataRequirement"] = list(data_requirements)
    return resource


def valueset_resource(
    url: str,
    version: str | None = None,
    *,
    package: str = "test.pkg",
    expansion: bool = False,
    compose: bool = True,
    last_updated: str | None = None,
) -> dict[str, Any]:
    resource: dict[str, Any] = {
        "resourceType": "ValueSet",
        "id": url.rstrip("/").rsplit("/", 1)[-1] or "vs",
        "url": url,
    }
    if version:
        resource["version"] = version
    if expansion:
        resource["expansion"] = {
            "timestamp": "2026-01-01T00:00:00Z",
            "contains": [{"system": "http://loinc.org", "code": "1234-5"}],
        }
    if compose:
        resource["compose"] = {"include": [{"system": "http://loinc.org"}]}
    if last_updated:
        resource["meta"] = {"lastUpdated": last_updated}
    return resource


def write_package(
    tmp_path: Path,
    ref: PackageRef,
    resources: Iterable[Mapping[str, Any]],
    *,
    dependencies: Mapping[str, str] | None = None,
    fhir_versions: Sequence[str] = ("4.0.1",),
    name: str | None = None,
) -> Path:
    """Write a ``package.tgz`` for ``ref`` into ``tmp_path`` and return its path."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    manifest = {
        "name": ref.id,
        "version": ref.version,
        "fhirVersions": list(fhir_versions),
        "dependencies": dict(dependencies or {}),
        "type": "IG",
    }
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.GNU_FORMAT) as archive:
        def add(member_name: str, payload: bytes) -> None:
            info = tarfile.TarInfo(member_name)
            info.size = len(payload)
            info.mtime = 0
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            archive.addfile(info, io.BytesIO(payload))

        add("package/package.json", json.dumps(manifest, sort_keys=True).encode("utf-8"))
        index = 0
        for resource in resources:
            index += 1
            label = resource.get("resourceType", "Resource")
            identifier = resource.get("id") or f"r{index}"
            add(
                f"package/{label}-{identifier}.json",
                json.dumps(resource, sort_keys=True).encode("utf-8"),
            )
    # Deterministic gzip (mtime=0): the same fixture must hash the same in every
    # process, or a determinism test measures the fixture instead of the engine.
    target = tmp_path / f"{name or ref.id}-{ref.version}.tgz"
    with target.open("wb") as raw_out:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw_out, mtime=0) as gz:
            gz.write(raw.getvalue())
    return target


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class DictTransport:
    """A transport over an in-memory ``{url: bytes}`` map.

    Counts calls so a test can assert the offline path made none (FDD §4.7).
    """

    def __init__(self, pages: Mapping[str, bytes], *, registry_base: str = "https://registry.test") -> None:
        self.pages = dict(pages)
        self.calls: list[str] = []
        self.registry_base = registry_base

    def get(self, url: str, *, max_bytes: int | None = None) -> BinaryResponse:
        self.calls.append(url)
        if url not in self.pages:
            raise AssertionError(f"unexpected fetch {url!r} (known: {sorted(self.pages)})")
        return BinaryResponse(url=url, data=self.pages[url], status=200, final_url=url)

    # -- helpers -------------------------------------------------------------

    def add_tarball(self, ref: PackageRef, path: Path, *, registry: bool = True) -> str:
        """Publish a tarball, returning the URL it is served from."""
        data = path.read_bytes()
        if registry:
            url = f"{self.registry_base}/{ref.id}/{ref.version}"
            metadata_url = f"{self.registry_base}/{ref.id}"
            existing = json.loads(self.pages.get(metadata_url, b"{}") or b"{}")
            existing.setdefault("name", ref.id)
            existing.setdefault("versions", {})[ref.version] = {
                "name": ref.id,
                "version": ref.version,
                "dist": {"tarball": url},
            }
            self.pages[metadata_url] = json.dumps(existing).encode("utf-8")
        else:
            url = f"https://feed.test/{ref.id}/{ref.version}/package.tgz"
        self.pages[url] = data
        return url


def feed_xml(items: Sequence[Mapping[str, Any]], *, channel_title: str = "test feed") -> bytes:
    """Build RSS bytes in the measured shape (E5)."""
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0" xmlns:fhir="http://hl7.org/fhir">',
        "<channel>",
        f"<title>{channel_title}</title>",
        "<link>https://feed.test/</link>",
        "<description>fixture</description>",
    ]
    for item in items:
        lines.append("<item>")
        lines.append(f"<title>{item['title']}</title>")
        lines.append(f"<link>{item['link']}</link>")
        if item.get("guid"):
            lines.append(f"<guid>{item['guid']}</guid>")
        if item.get("pub_date"):
            lines.append(f"<pubDate>{item['pub_date']}</pubDate>")
        if item.get("fhir_version"):
            lines.append(f"<fhir:version>{item['fhir_version']}</fhir:version>")
        if item.get("kind"):
            lines.append(f"<fhir:kind>{item['kind']}</fhir:kind>")
        if item.get("details"):
            lines.append(f"<fhir:details>{item['details']}</fhir:details>")
        lines.append("</item>")
    lines.extend(["</channel>", "</rss>"])
    return "\n".join(lines).encode("utf-8")


def cql_library(name: str, *, includes: Sequence[tuple[str, str | None]] = ()) -> str:
    """Minimal valid CQL with optional ``include`` edges."""
    body = f"library {name} version '1.0.0'\nusing FHIR version '4.0.1'\n"
    for path, version in includes:
        body += (
            f"include {path} version '{version}'\n"
            if version
            else f"include {path}\n"
        )
    body += "context Patient\ndefine \"One\": 1\n"
    return body


# ---------------------------------------------------------------------------
# A complete two-package closure, published through a chosen origin
# ---------------------------------------------------------------------------

FEED_URL = "https://feed.test/feed.xml"
#: A VSAC-Era OID value set that no package in the fixture ships: readiness must
#: classify it `access_gated` from the data file, not `missing` and not resolved.
GATED_OID_URL = "urn:oid:2.16.840.1.113883.3.526.3.1007"
ROOT_REF = PackageRef("org.fhir4ds.demo", "1.0.0")
DEP_REF = PackageRef("hl7.fhir.uv.cql", "2.0.0")


def two_package_closure(
    tmp_path: Path,
    *,
    origin: str = "registry",
    valueset_url: str = "http://cts.nlm.nih.gov/fhir/ValueSet/2.16.840.1.113883.3.464.1003.111.12.1006",
) -> tuple[DictTransport, Path, list[Path]]:
    """Publish a root package + a dependency package through one origin.

    The root includes ``FHIRHelpers`` from the dependency by CQL (the fallback
    path) and references one VSAC value set, so the same fixture serves the
    lock-determinism, offline, readiness and loader tests.
    """
    helpers = library_resource(
        "FHIRHelpers",
        "4.0.1",
        package=DEP_REF.id,
        url=f"http://example.org/{DEP_REF.id}/Library/FHIRHelpers",
        cql=cql_library("FHIRHelpers"),
    )
    value_set = valueset_resource(valueset_url, "20250101", package=DEP_REF.id)
    dep_tarball = write_package(tmp_path, DEP_REF, [helpers, value_set])

    root_library = library_resource(
        "Demo",
        "1.0.0",
        package=ROOT_REF.id,
        url=f"http://example.org/{ROOT_REF.id}/Library/Demo",
        cql=cql_library(
            "Demo", includes=[("FHIRHelpers", "4.0.1")]
        ).replace(
            "context Patient",
            f'valueset "Bundled": \'{valueset_url}\'\n'
            f'valueset "Gated": \'{GATED_OID_URL}\'\n'
            "context Patient",
        ),
        depends_on=[f"http://example.org/{DEP_REF.id}/Library/FHIRHelpers|4.0.1", f"{valueset_url}"],
    )
    root_tarball = write_package(
        tmp_path,
        ROOT_REF,
        [root_library],
        dependencies={DEP_REF.id: DEP_REF.version},
    )

    transport = DictTransport({})
    root_url = transport.add_tarball(ROOT_REF, root_tarball, registry=(origin == "registry"))
    dep_url = transport.add_tarball(DEP_REF, dep_tarball, registry=(origin == "registry"))
    if origin == "feed":
        # Publish the feed that advertises both tarballs, so ``feeds=`` has
        # something real to parse rather than a recorded URL.
        transport.pages[FEED_URL] = feed_xml(
            [
                {"title": f"{ROOT_REF.id}#{ROOT_REF.version}", "link": root_url, "kind": "IG"},
                {"title": f"{DEP_REF.id}#{DEP_REF.version}", "link": dep_url, "kind": "IG"},
            ]
        )
    return transport, root_tarball, [root_tarball, dep_tarball]
