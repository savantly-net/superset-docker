"""The BI roles and the service account (S5.9; design/bi-image.md, Data Model).

`apply()` sets the roles `HQ`, `Embed` and `GuestIssuer` to exactly the permissions of the role
table, and gives the service account the role `GuestIssuer` and nothing else. A second run
changes nothing. It runs in process, inside the BI image, in two places:

- `franops-bi roles apply`, which `/app/franops-init.sh` runs after `superset init`, in the
  same one-off task as the migrations;
- `POST /api/v1/franops/roles/apply/` (config/franops_api.py), which `franops-bi deploy` calls
  after each import, so that a newly certified dataset gets its grants at once.

The same commit makes Superset's certification badge follow the tag `certified` on each dataset,
chart and dashboard (S5.14, `badges.follow_tags`); `franops-bi certify` calls the endpoint too.

The dataset grants are `datasource_access`. `HQ` gets each dataset tagged `certified`. `Embed` and
`GuestIssuer` get the scorecard datasets only (item 69): each certified dataset of a chart on a
dashboard with an embedded config. BI has no scorecard mark, and an embedded dashboard is the one a
guest token can open. A dataset of an embedded dashboard that is not certified gets no grant, and
the result names it. An Admin who turns on embedding for a dashboard runs `franops-bi deploy` (or
the init task) after it; until then a guest token for that dashboard is refused.

This module imports Superset inside the functions only, so the CLI loads without Superset.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Iterable

from .badges import BadgeResult

CERTIFIED = "certified"

# The fixed grants of each role key, as (permission, view menu). The dataset grants come on top.
BASE_GRANTS: dict[str, tuple[tuple[str, str], ...]] = {
    "HQ": (
        # rc3-8: the dataset tools need can_read on Dataset, or Superset hides them, and HQ cannot
        # find a dataset to chart (S7.6). The list holds the datasets of HQ's datasource_access
        # only: the certified ones. HQ gets no can_write on Dataset, and the image disables
        # create_dataset and create_virtual_dataset (D-8). Superset's MCP also gates dataset
        # metadata on one of can_get_drill_info, can_get_or_create_dataset or can_write on Dataset
        # (mcp_service/privacy.py); can_get_drill_info is the one that reads only.
        ("can_read", "Dataset"),
        ("can_get_drill_info", "Dataset"),
        ("can_read", "Chart"),
        ("can_write", "Chart"),
        ("can_read", "Dashboard"),
        ("can_write", "Dashboard"),
        ("can_read", "Tag"),
        ("can_list", "Tags"),
    ),
    # Chart data is 403 without can_read on Chart (T-4). The embedded app first reads
    # GET /api/v1/me/roles/ (can_read on CurrentUserRestApi) and stops with "Embedded authentication failed"
    # on a 403 (AWS sandbox, 2026-11-28).
    "Embed": (("can_read", "Dashboard"), ("can_read", "Chart"), ("can_read", "CurrentUserRestApi")),
    "GuestIssuer": (("can_grant_guest_token", "SecurityRestApi"),),
}

# The role keys that get the scorecard datasets. HQ gets each certified dataset.
SCORECARD_KEYS = frozenset({"Embed", "GuestIssuer"})

# A role of this module never holds one of these (design/bi-image.md: HQ gets no SQL Lab and no
# database, schema, or all-datasource access). apply() fails before it commits such a role.
FORBIDDEN = frozenset(
    {"database_access", "schema_access", "all_datasource_access", "all_database_access",
     "all_query_access", "can_sqllab", "can_execute_sql_query"}
)


class RolesError(RuntimeError):
    """The roles cannot be applied. Nothing was committed."""


@dataclass
class RoleChange:
    name: str
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.added or self.removed)


@dataclass
class Result:
    roles: list[RoleChange]
    service_account: str  # "created", "updated", "unchanged", or "skipped: <reason>"
    datasets: int
    scorecard: int = 0
    uncertified: list[str] = field(default_factory=list)  # embedded datasets with no grant
    badges: BadgeResult = field(default_factory=BadgeResult)  # S5.14

    @property
    def changed(self) -> bool:
        return (any(r.changed for r in self.roles) or self.service_account in ("created", "updated")
                or any(self.badges.set.values()) or any(self.badges.cleared.values()))

    def as_dict(self) -> dict:
        return {
            "datasets": self.datasets,
            "scorecardDatasets": self.scorecard,
            "uncertifiedEmbedded": self.uncertified,
            "serviceAccount": self.service_account,
            "roles": {r.name: {"added": r.added, "removed": r.removed} for r in self.roles},
            "badges": self.badges.as_dict(),
            "changed": self.changed,
        }

    def lines(self) -> list[str]:
        out = [f"roles: {self.datasets} certified datasets, {self.scorecard} on embedded dashboards"]
        if self.uncertified:
            out.append(f"roles: not certified, no grant for Embed or GuestIssuer: {', '.join(self.uncertified)}")
        for r in self.roles:
            if r.changed:
                out.append(f"role {r.name}: +{len(r.added)} -{len(r.removed)}")
            else:
                out.append(f"role {r.name}: unchanged")
        out.append(f"service account: {self.service_account}")
        out += self.badges.lines()
        return out


def role_names(config: dict) -> dict[str, str]:
    """The Superset role name of each role key, from the image configuration."""
    return {
        "HQ": (config.get("FRANOPS_BI_ROLES") or {}).get("HQ", "HQ"),
        "Embed": config.get("GUEST_ROLE_NAME") or "Embed",
        "GuestIssuer": config.get("GUEST_ISSUER_ROLE") or "GuestIssuer",
    }


def desired(certified_perms: Iterable[str], scorecard_perms: Iterable[str]) -> dict[str, set[tuple[str, str]]]:
    """The exact permission set of each role key.

    `certified_perms` are the perm strings of the certified datasets (HQ). `scorecard_perms` are
    those of the scorecard datasets (Embed, GuestIssuer); each must also be certified.
    """
    certified = set(certified_perms)
    scorecard = set(scorecard_perms)
    if not scorecard <= certified:
        raise RolesError(f"a scorecard dataset is not certified: {sorted(scorecard - certified)}")
    out = {}
    for key, grants in BASE_GRANTS.items():
        perms = scorecard if key in SCORECARD_KEYS else certified
        out[key] = set(grants) | {("datasource_access", perm) for perm in perms}
    return out


def split_embedded(certified_ids: Iterable[int], embedded_ids: Iterable[int]) -> tuple[set[int], set[int]]:
    """The dataset ids of the embedded dashboards, split into (certified, not certified)."""
    certified, embedded = set(certified_ids), set(embedded_ids)
    return embedded & certified, embedded - certified


def diff(name: str, current: set[tuple[str, str]], wanted: set[tuple[str, str]]) -> RoleChange:
    def fmt(items: set[tuple[str, str]]) -> list[str]:
        return sorted(f"{p} on {v}" for p, v in items)

    return RoleChange(name, added=fmt(wanted - current), removed=fmt(current - wanted))


def apply(service_password: str | None = None) -> Result:
    """Set the roles and the service account. Needs an app context. Commits once, at the end.

    `service_password` sets the password of the service account. With no password, an existing
    account keeps its password, and a missing account is not created (the result says so).
    """
    from flask import current_app
    from superset import db, security_manager as sm
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.embedded_dashboard import EmbeddedDashboard
    from superset.tags.models import ObjectType, Tag, TaggedObject

    config = current_app.config
    names = role_names(config)
    try:
        def certified_ids(object_type) -> list[int]:
            return [
                row.object_id
                for row in db.session.query(TaggedObject)
                .join(Tag, Tag.id == TaggedObject.tag_id)
                .filter(Tag.name == CERTIFIED, TaggedObject.object_type == object_type)
                .all()
            ]

        ids = certified_ids(ObjectType.dataset)
        datasets = db.session.query(SqlaTable).filter(SqlaTable.id.in_(ids)).all() if ids else []
        embedded_ids = {
            slc.datasource_id
            for emb in db.session.query(EmbeddedDashboard).all()
            if emb.dashboard is not None
            for slc in emb.dashboard.slices
            if slc.datasource_type == "table" and slc.datasource_id is not None
        }
        scorecard_ids, uncertified_ids = split_embedded((ds.id for ds in datasets), embedded_ids)
        uncertified = []
        if uncertified_ids:
            rows = db.session.query(SqlaTable).filter(SqlaTable.id.in_(uncertified_ids)).all()
            uncertified = sorted(f"{ds.table_name} (id {ds.id})" for ds in rows)
        wanted = desired((ds.get_perm() for ds in datasets),
                         (ds.get_perm() for ds in datasets if ds.id in scorecard_ids))

        def pv(perm: str, view: str):
            if perm == "datasource_access":
                found = sm.add_permission_view_menu(perm, view)
            else:
                found = sm.find_permission_view_menu(perm, view)
            if found is None:
                raise RolesError(f"the permission {perm} on {view} does not exist (run superset init)")
            return found

        changes = []
        roles = {}
        for key, grants in wanted.items():
            bad = sorted(p for p, _ in grants if p in FORBIDDEN)
            if bad:
                raise RolesError(f"role {names[key]} would get {bad}")
            role = sm.find_role(names[key]) or sm.add_role(names[key])
            current = {(p.permission.name, p.view_menu.name) for p in role.permissions}
            changes.append(diff(names[key], current, grants))
            role.permissions = [pv(p, v) for p, v in sorted(grants)]
            roles[key] = role

        issuer = roles["GuestIssuer"]
        username = config.get("BI_SERVICE_USERNAME") or "franops_guest_issuer"
        user = sm.find_user(username=username)
        if user is None:
            if not service_password:
                account = "skipped: no BI_SERVICE_PASSWORD, and the account does not exist"
            else:
                created = sm.add_user(username, "franops", "guest issuer",
                                      f"{username}@franops.invalid", [issuer],
                                      password=service_password)
                if not created:
                    raise RolesError(f"the service account {username} was not created")
                account = "created"
        else:
            account = "unchanged"
            if [r.name for r in user.roles] != [issuer.name]:
                user.roles = [issuer]
                account = "updated"
            if service_password:
                from werkzeug.security import check_password_hash, generate_password_hash

                if not user.password or not check_password_hash(user.password, service_password):
                    user.password = generate_password_hash(
                        service_password,
                        method=config.get("FAB_PASSWORD_HASH_METHOD", "scrypt"),
                        salt_length=config.get("FAB_PASSWORD_HASH_SALT_LENGTH", 16),
                    )
                    account = "updated"
        # S5.14: Superset's certification badge follows the tag, in the same commit.
        from .badges import follow_tags

        badge_result = follow_tags(db.session, {
            "datasets": ids,
            "charts": certified_ids(ObjectType.chart),
            "dashboards": certified_ids(ObjectType.dashboard),
        })
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return Result(roles=changes, service_account=account, datasets=len(datasets),
                  scorecard=len(scorecard_ids), uncertified=uncertified, badges=badge_result)


def service_password_from_env(env_name: str = "BI_SERVICE_PASSWORD") -> str | None:
    value = os.environ.get(env_name, "")
    return value or None
