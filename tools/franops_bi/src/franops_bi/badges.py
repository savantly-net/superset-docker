"""Superset's certification badge follows the tag `certified` (S5.14).

FranOps certifies an asset with the tag `certified` (S5.5, S7.3, S7.5). Superset has its own
certification: the fields `certified_by` and `certification_details`. Its MCP filter
`list_datasets(certified=true)` and `list_charts(certified=true)` read those fields, not the tag.
This module makes the fields agree with the tag, in two places:

- `stamp()` writes the badge into the YAML of each asset that a deploy imports, and that
  `certify` writes into `bi/`. The import then sets the badge, and a second deploy finds nothing
  to change (S5.5 AC2): the dataset import replaces `extra` with the YAML's `extra` each time.
- `follow_tags()` runs in process, inside `roles.apply` (after each deploy and each certify, and in
  the init task). It sets the badge on each asset with the tag, and clears it on each asset
  without the tag. A run that finds nothing to change writes nothing.

Charts and dashboards hold the two fields as columns. A dataset holds them in its `extra` JSON as
`{"certification": {"certified_by", "details"}}`.
⚠️ Superset's dataset filter is `extra ILIKE '%"certification":%'`, so a cleared dataset must lose
the key. A key with the value `null` still counts as certified.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Iterable

CERTIFIED_BY = "FranOps"
DETAILS = "Tagged certified: a certified asset of the brand repository (bi/)."

# The asset types of a bi/ folder that carry a badge. A database has none.
BADGE_TYPES = ("datasets", "charts", "dashboards")


def extra_dict(extra: Any) -> dict[str, Any]:
    """The `extra` of a dataset as a dict: the YAML holds a dict, a JSON string, or null."""
    if isinstance(extra, dict):
        return dict(extra)
    if isinstance(extra, str) and extra.strip():
        try:
            value = json.loads(extra)
        except ValueError:
            return {}
        return dict(value) if isinstance(value, dict) else {}
    return {}


def badge() -> dict[str, str]:
    return {"certified_by": CERTIFIED_BY, "details": DETAILS}


def stamp(asset_type: str, doc: dict[str, Any]) -> dict[str, Any]:
    """A copy of the YAML `doc` with the badge. Other types come back unchanged."""
    out = dict(doc)
    if asset_type == "datasets":
        extra = extra_dict(out.get("extra"))
        extra["certification"] = badge()
        out["extra"] = extra
    elif asset_type in ("charts", "dashboards"):
        out["certified_by"] = CERTIFIED_BY
        out["certification_details"] = DETAILS
    return out


def dataset_extra(extra: str | None, certified: bool) -> str | None:
    """The new `extra` text of a dataset, or None when it holds the right badge already."""
    current = extra_dict(extra)
    if certified:
        if current.get("certification") == badge():
            return None
        current["certification"] = badge()
    else:
        if "certification" not in current:
            return None
        del current["certification"]
    return json.dumps(current)


def column_change(certified_by: str | None, details: str | None, certified: bool) -> tuple[str | None, str | None] | None:
    """The new (certified_by, certification_details) of a chart or dashboard, or None when the
    columns hold the right values already."""
    wanted = (CERTIFIED_BY, DETAILS) if certified else (None, None)
    current = (certified_by or None, details or None)
    return None if current == wanted else wanted


@dataclass
class BadgeResult:
    # asset type -> the ids that got the badge, and the ids that lost it
    set: dict[str, list[int]] = field(default_factory=dict)
    cleared: dict[str, list[int]] = field(default_factory=dict)

    def as_dict(self) -> dict[str, dict[str, list[int]]]:
        return {"set": self.set, "cleared": self.cleared}

    def lines(self) -> list[str]:
        def fmt(part: dict[str, list[int]]) -> str:
            return ", ".join(f"{len(ids)} {t}" for t, ids in part.items() if ids) or "none"

        return [f"badges: set on {fmt(self.set)}; cleared on {fmt(self.cleared)}"]


def follow_tags(session: Any, tagged: dict[str, Iterable[int]]) -> BadgeResult:
    """Set the badge on each tagged asset and clear it on each other one. Needs an app context.

    `tagged` maps "datasets", "charts" and "dashboards" to the ids with the tag `certified`. The
    caller commits. Only a row whose badge is wrong is written, so a second run writes nothing.
    """
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice

    result = BadgeResult()
    wanted = {t: set(int(i) for i in ids) for t, ids in tagged.items()}

    for row in session.query(SqlaTable).all():
        new = dataset_extra(row.extra, row.id in wanted.get("datasets", set()))
        if new is not None:
            row.extra = new
            part = result.set if row.id in wanted.get("datasets", set()) else result.cleared
            part.setdefault("datasets", []).append(row.id)

    for asset_type, model in (("charts", Slice), ("dashboards", Dashboard)):
        ids = wanted.get(asset_type, set())
        for row in session.query(model).all():
            change = column_change(row.certified_by, row.certification_details, row.id in ids)
            if change is not None:
                row.certified_by, row.certification_details = change
                part = result.set if row.id in ids else result.cleared
                part.setdefault(asset_type, []).append(row.id)
    return result
