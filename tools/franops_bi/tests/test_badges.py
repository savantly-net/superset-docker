"""Unit tests for S5.14: Superset's certification badge follows the tag. No Docker, no network.

The rig checks (rig/hq-access-check.sh) run `follow_tags` inside BI, through `roles.apply`.
"""

from __future__ import annotations

import json

import pytest

from franops_bi import badges, cli
from franops_bi.badges import CERTIFIED_BY, DETAILS, BadgeResult

BADGE = {"certified_by": CERTIFIED_BY, "details": DETAILS}


@pytest.mark.parametrize("extra", [None, "", "{}", {}, "not json"])
def test_a_dataset_with_no_extra_gets_the_badge(extra) -> None:
    out = badges.stamp("datasets", {"table_name": "t", "extra": extra})
    assert out["extra"] == {"certification": BADGE}


def test_a_dataset_keeps_its_other_extra_keys() -> None:
    doc = {"extra": json.dumps({"warning_markdown": "careful", "certification": {"certified_by": "Bob"}})}
    out = badges.stamp("datasets", doc)
    assert out["extra"] == {"warning_markdown": "careful", "certification": BADGE}
    assert doc["extra"].startswith("{")  # the input is not changed


@pytest.mark.parametrize("asset_type", ["charts", "dashboards"])
def test_a_chart_or_dashboard_gets_the_two_columns(asset_type) -> None:
    out = badges.stamp(asset_type, {"certified_by": None, "certification_details": None})
    assert (out["certified_by"], out["certification_details"]) == (CERTIFIED_BY, DETAILS)


def test_a_database_gets_no_badge() -> None:
    doc = {"database_name": "w", "extra": {"x": 1}}
    assert badges.stamp("databases", doc) == doc


def test_a_tagged_dataset_with_the_badge_needs_no_write() -> None:
    assert badges.dataset_extra(json.dumps({"certification": BADGE}), certified=True) is None


def test_a_tagged_dataset_with_another_badge_gets_ours() -> None:
    new = badges.dataset_extra(json.dumps({"certification": {"certified_by": "HQ"}, "a": 1}), True)
    assert json.loads(new) == {"certification": BADGE, "a": 1}


def test_an_untagged_dataset_loses_the_key_and_not_only_its_value() -> None:
    # Superset filters on extra ILIKE '%"certification":%', so `"certification": null` still counts.
    for current in ({"certification": BADGE, "a": 1}, {"certification": None, "a": 1}):
        new = badges.dataset_extra(json.dumps(current), certified=False)
        assert json.loads(new) == {"a": 1}
        assert '"certification":' not in new


@pytest.mark.parametrize("extra", [None, "", "{}", json.dumps({"a": 1})])
def test_an_untagged_dataset_with_no_badge_needs_no_write(extra) -> None:
    assert badges.dataset_extra(extra, certified=False) is None


@pytest.mark.parametrize(
    ("by", "details", "certified", "expected"),
    [
        (CERTIFIED_BY, DETAILS, True, None),
        (None, None, True, (CERTIFIED_BY, DETAILS)),
        ("HQ", "mine", True, (CERTIFIED_BY, DETAILS)),
        ("HQ", None, False, (None, None)),
        (None, "x", False, (None, None)),
        (None, None, False, None),
        ("", "", False, None),
    ],
)
def test_column_change(by, details, certified, expected) -> None:
    assert badges.column_change(by, details, certified) == expected


def test_the_result_lines_name_what_changed() -> None:
    result = BadgeResult(set={"charts": [3]}, cleared={"datasets": [4, 5]})
    assert result.lines() == ["badges: set on 1 charts; cleared on 2 datasets"]
    assert BadgeResult().lines() == ["badges: set on none; cleared on none"]


def test_deploy_prints_the_badges_of_the_roles_endpoint(capsys) -> None:
    class BI:
        def request(self, method, path, body=None, **kwargs):
            return 200, {"datasets": 1, "scorecardDatasets": 0, "uncertifiedEmbedded": [],
                         "serviceAccount": "unchanged", "roles": {},
                         "badges": {"set": {"charts": [9]}, "cleared": {}}}

    assert cli.apply_roles_remote(BI()) == 0
    assert "badges: set on 1 charts; cleared on none" in capsys.readouterr().out


def test_an_image_older_than_s5_14_fails_instead_of_reporting_no_badge(capsys) -> None:
    class Old:
        def request(self, method, path, body=None, **kwargs):
            return 200, {"datasets": 1, "scorecardDatasets": 0, "uncertifiedEmbedded": [],
                         "serviceAccount": "unchanged", "roles": {}}

    assert cli.apply_roles_remote(Old()) == 1
    assert "older than S5.14" in capsys.readouterr().err


def test_certify_calls_the_roles_endpoint_after_the_swap(monkeypatch, capsys) -> None:
    calls = []

    class Done:
        branch, path, swapped = "certify/chart-7", "bi/charts/x.yaml", True

    monkeypatch.setattr(cli, "connect", lambda args, command: object())
    monkeypatch.setattr(cli, "certify", lambda client, t, i, repo: Done())
    monkeypatch.setattr(cli, "apply_roles_remote", lambda client: calls.append("roles") or 0)
    assert cli.main(["certify", "chart", "7", "--repo", "/tmp/x", "--url", "http://bi"]) == 0
    assert calls == ["roles"]

    monkeypatch.setattr(cli, "apply_roles_remote", lambda client: 1)
    assert cli.main(["certify", "chart", "7", "--repo", "/tmp/x", "--url", "http://bi"]) == 1
    assert "badge is not set" in capsys.readouterr().err

    calls.clear()
    monkeypatch.setattr(cli, "apply_roles_remote", lambda client: calls.append("roles") or 0)
    assert cli.main(["certify", "chart", "7", "--repo", "/tmp/x", "--url", "http://bi",
                     "--no-apply-roles"]) == 0
    assert calls == []
