"""Variants of the clean tier. Pure: bundles in, bundles out.

The defect vocabulary is declarative (``scenarios/defects.json``). Each defect names a
detection rule, a deterministic target (the k-th resource of a sorted, filtered list — no
RNG), a mutation and the expected impact on each measure. ``apply_defects`` returns the
corrupted bundles and a log of every change; ``apply_repairs`` undoes the log in reverse
order, so each repair is traceable to exactly one defect id.

What the repaired variant proves and what it does not: it proves that the variant
machinery is reversible and traceable. It does not prove that any tool detects or repairs
a defect — that is the other workstreams' job, scored against ``expected/gold``.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from .crosswalk import patient_id_of

# Mutations of existing resources. ``duplicate`` repeats the entry with the SAME id (a raw delivery
# collision); ``duplicate_distinct`` gives the copy its own id (a semantic duplicate); ``remove_each``
# removes several paths of one resource (PR136-R06).
RESOURCE_OPS = ("remove", "set", "swap", "duplicate", "duplicate_distinct", "remove_each")
# Mutations that do not select resources by a filtered list.
WHOLE_OPS = ("remove_type", "add")
OPS = RESOURCE_OPS + WHOLE_OPS


# --- JSON pointer (RFC 6901: ~0 for ~, ~1 for /) ---------------------------------------------


def pointer_get(document: dict[str, Any], pointer: str) -> Any:
    node: Any = document
    for token in pointer.split("/")[1:]:
        token = token.replace("~1", "/").replace("~0", "~")
        node = node[int(token)] if isinstance(node, list) else node[token]
    return node


def pointer_has(document: dict[str, Any], pointer: str) -> bool:
    try:
        pointer_get(document, pointer)
    except (KeyError, IndexError, ValueError, TypeError):
        return False
    return True


def _pointer_parent(document: dict[str, Any], pointer: str) -> tuple[Any, str]:
    tokens = [t.replace("~1", "/").replace("~0", "~") for t in pointer.split("/")[1:]]
    node: Any = document
    for token in tokens[:-1]:
        node = node[int(token)] if isinstance(node, list) else node[token]
    return node, tokens[-1]


def pointer_remove(document: dict[str, Any], pointer: str) -> Any:
    parent, token = _pointer_parent(document, pointer)
    if isinstance(parent, list):
        return parent.pop(int(token))
    return parent.pop(token)


def pointer_set(document: dict[str, Any], pointer: str, value: Any) -> None:
    parent, token = _pointer_parent(document, pointer)
    if isinstance(parent, list):
        parent[int(token)] = value
    else:
        parent[token] = value


# --- items ------------------------------------------------------------------------------------


def items_of(bundles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Flat view: one item per bundle entry, knowing its file."""
    return [
        {"file": bundle["file"], "entry": entry, "resource": entry["resource"]}
        for bundle in bundles
        for entry in bundle["bundle"].get("entry", [])
    ]


def bundle_index(bundles: list[dict[str, Any]], file: str) -> int:
    for index, bundle in enumerate(bundles):
        if bundle["file"] == file:
            return index
    raise KeyError(f"no bundle named {file!r}")


def bundle_file_of(items: list[dict[str, Any]], patient_id: str) -> str:
    files = sorted({item["file"] for item in items if item["resource"].get("resourceType") == "Patient" and item["resource"].get("id") == patient_id})
    if len(files) != 1:
        raise ValueError(f"patient {patient_id!r} is in {len(files)} bundle files; expected exactly one")
    return files[0]


def select_targets(bundles: list[dict[str, Any]], scope: list[str], target: dict[str, Any]) -> list[dict[str, Any]]:
    """The k-th resource of the sorted, filtered list the target names.

    Filter: ``resource_type`` (required), then resources that have / lack a JSON
    pointer, then the patient at ``patient_rank`` of the sorted scope. The list is
    sorted by resource id, so the same tier always yields the same resource.
    """
    kind = target["resource_type"]
    candidates = [item for item in items_of(bundles) if item["resource"].get("resourceType") == kind]
    if "has_path" in target:
        candidates = [item for item in candidates if pointer_has(item["resource"], target["has_path"])]
    if "lacks_path" in target:
        candidates = [item for item in candidates if not pointer_has(item["resource"], target["lacks_path"])]
    if "patient_rank" in target:
        patient = sorted(scope)[target["patient_rank"]]
        candidates = [item for item in candidates if patient_id_of(item["resource"]) == patient]
    candidates.sort(key=lambda item: str(item["resource"].get("id")))
    rank = target.get("rank", 0)
    if rank >= len(candidates):
        raise ValueError(f"target {target} matches {len(candidates)} resources; rank {rank} does not exist")
    return [candidates[rank]]


# --- apply ------------------------------------------------------------------------------------


def _mutate(resource: dict[str, Any], mutation: dict[str, Any]) -> None:
    op = mutation["op"]
    if op == "remove":
        pointer_remove(resource, mutation["path"])
    elif op == "remove_each":
        for path in mutation["paths"]:
            pointer_remove(resource, path)
    elif op == "set":
        pointer_set(resource, mutation["path"], mutation["value"])
    elif op == "swap":
        a, b = pointer_get(resource, mutation["a"]), pointer_get(resource, mutation["b"])
        pointer_set(resource, mutation["a"], b)
        pointer_set(resource, mutation["b"], a)
    else:
        raise ValueError(f"unknown mutation {op!r}")


def apply_defect(bundles: list[dict[str, Any]], scope: list[str], defect: dict[str, Any]) -> list[dict[str, Any]]:
    """Apply one defect in place; return its change records (see ``apply_defects``)."""
    mutation = defect["mutation"]
    op = mutation["op"]
    changes: list[dict[str, Any]] = []
    if op in RESOURCE_OPS:
        for item in select_targets(bundles, scope, defect["target"]):
            index = bundle_index(bundles, item["file"])
            entries = bundles[index]["bundle"]["entry"]
            position = next(i for i, entry in enumerate(entries) if entry is item["entry"])
            before = copy.deepcopy(entries[position])
            if op == "duplicate_distinct":
                clone = copy.deepcopy(entries[position])
                clone["resource"]["id"] = f"{clone['resource']['id']}{mutation['id_suffix']}"
                clone["fullUrl"] = f"urn:uuid:{clone['resource']['id']}"
                entries.insert(position + 1, clone)
                changes.append({"file": item["file"], "index": position + 1, "before": None, "after": copy.deepcopy(entries[position + 1])})
            elif op == "duplicate":
                entries.insert(position + 1, copy.deepcopy(entries[position]))
                changes.append({"file": item["file"], "index": position + 1, "before": None, "after": copy.deepcopy(entries[position + 1])})
            else:
                _mutate(entries[position]["resource"], mutation)
                changes.append({"file": item["file"], "index": position, "before": before, "after": copy.deepcopy(entries[position])})
    elif op == "remove_type":
        kind = defect["target"]["resource_type"]
        for bundle in bundles:
            entries = bundle["bundle"].get("entry", [])
            for position in range(len(entries) - 1, -1, -1):
                if entries[position]["resource"].get("resourceType") == kind:
                    changes.append({"file": bundle["file"], "index": position, "before": copy.deepcopy(entries[position]), "after": None})
                    entries.pop(position)
    elif op == "add":
        patient = sorted(scope)[defect["target"]["patient_rank"]]
        file = bundle_file_of(items_of(bundles), patient)
        resource = json.loads(json.dumps(mutation["resource"]).replace("{patient_id}", patient))
        entries = bundles[bundle_index(bundles, file)]["bundle"]["entry"]
        entry = copy.deepcopy(entries[0])
        entry["fullUrl"] = f"urn:uuid:{resource['id']}"
        entry["resource"] = resource
        entries.append(entry)
        changes.append({"file": file, "index": len(entries) - 1, "before": None, "after": copy.deepcopy(entry)})
    else:
        raise ValueError(f"unknown mutation {op!r}")
    if not changes:
        raise ValueError(f"defect {defect['id']!r} changed nothing")
    return changes


def apply_defects(bundles: list[dict[str, Any]], scope: list[str], defects: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """A corrupted deep copy of ``bundles`` and the log of every change, per defect."""
    corrupted = copy.deepcopy(bundles)
    log: list[dict[str, Any]] = []
    for defect in defects:
        changes = apply_defect(corrupted, scope, defect)
        log.append(
            {
                "defect_id": defect["id"],
                "rule": defect["rule"],
                "op": defect["mutation"]["op"],
                "target": defect["target"],
                "resource_ids": sorted({str(c["after" if c["after"] else "before"]["resource"]["id"]) for c in changes}),
                "changes": changes,
            }
        )
    return corrupted, log


def apply_repairs(corrupted: list[dict[str, Any]], log: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Undo every logged change, last defect first; return the repaired deep copy."""
    repaired = copy.deepcopy(corrupted)
    for record in reversed(log):
        for change in reversed(record["changes"]):
            entries = repaired[bundle_index(repaired, change["file"])]["bundle"]["entry"]
            position = change["index"]
            if change["before"] is None:  # an insertion: remove what was added
                if entries[position] != change["after"]:
                    raise ValueError(f"repair of {record['defect_id']!r}: the resource it would remove has changed")
                entries.pop(position)
            elif change["after"] is None:  # a removal: put the original back
                entries.insert(position, copy.deepcopy(change["before"]))
            else:  # a modification
                if entries[position] != change["after"]:
                    raise ValueError(f"repair of {record['defect_id']!r}: the resource it would restore has changed")
                entries[position] = copy.deepcopy(change["before"])
    return repaired


def repair_operations(log: list[dict[str, Any]]) -> list[dict[str, str]]:
    """One line per defect: the repair is the inverse of its mutation."""
    inverses = {"remove": "restore removed element", "remove_each": "restore each removed element", "set": "restore recorded original", "swap": "swap back", "duplicate": "remove the added copy", "duplicate_distinct": "remove the added copy", "remove_type": "restore the removed resources", "add": "remove the added resource"}
    return [{"defect_id": r["defect_id"], "mutation": r["op"], "repair": inverses[r["op"]], "changes": str(len(r["changes"]))} for r in log]


def load_defects(path: Path) -> list[dict[str, Any]]:
    data = json.loads(Path(path).read_text())
    ids = [d["id"] for d in data["defects"]]
    if len(set(ids)) != len(ids):
        raise ValueError("defect ids repeat")
    for defect in data["defects"]:
        if defect["mutation"]["op"] not in OPS:
            raise ValueError(f"defect {defect['id']!r}: unknown mutation {defect['mutation']['op']!r}")
    return data["defects"]
