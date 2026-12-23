"""Shared helpers of the RT-D reference workflow: real exit codes, files, digests.

Every product command runs as ``<sys.executable> -m fhir4ds...`` in a
subprocess, so its exit code is the one the process returned. ``fhir4ds.cli``
has no console script in a source checkout and ``fhir4ds.cli.main.main``
returns its code instead of exiting, so nothing here calls into the package.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path


class StageProblem(Exception):
    """A stage found something it must not pass over."""


def run_command(args: list[str], *, cwd: Path | None = None, env: dict | None = None) -> subprocess.CompletedProcess:
    """Run a command; return the completed process (its exit code is real)."""
    full_env = {**os.environ, "TZ": "UTC", **(env or {})}
    return subprocess.run(args, cwd=cwd, env=full_env, capture_output=True, text=True, check=False)


def module_command(module: str, *args: str) -> list[str]:
    """``python -m <module> ...`` with the interpreter running this harness."""
    return [sys.executable, "-m", module, *args]


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def sha256_of(digests) -> str:
    """One digest over an iterable of hex digests (order is the caller's)."""
    return hashlib.sha256("".join(digests).encode("ascii")).hexdigest()


def parse_bool(text: str) -> bool:
    """The spelling the conformance CSV uses for a population flag."""
    if text == "True":
        return True
    if text == "False":
        return False
    raise StageProblem(f"not a population flag: {text!r}")


def timed(label: str, log: dict, function, *args, **kwargs):
    """Call ``function`` and record its wall seconds under ``label``."""
    start = time.perf_counter()
    try:
        return function(*args, **kwargs)
    finally:
        log[label] = round(time.perf_counter() - start, 3)
