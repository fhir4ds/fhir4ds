"""Hardened FHIR package-feed parsing (FDD §4.9, F-8).

A feed is arbitrary bytes from any of the 83 third-party hosts registered in
``FHIR/ig-registry`` ``package-feeds.json``. ``xml.etree`` expands internal
entities, so a "billion laughs" payload is a few hundred bytes: every defence in
this module exists because the input is untrusted, and each one raises a typed
:class:`~fhir4ds.cql.artifacts.errors.FeedParseError` that says which defence
fired rather than leaking an XML library exception.

Tolerances are equally deliberate: the shape varies across 83 operators, so a
missing ``fhir:version``/``fhir:kind``/``pubDate`` is accepted, while an item
with no ``<title>`` or no ``<link>`` is rejected (it names no artifact and no
bytes).
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Iterable

from .errors import FeedParseError
from .types import FeedItem

__all__ = ["MAX_FEED_BYTES", "parse_feed"]

#: Documented byte cap, applied BEFORE any XML work (FDD §4.9). The largest
#: measure of record is ``https://hl7.org/fhir/package-feed.xml`` at 119,643
#: bytes for 149 items, so 8 MiB is two orders of magnitude of headroom while
#: still bounding a hostile body.
MAX_FEED_BYTES = 8 * 1024 * 1024

_FHIR_NS = "http://hl7.org/fhir"
_DOCTYPE_OR_ENTITY = re.compile(rb"<!\s*(?:DOCTYPE|ENTITY)", re.IGNORECASE)
#: ``…/<version>/package.tgz`` — the version segment the link actually serves.
_LINK_VERSION = re.compile(r"/([^/]+)/package\.tgz$")


def _localname(tag: object) -> str:
    """Tag name without its ``{namespace}`` prefix."""
    text = str(tag)
    return text.rsplit("}", 1)[-1] if "}" in text else text


def _find_text(item: ET.Element, localname: str) -> str | None:
    for child in item:
        if _localname(child.tag) == localname:
            value = (child.text or "").strip()
            if value:
                return value
    return None


def _link_version(link: str) -> str | None:
    match = _LINK_VERSION.search(link)
    return match.group(1) if match else None


def parse_feed(data: bytes, *, feed_url: str | None = None) -> tuple[FeedItem, ...]:
    """Parse RSS feed bytes into :class:`FeedItem` values.

    Raises :class:`FeedParseError` for an oversized body, a ``DOCTYPE``/
    ``ENTITY`` declaration, a non-RSS root, malformed XML, or an item missing
    its ``<title>``/``<link>``.

    The ``<title>`` is split on the LAST ``#`` (package ids contain dots, never a
    ``#``), and the link's own version segment is recorded separately so a
    title-vs-link disagreement is visible instead of silently resolved (E4).
    """
    if not isinstance(data, (bytes, bytearray)):
        raise FeedParseError(
            f"feed body must be bytes, got {type(data).__name__}", feed_url=feed_url
        )
    if len(data) > MAX_FEED_BYTES:
        raise FeedParseError(
            f"feed body is {len(data)} bytes, over the documented {MAX_FEED_BYTES}-byte cap",
            feed_url=feed_url,
        )
    if _DOCTYPE_OR_ENTITY.search(data):
        raise FeedParseError(
            "feed declares DOCTYPE/ENTITY; entity expansion is refused "
            "(xml.etree expands internal entities, so a few hundred bytes can be a bomb)",
            feed_url=feed_url,
        )

    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise FeedParseError(f"feed is not well-formed XML: {exc}", feed_url=feed_url) from exc

    if _localname(root.tag).lower() != "rss":
        raise FeedParseError(
            f"feed root element is <{_localname(root.tag)}>, expected <rss>",
            feed_url=feed_url,
        )

    channel = next((c for c in root if _localname(c.tag).lower() == "channel"), None)
    if channel is None:
        raise FeedParseError("feed has no <channel> element", feed_url=feed_url)

    items: list[FeedItem] = []
    for element in channel:
        if _localname(element.tag).lower() != "item":
            continue
        items.append(_parse_item(element, feed_url=feed_url))
    return tuple(items)


def _parse_item(item: ET.Element, *, feed_url: str | None) -> FeedItem:
    title = _find_text(item, "title")
    link = _find_text(item, "link")
    if not title:
        raise FeedParseError("feed item carries no <title>", feed_url=feed_url)
    if not link:
        raise FeedParseError(
            f"feed item {title!r} carries no <link>", feed_url=feed_url
        )

    identifier, sep, version = title.rpartition("#")
    if not sep:
        # Some operators publish a bare package id with no version. Keep the id
        # and leave the version unset rather than inventing one.
        identifier, version = title.strip(), ""

    return FeedItem(
        id=identifier.strip(),
        version=version.strip() or None,
        link=link,
        link_version=_link_version(link),
        fhir_version=_find_text(item, "version"),
        kind=_find_text(item, "kind"),
        pub_date=_find_text(item, "pubDate"),
        details=_find_text(item, "details"),
        guid=_find_text(item, "guid"),
    )


def feed_items_for(data: bytes, package_id: str, *, feed_url: str | None = None) -> tuple[FeedItem, ...]:
    """Convenience filter: every item of a feed that names ``package_id``."""
    return tuple(i for i in parse_feed(data, feed_url=feed_url) if i.id == package_id)


def iter_versions(items: Iterable[FeedItem]) -> tuple[str, ...]:
    """Sorted versions advertised by ``items`` (None entries dropped)."""
    return tuple(sorted({i.version for i in items if i.version}))
