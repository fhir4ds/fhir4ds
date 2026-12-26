"""Locate or fetch the data of the fhir4ds reference tutorials (RT-F, AMUX-339).

Every tutorial notebook uses this one helper. It is INLINED into each notebook's bootstrap cell by
``scripts/build_reference_notebooks.py`` (a test fails if an embedded copy differs from this file),
so a notebook never downloads and runs code - only data.

``tutorial_data(name)`` returns the local directory of a named dataset and ``fixture(name, *parts)``
one file inside it. The lookup order:

1. ``FHIR4DS_TUTORIAL_DATA_DIR`` is set: that directory must contain ``<name>/`` (offline).
   Any other layout is an error that names what was looked for.
2. Inside a fhir4ds checkout: the checkout's ``examples/reference-workflows/fixtures/<name>``.
   The checkout is the one named by ``FHIR4DS_REPO_ROOT``, else the one this file sits in, else
   (in a notebook cell, which has no ``__file__``) the one the current directory sits in.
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
        return _is_checkout(Path(named)) or _error_not_a_checkout(Path(named))
    module = globals().get("__file__")
    start = Path(module).resolve().parent if module else None
    if start is not None:
        found = _walk_up(start)
        if found is not None:
            return found
    # In a notebook cell this helper has no __file__: a user sitting in a clone is found from there.
    try:
        return _walk_up(Path.cwd())
    except OSError:
        return None


def _walk_up(start: Path) -> Path | None:
    for parent in (start, *start.resolve().parents):
        found = _is_checkout(parent)
        if found is not None:
            return found
    return None


def _error_not_a_checkout(directory: Path) -> None:
    raise TutorialDataError(f"FHIR4DS_REPO_ROOT is {directory!r}, which is not a fhir4ds checkout "
                            "(no pyproject.toml beside examples/reference-workflows)")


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
        return _verify(candidate, name)
    root = checkout_root()
    if root is not None:
        return _verify(root / "examples" / "reference-workflows" / "fixtures" / name, name)
    base = download_dir or Path.home() / ".cache" / "fhir4ds-tutorials"
    cached = base / name
    if cached.is_dir():
        try:
            return _verify(cached, name)  # already fetched and intact: no network
        except TutorialDataError:
            pass
    return _download(name, base)


def _is_pinned(name: str, relative: str) -> bool:
    return relative in _checksums().get(name, {})


def fixture(name: str, *parts: str, download_dir: Path | None = None) -> Path:
    """One PINNED file of a dataset, e.g. ``fixture("synthea_v4_tutorial", "csv", "patients.csv")``.

    Only a file listed in ``_checksums.json`` is served here, so nothing a notebook reads through this
    function is unverified. A file that is not pinned raises: ask for it with ``variant``.
    """
    directory = tutorial_data(name, download_dir=download_dir)
    path = directory.joinpath(*parts)
    relative = str(Path(*parts))
    if not _is_pinned(name, relative):
        raise TutorialDataError(f"{relative} is not a pinned file of {name!r} (the pinned files are in "
                                f"_checksums.json). A file the reference workflow adds beside the dataset is read "
                                f"with variant(), which returns the sha256 of what was read.")
    if not path.is_file():
        raise TutorialDataError(f"{path} does not exist")
    return path


def variant(name: str, *parts: str, download_dir: Path | None = None) -> tuple[Path, str]:
    """An UNPINNED file beside a dataset (today the reference workflow's ``variants/`` trees), read
    explicitly: returns the path and the sha256 of the file as read, so a notebook can state it.
    Not available from a download, which fetches the pinned files only."""
    directory = tutorial_data(name, download_dir=download_dir)
    path = directory.joinpath(*parts)
    if not path.is_file():
        raise TutorialDataError(f"{path} does not exist (variants ship with a checkout, not with a download)")
    return path, _sha256(path)


def unpinned_files(name: str, download_dir: Path | None = None) -> list[Path]:
    """Files beside a dataset that the pin does not cover. Their presence is not an error."""
    directory = tutorial_data(name, download_dir=download_dir)
    pinned = _checksums().get(name, {})
    return sorted(p for p in directory.rglob("*") if p.is_file() and str(p.relative_to(directory)) not in pinned)


def repo_path(*parts: str) -> Path:
    """A path inside the checkout. Raises with the clone command when not running from one."""
    root = checkout_root()
    if root is None:
        raise TutorialDataError(
            "this path exists only inside a fhir4ds checkout: clone the repository "
            "(git clone https://github.com/fhir4ds/fhir4ds.git) and run the notebook from it")
    path = root.joinpath(*parts)
    if not path.exists():
        raise TutorialDataError(f"{path} is missing in this checkout (a submodule not initialised? the tutorials "
                                "read two: run git submodule update --init tests/data/ecqm-content-qicore-2025 "
                                "tests/data/dqm-content-cms-2025)")
    return path


def _verify(directory: Path, name: str) -> Path:
    """Every pinned file: present and matching its sha256. Files outside the pin are left alone."""
    expected = _checksums().get(name, {})
    if not directory.is_dir():
        raise TutorialDataError(f"tutorial dataset {name!r}: no directory at {directory}")
    present = {str(p.relative_to(directory)) for p in directory.rglob("*") if p.is_file()}
    problems = []
    for relative, digest in sorted(expected.items()):
        if relative not in present:
            # a listed file is required everywhere: a partial dataset is not the dataset
            problems.append(f"{relative}: missing")
            continue
        actual = _sha256(directory / relative)
        if actual != digest:
            problems.append(f"{relative}: sha256 {actual} != pinned {digest}")
    # Files that are not pinned (the reference workflow's variants/) do not violate anything by
    # existing: only the pinned files are verified here, and fixture() serves pinned files only.
    if problems:
        raise TutorialDataError(f"tutorial dataset {name!r} at {directory} does not match _checksums.json: "
                                + "; ".join(problems[:8])
                                + f". Fetch it again: git checkout -- examples/reference-workflows/fixtures/{name} "
                                  "(in a checkout), or unset FHIR4DS_TUTORIAL_DATA_DIR to download the pinned copy")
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
    return _verify(destination, name)
