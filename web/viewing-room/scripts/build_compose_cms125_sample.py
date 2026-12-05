#!/usr/bin/env python3
"""Regenerate ``public/samples/compose-cms125/resources.ndjson``.

The SQLQuery composition sample runs on the SAME cohort as the CQL Cleanroom's
CMS125 example, so a talk can carry one set of patients from CQL into
ViewDefinitions and SQL. Source: the MADiE-layout workspace zip shipped with
the Cleanroom (``web/cql-cleanroom/public/examples/cms125-workspace.zip``).

Each ``tests/<patientId>/`` folder repeats that patient's resources, so rows
are deduplicated on ``(resourceType, id)``. The authored ``MeasureReport``
files are the measure's EXPECTED outputs, not inputs, and are left out.

Usage (from ``web/viewing-room``)::

    python3 scripts/build_compose_cms125_sample.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[2] / "cql-cleanroom" / "public" / "examples" / "cms125-workspace.zip"
TARGET = Path(__file__).resolve().parents[1] / "public" / "samples" / "compose-cms125" / "resources.ndjson"


def main() -> int:
    import zipfile

    if not SOURCE.exists():
        print(f"source workspace not found: {SOURCE}", file=sys.stderr)
        return 1
    resources: dict[tuple[str, str], dict] = {}
    with zipfile.ZipFile(SOURCE) as archive:
        for name in sorted(archive.namelist()):
            if not (name.startswith("tests/") and name.endswith(".json")):
                continue
            resource = json.loads(archive.read(name))
            # One file per resource in tests/; bundles and expected reports are not inputs.
            if resource.get("resourceType") in (None, "Bundle", "MeasureReport"):
                continue
            resources[(resource["resourceType"], resource["id"])] = resource
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    with TARGET.open("w", encoding="utf-8") as out:
        for resource in resources.values():
            out.write(json.dumps(resource, ensure_ascii=False, separators=(",", ":")) + "\n")
    counts: dict[str, int] = {}
    for (resource_type, _), _ in resources.items():
        counts[resource_type] = counts.get(resource_type, 0) + 1
    print(f"wrote {len(resources)} resources to {TARGET}")
    print(", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
