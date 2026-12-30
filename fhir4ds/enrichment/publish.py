"""Coherent, private publication of the standalone ``enrich run`` artifacts (AMUX-315).

The four files of one run are staged in the output directory, then swapped in
together: on any failure the previous complete set is put back, so the directory
never holds a run record from one run next to resources from another. Only the
managed file names are touched; everything else in the directory stays as it is.
"""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Mapping
from pathlib import Path
from tempfile import mkdtemp

RUN_FILES = ("enriched.ndjson", "enrichment_run.json", "conceptmap.json", "findings.json")
_STAGE_PREFIX = ".enrich-"
_PRIVATE_FILE = 0o600
_PRIVATE_DIR = 0o700


def same_file(a: Path, b: Path) -> bool:
    """Whether two paths name one file (through symlinks and hard links)."""
    if a.resolve() == b.resolve():
        return True
    return a.exists() and b.exists() and a.samefile(b)


def refuse_aliases(out_dir: Path, inputs: list[Path]) -> None:
    """An output must never be an input, nor live inside the output under a managed name."""
    out_resolved = out_dir.resolve()
    for source in inputs:
        if out_resolved == source.resolve() or (
            out_dir.exists() and source.exists() and out_dir.samefile(source)
        ):
            raise ValueError(f"the output directory aliases an input: {source}")
        if source.resolve().parent == out_resolved and source.name in RUN_FILES:
            raise ValueError(f"an input is a managed output name: {source}")


def publish_files(out_dir: Path, files: Mapping[str, str]) -> None:
    """Write ``files`` (managed name -> text) into ``out_dir`` as one private set."""
    unknown = sorted(set(files) - set(RUN_FILES))
    if unknown:
        raise ValueError(f"not managed enrichment artifacts: {unknown}")
    _prepare_private_dir(out_dir)
    for destination in (out_dir / name for name in RUN_FILES):
        if destination.is_symlink() or (destination.exists() and not destination.is_file()):
            raise ValueError(f"output destination is not a regular file: {destination}")
    # The staging directory is removed by hand: a rollback that could not put
    # every previous file back keeps it, because it then holds the only copy.
    stage = Path(mkdtemp(prefix=_STAGE_PREFIX, dir=out_dir))
    keep_stage = False
    try:
        staged = []
        for name, text in files.items():
            path = stage / name
            path.write_text(text, encoding="utf-8")
            os.chmod(path, _PRIVATE_FILE)
            staged.append(path)
        backup = stage / "previous"
        backup.mkdir(mode=0o700)
        moved: list[Path] = []
        published: list[Path] = []
        try:
            for destination in (out_dir / name for name in RUN_FILES):
                if destination.exists():
                    os.replace(destination, backup / destination.name)
                    moved.append(destination)
            for path in staged:
                os.replace(path, out_dir / path.name)
                published.append(out_dir / path.name)
        except BaseException:
            if not rollback_publication("enrichment", backup, published, moved):
                keep_stage = True
            raise
    finally:
        if not keep_stage:
            shutil.rmtree(stage)


def rollback_publication(
    label: str, backup: Path, published: list[Path], moved: list[Path]
) -> bool:
    """Undo a failed publication as far as the filesystem allows.

    Every action is attempted: one ``OSError`` never stops the next. Returns
    ``True`` when the output directory holds the previous set again. Otherwise it
    reports the failure on stderr (``<label> publication rollback incomplete``)
    and returns ``False``; the caller keeps ``backup``, which then holds the only
    copy of what could not be put back. Every publisher reports the same way.
    """
    failures = []
    for destination in reversed(published):
        try:
            destination.unlink()
        except OSError as exc:
            failures.append(f"new {destination.name} could not be removed ({exc.strerror})")
    for destination in reversed(moved):
        try:
            os.replace(backup / destination.name, destination)
        except OSError as exc:
            failures.append(
                f"previous {destination.name} could not be restored "
                f"({exc.strerror or exc})"
            )
    if failures:
        print(
            f"{label} publication rollback incomplete; previous artifacts are "
            f"kept in {backup}: " + "; ".join(failures),
            file=sys.stderr,
        )
        return False
    return True


def _prepare_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=_PRIVATE_DIR)
    os.chmod(path, _PRIVATE_DIR)


def write_private_file(
    path: Path, text: str, *, protected: list[Path] | tuple[Path, ...] = ()
) -> None:
    """Write one explicitly requested report file, readable by its owner only.

    Never over an input it was computed from, never through a symlink.
    """
    if path.is_symlink():
        raise ValueError(f"output destination is a symlink, refusing to replace it: {path}")
    if path.exists() and not path.is_file():
        raise ValueError(f"output destination is not a regular file: {path}")
    if any(same_file(path, source) for source in protected):
        raise ValueError(f"output destination aliases an input: {path}")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, _PRIVATE_FILE)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(path, _PRIVATE_FILE)  # an existing file keeps its old mode without this
