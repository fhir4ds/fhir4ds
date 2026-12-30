"""Element scope of a PIQI rubric finding, derived from the packaged view metadata.

A rubric finding names a data class and an entity, not a FHIR resource type
and element. Both are read here from what the authoring layer generated:
the data class from the packaged SAMs (every SAM's SQL body names the data
class and its ``relatedArtifact`` names the view), and the entity from the
view's columns (a column named ``<entity>`` or ``<entity>_*`` whose ``path``
is a plain element path). Nothing is hand-written (invariant INV-10 of the
workload plan).
"""

from __future__ import annotations

import base64
import functools
import json
import re
from pathlib import Path

from .registry import get_view

_RESOURCES = Path(__file__).parent / "resources"
_DATA_CLASS = re.compile(r"'([A-Za-z]+)' AS data_class")
_VIEW = re.compile(r"/ViewDefinition/([A-Za-z0-9_]+)")
#: the view the SAM reads its rows from (a SAM may also depend on a second view)
#: the first FROM of a SAM body: its own view, or the parenthesised UNION ALL
#: of a union class's views (one nesting level of parentheses)
_FIRST_FROM = re.compile(
    r"FROM\s+(\((?:[^()]|\([^()]*\))*\)|\"?view_[A-Za-z0-9_]+\"?)", re.IGNORECASE
)
_FROM_VIEW = re.compile(r"view_([A-Za-z0-9_]+)", re.IGNORECASE)
_SEGMENT = r"[A-Za-z][A-Za-z0-9]*"
_PLAIN_PATH = re.compile(rf"^{_SEGMENT}(\.{_SEGMENT})*$")
_FIRST = re.compile(r"\.(first|toString)\(\)")
#: ``x.ofType(Quantity)`` -> ``xQuantity``: the FHIR choice-element naming rule
_OF_TYPE = re.compile(rf"({_SEGMENT})\.ofType\(([A-Za-z]+)\)")

__all__ = ["data_class_views", "rubric_element_scope", "entity_path"]


@functools.lru_cache(maxsize=1)
def data_class_views() -> dict[str, tuple[str, ...]]:
    """data class -> the view(s) its packaged SAMs read rows from (the
    Medication class unions four views), read from the packaged SAMs."""
    mapping: dict[str, tuple[str, ...]] = {}
    candidates: dict[str, list[tuple[str, ...]]] = {}
    for path in sorted((_RESOURCES / "sams").glob("*.json")):
        library = json.loads(path.read_text(encoding="utf-8"))
        views = [
            match.group(1)
            for artifact in library.get("relatedArtifact", [])
            if (match := _VIEW.search(str(artifact.get("resource", ""))))
        ]
        classes: set[str] = set()
        from_views: list[str] = []
        for content in library.get("content", []):
            if content.get("contentType", "").startswith("application/sql"):
                sql = base64.b64decode(content["data"]).decode("utf-8")
                classes.update(_DATA_CLASS.findall(sql))
                target = _FIRST_FROM.search(sql)
                if target is not None:
                    from_views.extend(_FROM_VIEW.findall(target.group(1)))
        served = tuple(dict.fromkeys(from_views))
        if not served or len(classes) != 1:
            raise ValueError(
                f"packaged SAM {library.get('id')!r} reads {len(served)} view(s) and names "
                f"{len(classes)} data class(es); expected at least one view and exactly one class"
            )
        name = classes.pop()
        candidates.setdefault(name, []).append(served)
    unions = {name: tuple(dict.fromkeys(v for served in sets for v in served))
              for name, sets in candidates.items()}
    # a SAM may read a second class's view first (Condition joins Demographics);
    # a view that is another class's whole set belongs to that class only
    for name, views in unions.items():
        others = {other_views[0] for other, other_views in unions.items()
                  if other != name and len(other_views) == 1}
        mapping[name] = tuple(view for view in views if view not in others) or views
    for name, views in mapping.items():
        if not views:
            raise ValueError(f"data class {name!r} is served by no packaged view")
    return mapping
    return mapping


def entity_path(view_names: tuple[str, ...], entity: str) -> str | None:
    """The FHIR element path of a view column ``<entity>`` / ``<entity>_*``, or
    ``None`` when no such column has a plain path (a computed column). The
    views of one data class carry the same columns; the first that answers wins."""
    prefix = entity + "_"
    for view_name in view_names:
        for column in get_view(view_name)["select"][0]["column"]:
            name = column["name"]
            if name != entity and not name.startswith(prefix):
                continue
            candidate = _OF_TYPE.sub(
                lambda m: f"{m.group(1)}{m.group(2)}", _FIRST.sub("", column["path"])
            )
            if _PLAIN_PATH.match(candidate):
                return candidate
    return None


def rubric_element_scope(data_class: str, entity: str) -> tuple[tuple[str, ...], str | None]:
    """``(resource_types, element_path)`` of a rubric finding's element.

    ``resource_types`` is empty for a data class no packaged SAM serves (one
    type for most; four for Medication); the path is ``None`` for an entity no
    column of its views maps to a plain path.
    """
    view_names = data_class_views().get(data_class)
    if not view_names:
        return (), None
    resource_types = tuple(dict.fromkeys(get_view(name)["resource"] for name in view_names))
    return resource_types, entity_path(view_names, entity)
