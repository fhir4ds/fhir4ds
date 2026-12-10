"""Package version consistency tests.

Two release-surface guards live here:

1. **Package metadata** — every package ``__init__`` that declares
   ``__version__`` plus ``pyproject.toml`` must equal the root version
   (enumerated from disk, so a new subpackage cannot drift).
2. **Release version sites** — the non-Python surfaces that CARRY the version
   and that a bump silently leaves behind (v0.0.29 QA-D10-003): the homepage
   ``PRODUCT_VERSION``, both ``vite.config.ts`` wheel fallbacks, the two
   website workers' wheel fallbacks, the Space ``Dockerfile`` pin, the
   notebooks' install pins, the website Playwright version assertion, and every
   committed wheel copy.

Before this guard, 15 of the 72 files carrying the version were checked and the
website/WASM surfaces were "guarded" by a build + typecheck, which compare
nothing. Compare against ``fhir4ds.__version__`` — never a literal, so the file
stays release-neutral.
"""

from __future__ import annotations

import re
from pathlib import Path

import importlib

import fhir4ds

REPO_ROOT = Path(__file__).resolve().parents[2]


def _version_packages() -> list[str]:
    """Every package in the tree whose __init__ declares __version__.

    Enumerated from disk rather than listed by hand: the hand-maintained list
    silently omitted ``fhir4ds.sqlquery``, which sat at the previous release
    version through a release bump. A new subpackage cannot drift now.
    """
    root = Path(__file__).resolve().parents[1]
    packages = []
    for init in sorted(root.rglob("__init__.py")):
        if "__pycache__" in init.parts:
            continue
        # Test-harness packages (e.g. fhir4ds.dqm.tests.conformance) carry
        # their OWN version for the runner and are not part of the public
        # release surface.
        if "tests" in init.parts or "conformance" in init.parts:
            continue
        if '__version__ = "' in init.read_text():
            packages.append(".".join(init.parent.relative_to(root.parent).parts))
    return packages


def test_every_package_version_matches_root() -> None:
    expected = fhir4ds.__version__
    packages = _version_packages()
    assert "fhir4ds" in packages and "fhir4ds.sqlquery" in packages
    mismatched = {}
    for name in packages:
        module = importlib.import_module(name)
        version = getattr(module, "__version__", None)
        if version != expected:
            mismatched[name] = version
    assert not mismatched, f"version drift vs {expected}: {mismatched}"


def test_pyproject_version_matches_public_root_version() -> None:
    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    match = re.search(
        r"(?ms)^\[project\]\s+.*?^version\s*=\s*\"([^\"]+)\"",
        pyproject.read_text(),
    )

    assert match is not None
    assert match.group(1) == fhir4ds.__version__


# ---------------------------------------------------------------------------
# Release version sites (QA-D10-003)
# ---------------------------------------------------------------------------

#: ``(path, pattern)``: every capture of ``pattern`` must equal the release
#: version. Patterns are written to match the ONE meaningful token per site, so
#: historical mentions (a release-notes entry, a commented example) do not need
#: to be rewritten or excluded.
RELEASE_VERSION_SITES: tuple[tuple[str, str], ...] = (
    # Homepage badge — the version the public site advertises.
    ("web/website/src/pages/index.tsx", r"PRODUCT_VERSION\s*=\s*[\"']([0-9][0-9.]*)[\"']"),
    # Build-time wheel fallbacks: a stale name here is a 404 in the browser
    # (micropip hands the HTML to zipfile -> BadZipFile).
    ("web/wasm-demo/vite.config.ts", r"fhir4ds_v2-([0-9][0-9.]*)-py3-none-any\.whl"),
    ("web/cql-clinic/vite.config.ts", r"fhir4ds_v2-([0-9][0-9.]*)-py3-none-any\.whl"),
    (
        "web/website/src/components/AutocodingDemo/workers/autocoding.worker.ts",
        r"FHIR4DS_WHEEL_FALLBACK\s*=\s*[\"']fhir4ds_v2-([0-9][0-9.]*)-py3-none-any\.whl[\"']",
    ),
    (
        "web/website/src/components/BulkPublishDemo/workers/pyodide.worker.ts",
        r"FHIR4DS_WHEEL_FALLBACK\s*=\s*[\"']fhir4ds_v2-([0-9][0-9.]*)-py3-none-any\.whl[\"']",
    ),
    # The Hugging Face Space installs from PyPI: a stale pin there serves the
    # PREVIOUS release at the public demo URL.
    ("deploy/hf-space/Dockerfile", r"fhir4ds-v2\[[^\]]*\]==([0-9][0-9.]*)"),
    # The website's Playwright spec DERIVES the badge text from
    # ``PRODUCT_VERSION`` (see ``test_specs_never_spell_a_wheel_version``), so
    # there is no literal there to check.
)

#: Notebook install pins (``fhir4ds-v2[measures]==X``), globbed so a new
#: notebook cannot be added unchecked.
NOTEBOOK_SITES = ("docs/notebooks/*.ipynb", r"fhir4ds-v2\[measures\]==([0-9][0-9.]*)")

#: Directories holding COMMITTED wheel copies. Each copy is downloaded by a
#: browser, so each must be the release being cut — a stale copy is the 0.0.18
#: / 0.0.27 dead-demo class. ``**`` covers the ``assets/`` copies the deploy
#: steps place beside the worker chunk.
WHEEL_COPY_GLOBS = (
    "web/cql-cleanroom/public",
    "web/cql-clinic/public",
    "web/viewing-room/public",
    "web/wasm-demo/public",
    "web/website/static/bulk-publisher-app",
    "web/website/static/wasm-app",
    "web/website/static/cql-clinic-app",
    "web/website/static/viewing-room-app",
    "web/website/static/cql-cleanroom",
    "fhir4ds/devserver/static-cleanroom",
)
WHEEL_REF = re.compile(r"fhir4ds_v2-([0-9][0-9.]*)-py3-none-any\.whl$")


def _site_files(root: Path | None = None) -> list[Path]:
    """Every file the release-version scan reads (existence asserted by a test)."""
    base = REPO_ROOT if root is None else root
    files = [base / rel for rel, _ in RELEASE_VERSION_SITES]
    files.extend(sorted(base.glob(NOTEBOOK_SITES[0])))
    return files


def _wheel_files(root: Path | None = None) -> list[Path]:
    base = REPO_ROOT if root is None else root
    found: list[Path] = []
    for rel in WHEEL_COPY_GLOBS:
        found.extend(sorted((base / rel).glob("fhir4ds_v2-*.whl")))
        found.extend(sorted((base / rel / "assets").glob("fhir4ds_v2-*.whl")))
    return found


def release_version_problems(
    expected: str, root: Path | None = None
) -> list[str]:
    """Sites whose recorded version is not *expected*.

    Parameterised on the expected version (rather than reading
    ``fhir4ds.__version__`` here) so a test can drive it with a synthetic
    release and prove the scan fails — a gate that cannot fail is decoration.
    """
    base = REPO_ROOT if root is None else root
    problems: list[str] = []

    for rel, pattern in RELEASE_VERSION_SITES:
        path = base / rel
        if not path.is_file():
            problems.append(f"{rel}: release-version site is missing")
            continue
        found = re.findall(pattern, path.read_text(encoding="utf-8", errors="replace"))
        if not found:
            problems.append(
                f"{rel}: no version found for /{pattern}/ — the site changed shape "
                f"and is no longer guarded"
            )
            continue
        for version in found:
            if version != expected:
                problems.append(f"{rel}: records {version}, expected {expected}")

    notebook_glob, notebook_pattern = NOTEBOOK_SITES
    notebooks = sorted(base.glob(notebook_glob))
    if not notebooks:
        problems.append(f"{notebook_glob}: no notebooks found; the pin check is vacuous")
    for path in notebooks:
        text = path.read_text(encoding="utf-8", errors="replace")
        found = re.findall(notebook_pattern, text)
        if not found:
            problems.append(f"{path.relative_to(base)}: no fhir4ds-v2[measures]== pin found")
        for version in found:
            if version != expected:
                problems.append(f"{path.relative_to(base)}: pins {version}, expected {expected}")

    wheels = _wheel_files(base)
    if not wheels:
        problems.append(f"{WHEEL_COPY_GLOBS!r}: no committed wheel copy found")
    for wheel in wheels:
        match = WHEEL_REF.match(wheel.name)
        rel = wheel.relative_to(base)
        if match is None:
            problems.append(f"{rel}: unrecognisable wheel name")
            continue
        if match.group(1) != expected:
            problems.append(
                f"{rel}: ships {match.group(1)}, expected {expected} "
                f"(rebuild the app against the {expected} wheel and re-copy it)"
            )
    return problems


def test_every_release_version_site_matches_root_version() -> None:
    problems = release_version_problems(fhir4ds.__version__)
    assert problems == [], "\n".join(problems)


def test_the_release_version_scan_reaches_every_site() -> None:
    """No site may be skipped silently: every listed file exists and is read."""
    missing = [str(p.relative_to(REPO_ROOT)) for p in _site_files() if not p.is_file()]
    assert missing == [], missing
    # 6 named sites + 5 notebooks; the wheels are checked through the glob.
    assert len(_site_files()) >= 11
    wheels = _wheel_files()
    assert len(wheels) >= 15, [str(w.relative_to(REPO_ROOT)) for w in wheels]


def test_the_release_version_check_fails_on_a_synthetic_release() -> None:
    """Prove the guard can fail: a version no site carries must be reported.

    This is the red half of QA-D10-003. Passing ``99.0.0`` makes EVERY site a
    mismatch, so an empty result here would mean the scan compares nothing.
    """
    problems = release_version_problems("99.0.0")
    flagged = {line.split(":", 1)[0] for line in problems}
    must_be_flagged = {
        "web/website/src/pages/index.tsx",
        "web/wasm-demo/vite.config.ts",
        "web/cql-clinic/vite.config.ts",
        "web/website/src/components/AutocodingDemo/workers/autocoding.worker.ts",
        "web/website/src/components/BulkPublishDemo/workers/pyodide.worker.ts",
        "deploy/hf-space/Dockerfile",
    }
    assert must_be_flagged <= flagged, sorted(must_be_flagged - flagged)
    assert any("docs/notebooks/" in line for line in problems), problems
    assert any("fhir4ds_v2-" in line and ".whl" in line for line in problems), problems


#: A Playwright spec (or any browser test) must never SPELL a release version:
#: the suite then goes red by construction on every bump, and the repair is
#: always "derive it". Wheel filenames are the concrete case (QA-D10-004).
_SPEC_GLOBS = (
    "web/*/tests/**/*.spec.ts",
    "web/*/tests/*.spec.ts",
    "web/website/tests/*.spec.ts",
)
_VERSIONED_WHEEL = re.compile(r"fhir4ds_v2-\d+\.\d+\.\d+-py3-none-any\.whl")


def test_specs_never_spell_a_wheel_version() -> None:
    offenders = []
    for pattern in _SPEC_GLOBS:
        for path in sorted(REPO_ROOT.glob(pattern)):
            text = path.read_text(encoding="utf-8", errors="replace")
            for match in _VERSIONED_WHEEL.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                offenders.append(f"{path.relative_to(REPO_ROOT)}:{line}: {match.group(0)}")
    assert offenders == [], (
        "a browser test hardcodes a versioned wheel name; derive it from public/ "
        "instead:\n" + "\n".join(offenders)
    )
