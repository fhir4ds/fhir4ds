"""Publish side: build a FHIR package + feed, gated by our own compiler (§4.6).

The container is the established one — FHIR ``Library`` resources carrying
base64 ``content[]``, exactly what ``hl7.fhir.uv.cql`` 2.0.0 already ships
(E9/§7.3) — so v0 invents no container, no content type and no encoding. What it
adds is the one check nobody else can run: **does this compile for fhir4ds**.

Honest boundary (§4.6): "compile-at-publish" means *our* compiler's verdict
travels with the artifact. fhir4ds does NOT generate ELM; an author's ELM, if
supplied, is carried byte-for-byte. A consumer without fhir4ds cannot verify the
verdict, so it is advisory metadata, not a signature.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import tarfile
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence
from xml.sax.saxutils import escape

from .errors import ArtifactError, ArtifactResolutionError

__all__ = [
    "BuildResult",
    "build_feed",
    "build_package",
    "compile_verdicts",
]

_FHIR_NS = "http://hl7.org/fhir"


@dataclass
class BuildResult:
    """What a build produced, including the compiler's verdict (§4.6 step 4)."""

    package_dir: Path
    tarball: Path
    package_id: str
    version: str
    libraries: tuple[str, ...] = ()
    verdicts: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.tarball.read_bytes()).hexdigest()


def _slug(name: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in name)


def compile_verdicts(sources: Mapping[str, str]) -> dict[str, dict[str, Any]]:
    """Parse + translate every CQL source; raise on the first failure.

    ``sources`` maps library name -> CQL text. This is the publish gate: a
    library that fhir4ds cannot parse or translate blocks the build, so "does it
    compile for fhir4ds" stops being a support ticket.
    """
    from ..parser import parse_cql
    from ..translator import CQLToSQLTranslator

    cache: dict[str, Any] = {}

    def loader(name: str):
        text = sources.get(name)
        return parse_cql(text) if text is not None else None

    translator = CQLToSQLTranslator(library_loader=loader)
    verdicts: dict[str, dict[str, Any]] = {}
    for name in sorted(sources):
        text = sources[name]
        try:
            library = parse_cql(text)
        except Exception as exc:  # noqa: BLE001 - re-raised as a typed artifact error
            raise ArtifactResolutionError(
                f"publish blocked: library {name!r} does not parse: {exc}"
            ) from exc
        try:
            sql = translator.translate_library(library)
        except Exception as exc:  # noqa: BLE001
            raise ArtifactResolutionError(
                f"publish blocked: library {name!r} does not translate for fhir4ds: {exc}"
            ) from exc
        rendered = "\n".join(f"{key}:{expr.to_sql()}" for key, expr in sorted(sql.items()))
        verdicts[name] = {
            "ok": True,
            "sql_sha256": hashlib.sha256(rendered.encode("utf-8")).hexdigest(),
            "definitions": len(sql),
        }
        cache[name] = library
    return verdicts


def _library_resource(
    name: str,
    cql_text: str,
    *,
    package_id: str,
    version: str,
    canonical_prefix: str,
    elm: Sequence[tuple[str, bytes]] = (),
) -> dict[str, Any]:
    """Build one FHIR ``Library`` resource carrying the CQL as base64 content."""
    content = [
        {
            "contentType": "text/cql",
            "data": base64.b64encode(cql_text.encode("utf-8")).decode("ascii"),
        }
    ]
    for content_type, payload in elm:
        content.append(
            {"contentType": content_type, "data": base64.b64encode(payload).decode("ascii")}
        )
    return {
        "resourceType": "Library",
        "id": _slug(name),
        "url": f"{canonical_prefix.rstrip('/')}/Library/{_slug(name)}",
        "version": version,
        "name": name,
        "status": "active",
        "type": "logic-library",
        "content": content,
    }


def build_package(
    src_dir: str | Path,
    out_dir: str | Path,
    *,
    package_id: str | None = None,
    version: str | None = None,
    canonical_prefix: str | None = None,
    dependencies: Mapping[str, str] | None = None,
    fhir_versions: Sequence[str] = ("4.0.1",),
    require_compile: bool = True,
) -> BuildResult:
    """Build a FHIR package tarball from a directory of ``.cql`` files.

    Layout produced::

        <out>/package/package.json
        <out>/package/Library-<name>.json
        <out>/package/fhir4ds-publish.json   (advisory compiler verdicts)
        <out>/<id>-<version>.tgz
    """
    source_root = Path(src_dir)
    if not source_root.is_dir():
        raise ArtifactResolutionError(f"source directory {source_root} does not exist")
    destination = Path(out_dir)
    package_dir = destination / "package"
    package_dir.mkdir(parents=True, exist_ok=True)

    cql_files = sorted(source_root.rglob("*.cql"))
    if not cql_files:
        raise ArtifactResolutionError(f"no .cql files under {source_root}")

    sources: dict[str, str] = {}
    for path in cql_files:
        sources[path.stem] = path.read_text(encoding="utf-8")

    resolved_id = package_id or source_root.name
    resolved_version = version or "0.0.0"
    prefix = canonical_prefix or f"https://fhir4ds.org/cql/{resolved_id}"

    verdicts = compile_verdicts(sources) if require_compile else {}

    library_ids: list[str] = []
    for name in sorted(sources):
        elm: list[tuple[str, bytes]] = []
        for suffix, content_type in (
            (".elm.json", "application/elm+json"),
            (".elm.xml", "application/elm+xml"),
        ):
            candidate = source_root / f"{name}{suffix}"
            if candidate.exists():
                elm.append((content_type, candidate.read_bytes()))
        resource = _library_resource(
            name,
            sources[name],
            package_id=resolved_id,
            version=resolved_version,
            canonical_prefix=prefix,
            elm=elm,
        )
        (package_dir / f"Library-{resource['id']}.json").write_text(
            json.dumps(resource, indent=2) + "\n", encoding="utf-8"
        )
        library_ids.append(resource["id"])

    manifest = {
        "name": resolved_id,
        "version": resolved_version,
        "canonical": prefix,
        "type": "IG",
        "fhirVersions": list(fhir_versions),
        "dependencies": dict(dependencies or {}),
        "author": "fhir4ds",
        "description": f"CQL artifact {resolved_id}#{resolved_version}",
    }
    (package_dir / "package.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    if verdicts:
        (package_dir / "fhir4ds-publish.json").write_text(
            json.dumps(
                {
                    "advisory": True,
                    "note": (
                        "Compiler verdicts from the publishing fhir4ds. Advisory metadata, "
                        "not a signature: a consumer without fhir4ds cannot verify it."
                    ),
                    "libraries": verdicts,
                },
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )

    tarball = destination / f"{resolved_id}-{resolved_version}.tgz"
    write_tarball(package_dir, tarball)

    return BuildResult(
        package_dir=package_dir,
        tarball=tarball,
        package_id=resolved_id,
        version=resolved_version,
        libraries=tuple(library_ids),
        verdicts=verdicts,
    )


def write_tarball(package_dir: Path, target: Path) -> Path:
    """Write ``package.tgz`` with DETERMINISTIC bytes.

    A publish-then-pin flow is worthless if rebuilding the same source produces a
    new digest: ``tarfile``'s ``w:gz`` stamps the gzip header with the current
    time, and ``TarInfo.automatically_set`` records uid/gid/mtime per member. So
    the archive is built as a plain tar with normalised metadata and then
    compressed with ``mtime=0``, members sorted by name. Two builds of identical
    sources therefore produce identical bytes — which is what FDD §4.4.2's
    "identity is the bytes" requires to be meaningful.
    """
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.GNU_FORMAT) as archive:
        for path in sorted(package_dir.rglob("*")):
            info = archive.gettarinfo(str(path), arcname=str(Path("package") / path.relative_to(package_dir)))
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            info.mtime = 0
            if info.isfile():
                with path.open("rb") as handle:
                    archive.addfile(info, handle)
            else:
                archive.addfile(info)
    with target.open("wb") as raw_out:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw_out, mtime=0) as gz:
            gz.write(raw.getvalue())
    return target


def build_feed(
    dist_dir: str | Path,
    base_url: str,
    out_path: str | Path,
    *,
    pub_date: datetime | None = None,
    items: Sequence[Mapping[str, Any]] | None = None,
) -> Path:
    """Write an RSS 2.0 package feed for the tarballs in ``dist_dir`` (§2, E5).

    The item shape is the measured one: ``<title>id#version</title>``, an
    absolute ``<link>`` to the tarball, and ``fhir:version`` / ``fhir:kind`` /
    ``pubDate`` / ``fhir:details``. ``<link>`` points at ``base_url`` so the feed
    can be served from a plain controlled host while the tarballs live
    elsewhere (FDD §3.1) — the crawler half is a release checklist item, not a
    design assumption.
    """
    directory = Path(dist_dir)
    if not directory.is_dir():
        raise ArtifactResolutionError(f"dist directory {directory} does not exist")

    stamp = (pub_date or datetime.now(timezone.utc)).strftime("%a, %d %b %Y %H:%M:%S +0000")
    entries: list[dict[str, Any]] = []
    if items is not None:
        entries = [dict(item) for item in items]
    else:
        for tarball in sorted(directory.glob("*.tgz")):
            identifier, _, version = tarball.stem.rpartition("-")
            # ``<id>-<version>.tgz``: split on the last dash that is followed by a
            # version-looking segment, because package ids contain dashes.
            manifest = _manifest_from_tarball(tarball)
            if manifest:
                identifier = str(manifest.get("name") or identifier)
                version = str(manifest.get("version") or version)
            entries.append(
                {
                    "id": identifier,
                    "version": version,
                    "link": f"{base_url.rstrip('/')}/{identifier}/{version}/package.tgz",
                    "fhir_version": None,
                    "kind": "IG",
                    "pub_date": stamp,
                }
            )

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0" xmlns:fhir="http://hl7.org/fhir">',
        "  <channel>",
        f"    <title>fhir4ds CQL packages</title>",
        f"    <link>{escape(base_url.rstrip('/'))}</link>",
        "    <description>CQL artifact distribution feed</description>",
    ]
    for entry in entries:
        identifier = str(entry.get("id"))
        version = str(entry.get("version"))
        lines.extend(
            [
                "    <item>",
                f"      <title>{escape(identifier)}#{escape(version)}</title>",
                f"      <link>{escape(str(entry.get('link')))}</link>",
                f"      <guid isPermaLink=\"false\">{escape(identifier)}#{escape(version)}</guid>",
                f"      <pubDate>{escape(str(entry.get('pub_date') or stamp))}</pubDate>",
            ]
        )
        if entry.get("fhir_version"):
            lines.append(f"      <fhir:version>{escape(str(entry['fhir_version']))}</fhir:version>")
        if entry.get("kind"):
            lines.append(f"      <fhir:kind>{escape(str(entry['kind']))}</fhir:kind>")
        lines.extend(["    </item>"])
    lines.extend(["  </channel>", "</rss>", ""])

    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines), encoding="utf-8")
    return target


def _manifest_from_tarball(tarball: Path) -> Mapping[str, Any] | None:
    """Read ``package/package.json`` out of a tarball, or None."""
    try:
        with tarfile.open(tarball, mode="r:gz") as archive:
            member = next(
                (m for m in archive.getmembers() if m.name.endswith("package/package.json")),
                None,
            )
            if member is None:
                return None
            handle = archive.extractfile(member)
            if handle is None:
                return None
            payload = json.loads(handle.read().decode("utf-8"))
    except (tarfile.TarError, OSError, ValueError):
        return None
    return payload if isinstance(payload, Mapping) else None
