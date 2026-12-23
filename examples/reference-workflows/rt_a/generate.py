"""Maintainer only: the pinned Synthea generator call. NOT collected by pytest.

    python -m rt_a.generate --jar synthea-with-dependencies.jar --patients 100 --out <data-root>/smoke100/source

Generation needs Java and a 200 MB download, so no test runs it. The jar is refused unless its
sha256 is the pinned one, and the command line is the pinned one plus the population size, so
a tier can be regenerated only from the same generator. Not a clock-pinned reproduction:
``reference_time`` records that the dev42 cohort was generated without ``-r``/``-e``.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import subprocess
import sys
from pathlib import Path

JAR_SHA256 = "ed43c20ad40ba5c3bc724503a5af032715fe3c491620b766148e7c2361e6ecc1"
JAR_URL = "https://github.com/synthetichealth/synthea/releases/download/v4.0.0/synthea-with-dependencies.jar"
SEED = "20261222"
FLAGS = (
    "--exporter.csv.export=true",
    "--exporter.fhir.export=true",
    "--exporter.fhir.bundlebundled=false",
    "--exporter.years_of_history=3",
)
# Synthea v4.0.0 accepts -r YYYYMMDD (reference date) and -e YYYYMMDD (end date): verified
# with `--help` on the pinned jar. The dev42 cohort did NOT pass them (its run metadata
# records referenceTime = endTime = the run date), so passing them here would produce a
# different cohort. Left unset until the owner decides; see evidence/engineer_notes.md.
CLOCK_ARGS: tuple[str, ...] = ()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def command(jar: Path, patients: int) -> list[str]:
    return ["java", "-jar", str(jar), "-p", str(patients), "-s", SEED, *CLOCK_ARGS, *FLAGS]


def generate(jar: Path, patients: int, out: Path) -> dict[str, object]:
    """Run the pinned generator for ``patients``; refuse any other jar."""
    actual = sha256_file(jar)
    if actual != JAR_SHA256:
        raise SystemExit(f"refusing {jar}: sha256 {actual} is not the pinned generator {JAR_SHA256}")
    if patients < 1:
        raise SystemExit("--patients must be positive")
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise SystemExit(f"{out} is not empty; generate into an empty directory")
    started = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    java = subprocess.run(["java", "-version"], capture_output=True, text=True, check=False)
    argv = command(jar, patients)
    proc = subprocess.run(argv, cwd=out, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise SystemExit(f"generator exited {proc.returncode}: {proc.stderr[-2000:]}")
    return {
        "generator": {"tool": "synthea", "version": "4.0.0", "artifact_url": JAR_URL, "artifact_sha256": actual, "seed": SEED, "flags": list(FLAGS), "clock_args": list(CLOCK_ARGS)},
        "patients_requested": patients,
        "command": argv,
        "java_version": java.stderr.strip().splitlines()[0] if java.stderr.strip() else None,
        "started_utc": started,
        "exit_code": proc.returncode,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rt_a.generate", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--jar", type=Path, required=True)
    parser.add_argument("--patients", type=int, required=True)
    parser.add_argument("--out", type=Path, required=True, help="empty directory for the generator's output/")
    args = parser.parse_args(argv)
    record = generate(args.jar, args.patients, args.out)
    (args.out / "generation.json").write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
    print(json.dumps(record["generator"], sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
