"""The deployed site must advertise the version the repo releases (FHIR4-196).

Two checks, one module, no secrets:

- ``built <index.html>``: the version badge in the BUILT landing page equals the
  repo's release version. Catches a stale build before the artifact is uploaded.
- ``live <url>``: the DEPLOYED landing page equals it, polled for a bounded time
  because Pages propagation is asynchronous right after ``deploy-pages`` succeeds.
  This is the check that would have caught v0.0.30 sitting undeployed for nine
  days: if the deploy quietly fails or serves the previous release, the job goes
  red instead of green-with-a-stale-site.

The source of truth is ``pyproject.toml``'s ``[project] version``: the one value
the release flow moves, and the value ``fhir4ds/tests/test_version.py`` already
pins every other release surface to — the homepage ``PRODUCT_VERSION`` constant
among them — so this module closes the loop from repo to deployed artifact
without inventing a second authority.
"""

from __future__ import annotations

import argparse
import re
import sys
import time
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

#: the badge the landing page renders (``v{PRODUCT_VERSION}`` in
#: ``web/website/src/pages/index.tsx``); the built page carries a hashed CSS
#: module suffix, so the class token is matched by prefix.
_BADGE_CLASS = "versionBadge"
_VERSION_TEXT = re.compile(r"v([0-9]+(?:\.[0-9]+)*)")


def _version_from_text_fallback(text: str) -> str:
    """The Python 3.10 fallback: the ``[project]`` table's own ``version`` line,
    scoped so another table's version cannot match (``[^\\[]*?`` cannot cross
    into the next table header). (``tomllib`` is the real parser; this serves
    only interpreters without one, so no dependency grows.)"""
    match = re.search(r'(?m)^\[project\]$[^\[]*?^version\s*=\s*"([^"]+)"', text)
    if match is None:
        raise ValueError("pyproject.toml carries no [project] version; parse it by hand")
    return match.group(1)


def pyproject_version(root: Path) -> str:
    """The release version of the checkout at ``root`` (``[project] version``).

    ``tomllib`` is the parser (the workflow runs Python 3.11); the text fallback
    serves Python 3.10 test environments, which have no TOML parser installed
    and must not grow a dependency for this.
    """
    text = (root / "pyproject.toml").read_text(encoding="utf-8")
    try:
        import tomllib  # Python 3.11+
    except ModuleNotFoundError:
        return _version_from_text_fallback(text)
    return tomllib.loads(text)["project"]["version"]


def release_version(root: Path) -> str:
    """The version the repo releases: identical to :func:`pyproject_version`,
    kept as its own name because it is the deploy check's intent."""
    return pyproject_version(root)


class _BadgeParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.version: str | None = None
        self._in_badge = False
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "span" and any(
            (value or "").split() and (value or "").split()[0].startswith(_BADGE_CLASS)
            for name, value in attrs
            if name == "class"
        ):
            self._in_badge = True
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._in_badge:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "span" and self._in_badge:
            match = _VERSION_TEXT.search("".join(self._text).strip())
            if match is not None and self.version is None:
                self.version = match.group(1)
            self._in_badge = False


def badge_version(html: str) -> str | None:
    """The version the landing page's badge advertises, or ``None`` if it has none."""
    parser = _BadgeParser()
    parser.feed(html)
    return parser.version


def _fail(message: str) -> None:
    print(f"DEPLOYED-VERSION CHECK FAILED: {message}", file=sys.stderr)
    raise SystemExit(1)


def check_built(page: Path, root: Path) -> str:
    """The built landing page must carry the release version, or the job fails."""
    expected = release_version(root)
    found = badge_version(page.read_text(encoding="utf-8"))
    if found is None:
        _fail(f"{page} carries no version badge at all")
    if found != expected:
        _fail(f"the built landing page advertises v{found}, the repo releases v{expected}")
    print(f"built landing page advertises v{found}, the repo releases v{expected}: match")
    return found


def check_live(url: str, expected: str, *, attempts: int = 24, delay: float = 5.0, fetch=None) -> str:
    """The deployed landing page must show ``expected`` within the poll budget.

    ``fetch`` (a ``url -> html`` callable, network by default) is injectable so
    the polling logic is unit-tested without a network.
    """
    if fetch is None:
        def fetch(candidate: str) -> str:
            with urllib.request.urlopen(candidate, timeout=30) as response:
                return response.read().decode("utf-8")

    for attempt in range(1, attempts + 1):
        try:
            found = badge_version(fetch(url))
        except OSError:
            # a transient network error is "not yet", not a verdict: the poll
            # budget absorbs it and the check fails only if it never recovers
            found = None
        if found == expected:
            print(f"deployed page at {url} advertises v{found} (attempt {attempt}): match")
            return found
        print(f"deployed page at {url} shows {found!r}, waiting for v{expected} ({attempt}/{attempts})")
        if attempt < attempts:
            time.sleep(delay)
    _fail(f"the deployed page at {url} stayed stale (expected v{expected})")
    raise AssertionError("unreachable")  # _fail raises


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    built = sub.add_parser("built", help="check the built landing page against the release")
    built.add_argument("page", type=Path)
    live = sub.add_parser("live", help="poll the deployed landing page for the release")
    live.add_argument("url")
    live.add_argument("--attempts", type=int, default=24)
    live.add_argument("--delay", type=float, default=5.0)
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[1]
    if args.mode == "built":
        check_built(args.page, root)
    else:
        check_live(args.url, release_version(root), attempts=args.attempts, delay=args.delay)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
