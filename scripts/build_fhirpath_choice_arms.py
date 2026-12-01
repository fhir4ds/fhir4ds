#!/usr/bin/env python3
"""Generate the native FHIRPath choice-arm table (FHIR4-120).

`evaluator.cpp` must resolve a base element name (`value`) to the JSON key the
data actually carries (`valueQuantity`) ONLY when the model declares that arm
for that base. The JSON alone cannot answer that: `birthDate` is an ordinary
element, not the arm `Date` of a choice element `birth`, and `referenceRange`
is an ordinary BackboneElement, not the arm `Range` of `reference`.

The authority is `fhir4ds/fhirpath/models/r4/choiceTypePaths.json` (the same
data the Python engine's model uses). This script renders it as one compact
`base:Arm,Arm;...` blob embedded in `extensions/fhirpath/src/fhirpath/
evaluator.cpp` between the BEGIN/END markers, so the native table can never
drift from the model by hand.

    python3 scripts/build_fhirpath_choice_arms.py           # rewrite the blob
    python3 scripts/build_fhirpath_choice_arms.py --check    # fail on drift
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parent.parent
MODEL = REPO / "fhir4ds/fhirpath/models/r4/choiceTypePaths.json"
SOURCE = REPO / "extensions/fhirpath/src/fhirpath/evaluator.cpp"
BEGIN = "// BEGIN GENERATED FHIR4-120 CHOICE ARMS"
END = "// END GENERATED FHIR4-120 CHOICE ARMS"


def build_blob() -> str:
    """`base:Arm,Arm;base:Arm` from the model's declared choice arms.

    The model keys choice elements by full path (`Observation.value`), so the
    arms of a base name are the union across every element of that name — the
    native evaluator navigates backbone elements without a path, so a
    name-level answer is the exact one available to it.
    """
    paths = json.loads(MODEL.read_text())
    bases: dict[str, set[str]] = {}
    for path, arms in paths.items():
        bases.setdefault(path.rsplit(".", 1)[-1], set()).update(arms)
    if not bases:
        raise SystemExit(f"no choice arms in {MODEL}")
    return ";".join(f"{base}:{','.join(sorted(arms))}" for base, arms in sorted(bases.items()))


def render(blob: str, indent: str = "\t") -> str:
    return f'{BEGIN}\n{indent}"{blob}";\n{END}'


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true", help="verify, do not write")
    args = ap.parse_args(argv)

    blob = build_blob()
    text = SOURCE.read_text()
    start = text.find(BEGIN)
    stop = text.find(END)
    if start < 0 or stop < 0 or stop < start:
        raise SystemExit(f"markers not found in {SOURCE}")
    expected = render(blob)
    actual = text[start : stop + len(END)]
    if actual == expected:
        print(f"choice-arm table up to date ({len(blob)} bytes, {blob.count(';') + 1} bases)")
        return 0
    if args.check:
        print("choice-arm table is STALE; run scripts/build_fhirpath_choice_arms.py", file=sys.stderr)
        return 1
    SOURCE.write_text(text[:start] + expected + text[stop + len(END) :])
    print(f"wrote {len(blob)} bytes, {blob.count(';') + 1} bases into {SOURCE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
