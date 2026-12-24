"""Locate or fetch the data of the fhir4ds reference tutorials (RT-F, AMUX-339).

Every tutorial notebook uses this one helper. It is INLINED into each notebook's bootstrap cell by
``scripts/build_reference_notebooks.py`` (a test fails if an embedded copy differs from this file),
so a notebook never downloads and runs code - only data.

``tutorial_data(name)`` returns the local directory of a named dataset and ``fixture(name, *parts)``
one file inside it. The lookup order:

1. ``FHIR4DS_TUTORIAL_DATA_DIR`` is set: that directory must contain ``<name>/`` (offline).
   Any other layout is an error that names what was looked for.
2. This file sits inside a fhir4ds checkout: the checkout's
   ``examples/reference-workflows/fixtures/<name>``.
3. Otherwise every file of ``<name>`` listed in ``_checksums.json`` is downloaded from
   ``https://raw.githubusercontent.com/fhir4ds/fhir4ds/<PINNED_COMMIT>/examples/reference-workflows/fixtures/<name>/...``
   and verified against its sha256. A missing file or any mismatch raises ``TutorialDataError``.

``repo_path(*parts)`` returns a path inside the checkout (for data that ships with the repository,
such as an official measure fixture); without a checkout it raises ``TutorialDataError`` naming the
clone command.
"""

from __future__ import annotations

import hashlib
import json
import os
import urllib.request
from pathlib import Path

PINNED_COMMIT = "dbfe9a13b12"  # a dev commit whose fixtures are already public
RAW_BASE = f"https://raw.githubusercontent.com/fhir4ds/fhir4ds/{PINNED_COMMIT}/examples/reference-workflows/fixtures"
DATASETS = ("synthea_v4_tutorial", "desynpuf_inpatient_tutorial", "bcda_v3_tutorial")


class TutorialDataError(RuntimeError):
    """The tutorial data could not be located or does not match its checksum."""


def checkout_root() -> Path | None:
    """The fhir4ds checkout, or None when the helper is not running inside one.

    ``FHIR4DS_REPO_ROOT`` names it explicitly (the notebook runner sets it, because the helper is
    inlined into a notebook cell and has no ``__file__`` there). Otherwise this file's own location.
    """
    named = os.environ.get("FHIR4DS_REPO_ROOT")
    if named:
        return _is_checkout(Path(named))
    module = globals().get("__file__")
    if module:
        for parent in Path(module).resolve().parents:
            found = _is_checkout(parent)
            if found is not None:
                return found
    return None


def _is_checkout(directory: Path) -> Path | None:
    if (directory / "pyproject.toml").is_file() and (directory / "examples" / "reference-workflows").is_dir():
        return directory
    return None


def _checksums() -> dict:
    if "__TUTORIAL_CHECKSUMS__" in globals():
        return __TUTORIAL_CHECKSUMS__  # noqa: F821 - replaced by the generator with the content of _checksums.json
    return json.loads(Path(__file__).with_name("_checksums.json").read_text(encoding="utf-8"))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def tutorial_data(name: str, *, download_dir: Path | None = None) -> Path:
    """The local directory of dataset ``name`` (see the module docstring for the lookup order)."""
    if name not in DATASETS:
        raise TutorialDataError(f"unknown tutorial dataset {name!r}; known: {', '.join(DATASETS)}")
    offline = os.environ.get("FHIR4DS_TUTORIAL_DATA_DIR")
    if offline:
        candidate = Path(offline) / name
        if not candidate.is_dir():
            raise TutorialDataError(
                f"FHIR4DS_TUTORIAL_DATA_DIR is {offline!r} but it has no {name!r} directory: the variable names the "
                f"directory that CONTAINS the datasets ({', '.join(DATASETS)})")
        return _verify(candidate, name, required=False)
    root = checkout_root()
    if root is not None:
        return _verify(root / "examples" / "reference-workflows" / "fixtures" / name, name, required=False)
    return _download(name, download_dir or Path.home() / ".cache" / "fhir4ds-tutorials")


def fixture(name: str, *parts: str, download_dir: Path | None = None) -> Path:
    """One file of a dataset, e.g. ``fixture("synthea_v4_tutorial", "csv", "patients.csv")``."""
    path = tutorial_data(name, download_dir=download_dir).joinpath(*parts)
    if not path.is_file():
        raise TutorialDataError(f"{path} does not exist")
    return path


def repo_path(*parts: str) -> Path:
    """A path inside the checkout. Raises with the clone command when not running from one."""
    root = checkout_root()
    if root is None:
        raise TutorialDataError(
            "this path exists only inside a fhir4ds checkout: clone the repository "
            "(git clone https://github.com/fhir4ds/fhir4ds.git) and run the notebook from it")
    path = root.joinpath(*parts)
    if not path.exists():
        raise TutorialDataError(f"{path} is missing in this checkout (a submodule not initialised? "
                                "run: git submodule update --init tests/data/ecqm-content-qicore-2025)")
    return path


def _verify(directory: Path, name: str, *, required: bool) -> Path:
    """Check every listed file. ``required``: a listed file must be present (after a download)."""
    expected = _checksums().get(name, {})
    present = {str(p.relative_to(directory)) for p in directory.rglob("*") if p.is_file()}
    problems = []
    for relative, digest in sorted(expected.items()):
        if relative not in present:
            if required:
                problems.append(f"{relative}: missing")
            continue
        actual = _sha256(directory / relative)
        if actual != digest:
            problems.append(f"{relative}: sha256 {actual} != pinned {digest}")
    extra = sorted(present - set(expected))
    if extra:
        problems.append("not in the pinned list: " + ", ".join(extra[:5]))
    if problems:
        raise TutorialDataError(f"tutorial dataset {name!r} at {directory} does not match _checksums.json: "
                                + "; ".join(problems))
    return directory


def _download(name: str, base: Path) -> Path:
    import tempfile

    files = _checksums().get(name, {})
    if not files:
        raise TutorialDataError(f"no pinned file list for {name!r}")
    base.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base) as temporary:
        staging = Path(temporary) / name
        for relative, digest in sorted(files.items()):
            target = staging / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            url = f"{RAW_BASE}/{name}/{relative}"
            try:
                with urllib.request.urlopen(url, timeout=60) as response:
                    data = response.read()
            except OSError as error:
                raise TutorialDataError(f"could not download {url}: {error}") from error
            actual = hashlib.sha256(data).hexdigest()
            if actual != digest:
                raise TutorialDataError(f"{url}: sha256 {actual} != pinned {digest}")
            target.write_bytes(data)
        destination = base / name
        if destination.exists():
            import shutil

            shutil.rmtree(destination)
        staging.rename(destination)
    return _verify(destination, name, required=True)
