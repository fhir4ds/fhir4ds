"""Feed hardening (FDD §4.9 / F-8, evidence E4/E5).

A feed is arbitrary bytes from any of 83 third-party hosts, so the tests here
are mostly about what ``parse_feed`` REFUSES.
"""

from __future__ import annotations

import pytest

from ..errors import FeedParseError
from ..feed import MAX_FEED_BYTES, parse_feed
from .fixtures import feed_xml

ITEMS = [
    {
        "title": "hl7.fhir.uv.cql#2.0.0",
        "link": "https://packages.simplifier.net/hl7.fhir.uv.cql/2.0.0/package.tgz",
        "pub_date": "Mon, 01 Dec 2025 00:00:00 +0000",
        "fhir_version": "4.0.1",
        "kind": "IG",
        "details": "abc1234",
    },
    {
        # The E4 hazard: title says one version, the served path another.
        "title": "hl7.fhir.uv.cg-incubator#1.0.0-ballot",
        "link": "http://hl7.org/fhir/uv/cg-incubator/1.0.0-202701-ballot/package.tgz",
        "kind": "IG",
    },
    {
        "title": "hl7.fhir.us.core#7.0.0",
        "link": "https://packages.fhir.org/hl7.fhir.us.core/7.0.0",
    },
]


def test_live_shaped_feed_parses_with_tolerated_optional_fields():
    items = parse_feed(feed_xml(ITEMS))
    assert [i.id for i in items] == [
        "hl7.fhir.uv.cql",
        "hl7.fhir.uv.cg-incubator",
        "hl7.fhir.us.core",
    ]
    assert items[0].fhir_version == "4.0.1"
    assert items[0].kind == "IG"
    assert items[0].details == "abc1234"
    # Missing fhir:version/kind/pubDate on other items is tolerated (§4.9).
    assert items[2].fhir_version is None
    assert items[2].kind is None


def test_title_version_and_link_version_are_recorded_separately():
    items = parse_feed(feed_xml(ITEMS))
    hazard = items[1]
    assert hazard.version == "1.0.0-ballot"
    assert hazard.link_version == "1.0.0-202701-ballot"
    assert hazard.version_disagreement == ("1.0.0-ballot", "1.0.0-202701-ballot")
    assert items[0].version_disagreement is None


def test_title_is_split_on_the_last_hash_only():
    items = parse_feed(feed_xml([{"title": "a.b.c#1.0#2.0", "link": "https://x/p.tgz"}]))
    assert items[0].id == "a.b.c#1.0"
    assert items[0].version == "2.0"


def test_a_title_without_a_version_keeps_the_id_and_no_version():
    items = parse_feed(feed_xml([{"title": "bare.package", "link": "https://x/p.tgz"}]))
    assert items[0].id == "bare.package"
    assert items[0].version is None
    assert items[0].ref is None


def test_doctype_and_entity_declarations_are_refused():
    payload = (
        b'<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY a "aaaa">]>'
        b'<rss version="2.0"><channel><item><title>x#1</title>'
        b"<link>https://x/p.tgz</link></item></channel></rss>"
    )
    with pytest.raises(FeedParseError, match="DOCTYPE/ENTITY"):
        parse_feed(payload)


def test_oversized_body_is_refused_before_parsing():
    blob = b"<rss>" + b"x" * (MAX_FEED_BYTES + 1)
    with pytest.raises(FeedParseError, match="over the documented"):
        parse_feed(blob)


def test_a_non_rss_root_is_refused():
    with pytest.raises(FeedParseError, match="expected <rss>"):
        parse_feed(b'<?xml version="1.0"?><feed><entry/></feed>')


def test_malformed_xml_is_a_typed_error():
    with pytest.raises(FeedParseError, match="not well-formed"):
        parse_feed(b"<rss><channel>")


def test_item_without_title_or_link_is_refused():
    with pytest.raises(FeedParseError, match="no <title>"):
        parse_feed(b'<rss version="2.0"><channel><item><link>u</link></item></channel></rss>')
    with pytest.raises(FeedParseError, match="no <link>"):
        parse_feed(b'<rss version="2.0"><channel><item><title>x#1</title></item></channel></rss>')


def test_non_bytes_input_is_refused():
    with pytest.raises(FeedParseError, match="must be bytes"):
        parse_feed("<rss/>")  # type: ignore[arg-type]


def test_channel_without_items_yields_no_items():
    assert parse_feed(feed_xml([])) == ()


def test_feed_url_is_included_in_the_error_for_operators():
    with pytest.raises(FeedParseError, match="feed: https://feed.test/x.xml"):
        parse_feed(b"<nope/>", feed_url="https://feed.test/x.xml")
