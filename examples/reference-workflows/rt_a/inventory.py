"""``datasets/inventory.json``: what is in THIS checkout, stated only as far as files verify it.

    python -m rt_a.inventory --repo-root <repo> --out datasets/inventory.json

Per dataset: name, version, upstream URL, licence and citation, whether it is committed, local,
a gitlink or absent here, and digests where files exist. A licence is stated only when a
LICENSE file is in the checkout; anything else is ``null`` with a note. An absent dataset is
"absent", never "empty", and carries no digests.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import digest
from .schema import validate_inventory

HERE = Path(__file__).resolve().parent
WORKFLOWS = HERE.parent
REPO = WORKFLOWS.parents[1]
NOT_VERIFIED = "not verified in this checkout"


def _tree_entry(path: str) -> tuple[str, str] | None:
    """``(mode, sha)`` of ``path`` in HEAD, or ``None`` when the tree does not track it.

    ``160000`` is a gitlink (its content arrives only with ``git submodule update --init``);
    ``040000`` is an ordinary committed directory. ``.gitmodules`` naming a path says
    nothing about the tree: at this HEAD ``tests/data/ecqm-content-qicore-2025`` is a
    plain tree although the file lists it.
    """
    proc = subprocess.run(["git", "ls-tree", "HEAD", path], cwd=REPO, capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    mode, kind, sha, _ = proc.stdout.split(maxsplit=3)
    return mode, sha


def _source_dataset(name: str, path: str, upstream: str, citation: str) -> dict[str, Any]:
    entry = _tree_entry(path)
    directory = REPO / path
    licence_file = directory / "LICENSE"
    if entry is not None and entry[0] == "040000":
        # Git already identifies the whole tree; hashing gigabytes here would only repeat it.
        # The CQL directory is hashed because it is what the measure stages read.
        tree = {"sha": entry[1], "files": sum(1 for f in directory.rglob("*") if f.is_file())}
        cql = digest.tree_digest(directory / "input" / "cql", suffix=".cql")
        licence = {"source": "LICENSE file in the committed tree", "sha256": digest.sha256_file(licence_file)} if licence_file.is_file() else None
        return {
            "name": name,
            "version": {"sha": entry[1]},
            "upstream_url": upstream,
            "licence": licence,
            "licence_reason": None if licence else "no LICENSE file in the committed tree",
            "citation": citation,
            "presence": "committed",
            "location": path,
            "digests": {"git_tree": entry[1], "input/cql": cql["sha256"]},
            "note": f"an ordinary committed tree of {tree['files']} files at HEAD (git tree sha; the {cql['files']} CQL files hashed); no submodule step needed",
        }
    populated = directory.is_dir() and any(directory.iterdir())
    if entry is not None and entry[0] == "160000":
        return {
            "name": name,
            "version": {"gitlink": entry[1]},
            "upstream_url": upstream,
            "licence": None,
            "licence_reason": "the content is not part of the checkout until git submodule update --init; no LICENSE file is verified here",
            "citation": citation,
            "presence": "gitlink",
            "location": path,
            "digests": None,
            "digests_reason": "content depends on submodule initialisation and is not stated",
            "note": f"pinned to {entry[1]}; EMPTY in a fresh checkout; tests that need it require git submodule update --init {path}",
        }
    return {
        "name": name,
        "version": None,
        "version_reason": "not tracked by this tree at HEAD",
        "upstream_url": upstream,
        "licence": None,
        "licence_reason": NOT_VERIFIED,
        "citation": citation,
        "presence": "absent" if not populated else "local",
        "location": None,
        "location_reason": f"no gitlink and no committed tree at {path}",
        "digests": None,
        "digests_reason": "absent datasets have no digests",
        "note": "absent, not empty",
    }


def _without_empty_reasons(dataset: dict[str, Any]) -> dict[str, Any]:
    """A reason key is present only when the value it explains is null."""
    return {k: v for k, v in dataset.items() if not (k.endswith("_reason") and v is None)}


def build_inventory() -> dict[str, Any]:
    fixture_root = WORKFLOWS / "fixtures"
    committed = {
        "synthea_v4_tutorial": (
            "v4.0.0, seed 20261222 (a 3-patient slice of the dev42 cohort)",
            "https://github.com/synthetichealth/synthea",
            "Synthea: synthetic patient data generator, MIT license (the generator's own licence; the generated data carries none). Not verified from a file here.",
        ),
        "desynpuf_inpatient_tutorial": (
            "DE1.0 (a 3-segment-row slice of Inpatient Claims sample 1)",
            "https://www.cms.gov/research-statistics-data-and-systems/cms-information-technology/acquisitions/limited-datasets",
            "CMS Limited Data Set files are public; the slice is a derived work. Licence text not verified from a file here.",
        ),
        "bcda_v3_tutorial": (
            "v3 (a 3-patient slice of the public BCDA static sample)",
            "https://bcda.cms.gov",
            "US government work, public domain by 17 U.S.C. 105; not verified from a file here.",
        ),
    }
    datasets: list[dict[str, Any]] = []
    for name, (version, upstream, citation) in committed.items():
        directory = fixture_root / name
        if directory.is_dir():
            datasets.append(
                {
                    "name": name,
                    "version": version,
                    "upstream_url": upstream,
                    "licence": None,
                    "licence_reason": NOT_VERIFIED,
                    "citation": citation,
                    "presence": "committed",
                    "location": directory.relative_to(REPO).as_posix(),
                    "digests": {"tree": digest.tree_digest(directory)["sha256"]},
                    "note": "committed synthetic or public sample slice; measured from the files in this checkout",
                }
            )
    datasets.append(
        {
            "name": "synthea_v4_dev42",
            "version": "v4.0.0, seed 20261222, 42 patients",
            "upstream_url": "https://github.com/synthetichealth/synthea/releases/download/v4.0.0/synthea-with-dependencies.jar",
            "licence": None,
            "licence_reason": NOT_VERIFIED,
            "citation": "Synthea (synthetichealth/synthea v4.0.0)",
            "presence": "local",
            "location": None,
            "location_reason": "volatile scratch outside every checkout (/tmp/opencode/amux-335); provenance only, not a tier",
            "digests": None,
            "digests_reason": "not in this checkout",
            "note": "recorded as generator provenance; regenerate a tier instead of reading it",
        }
    )
    for name, version, reason in (
        ("synthea_v4_smoke100", "v4.0.0, seed 20261222, 100 requested / 104 generated (tier: the first 100 by sorted id)", "generated 2026-12-23 into volatile scratch under the data root, not into this checkout; its digests are in examples/reference-workflows/datasets/manifest.json and its gold in expected/gold/smoke100.json"),
        ("synthea_v4_scale1000", "v4.0.0, seed 20261222, 1,000 requested / 1,155 generated (tier: the first 1,000 by sorted id)", "generated 2026-12-23 into volatile scratch under the data root, not into this checkout; its digests are in examples/reference-workflows/datasets/manifest.json"),
        ("MIMIC-IV-FHIR demo v2.1.0", "2.1.0", "absent from this worktree and /mnt/d/scaling-data is not reachable from it"),
    ):
        datasets.append(
            {
                "name": name,
                "version": version,
                "upstream_url": "https://github.com/synthetichealth/synthea" if name.startswith("synthea") else "https://physionet.org/content/mimic-iv-fhir-demo/2.1.0/",
                "licence": None,
                "licence_reason": NOT_VERIFIED,
                "citation": "Synthea (synthetichealth/synthea v4.0.0)" if name.startswith("synthea") else "MIMIC-IV-FHIR demo (PhysioNet); access requires the data use agreement",
                "presence": "absent",
                "location": None,
                "location_reason": reason,
                "digests": None,
                "digests_reason": "absent datasets have no digests",
                "note": "absent, not empty",
            }
        )
    datasets.append(
        _source_dataset(
            "ecqm-content-qicore-2025",
            "tests/data/ecqm-content-qicore-2025",
            "https://github.com/fhir4ds/ecqm-content-qicore-2025",
            "QI-Core 2025 eCQM content (measure CQL, libraries, value sets, test cases)",
        )
    )
    datasets.append(
        _source_dataset(
            "dqm-content-qicore-2026",
            "tests/data/dqm-content-qicore-2026",
            "https://github.com/cqframework/dqm-content-qicore-2026",
            "dqm-content-qicore-2026 (cqframework)",
        )
    )
    datasets.append(
        _source_dataset(
            "dqm-content-cms-2025",
            "tests/data/dqm-content-cms-2025",
            "https://github.com/fhir4ds/dqm-content-cms-2025",
            "CMS 2025 US Core measures (fhir4ds fixture fork)",
        )
    )
    return {
        "format_version": 1,
        "rule": "only what is verified from files in this checkout is stated as fact; absent is not empty; a null carries its reason",
        "datasets": sorted((_without_empty_reasons(d) for d in datasets), key=lambda d: d["name"]),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rt_a.inventory", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=WORKFLOWS / "datasets" / "inventory.json")
    args = parser.parse_args(argv)
    inventory = build_inventory()
    validate_inventory(inventory)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(inventory, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    print(f"datasets={len(inventory['datasets'])} -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
