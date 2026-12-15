"""Tests for `machina org usage` — token-consumption rollup from the usage ledger.

Token usage is read from the permanent `organization_ledger` via core-api (the same
source the Studio usage view uses): the headline + by-day come from the paginated
`{scope}/{id}/usage` endpoint (server computes `totals` + `chart_data` over the full
window), and the by-project / by-agent breakdown is best-effort from the unpaginated
`{scope}/{id}/usage/export`. These tests mock MachinaClient.post for those endpoints
(no network) and pin the aggregation, the JSON contract, and graceful degradation.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import httpx
from typer.testing import CliRunner

from machina_cli.main import app

runner = CliRunner()

# Paginated /usage response: server-computed totals + per-bucket chart_data.
_USAGE = {
    "data": {
        "totals": {"input": 7200, "output": 240, "duration": 12.0},
        "chart_data": [
            {
                "timestamp": "2026-06-29T22:00:00",
                "input_tokens": 3000,
                "output_tokens": 150,
                "count": 2,
            },
            {
                "timestamp": "2026-06-28T09:00:00",
                "input_tokens": 4200,
                "output_tokens": 90,
                "count": 3,
            },
        ],
    },
    "pagination": {"total_documents": 5},
}
_TOTAL = 7440  # 7200 + 240

# Org export rows use keys input/output/pid.
_EXPORT_ORG = {
    "data": {
        "documents": [
            {
                "date": "2026-06-29 23:00:00",
                "input": 1000,
                "output": 100,
                "name": "support-assistant",
                "pid": "p1",
            },
            {
                "date": "2026-06-29 22:00:00",
                "input": 2000,
                "output": 50,
                "name": "support-assistant",
                "pid": "p1",
            },
            {
                "date": "2026-06-28 10:00:00",
                "input": 3000,
                "output": 60,
                "name": "support-assistant",
                "pid": "p1",
            },
            {
                "date": "2026-06-28 09:00:00",
                "input": 500,
                "output": 20,
                "name": "content-enrich",
                "pid": "p1",
            },
            {
                "date": "2026-06-28 08:00:00",
                "input": 700,
                "output": 10,
                "name": "content-enrich",
                "pid": "p1",
            },
        ]
    }
}

# Project export rows use DIFFERENT keys: input_tokens/output_tokens/project_id.
_EXPORT_PROJECT = {
    "data": {
        "documents": [
            {
                "date": "2026-06-29 23:00:00",
                "input_tokens": 1000,
                "output_tokens": 100,
                "name": "support-assistant",
                "project_id": "p1",
            },
            {
                "date": "2026-06-28 09:00:00",
                "input_tokens": 500,
                "output_tokens": 20,
                "name": "content-enrich",
                "project_id": "p1",
            },
        ]
    }
}


def _client(usage=_USAGE, export=_EXPORT_ORG, projects=None):
    """MachinaClient mock routing by path: /usage, /usage/export, user/projects/search.

    `usage`/`export` may be a dict (returned) or an Exception instance (raised), to
    exercise the headline-timeout and breakdown-degradation paths.
    """
    client = MagicMock()

    def _post(path, json_data=None, quiet=False, **kwargs):
        if path.endswith("/usage/export"):
            if isinstance(export, Exception):
                raise export
            return export
        if path.endswith("/usage"):
            if isinstance(usage, Exception):
                raise usage
            return usage
        if path == "user/projects/search":
            rows = projects or []
            return {"data": rows, "pagination": {"total_documents": len(rows)}}
        return {"data": []}

    client.return_value.post.side_effect = _post
    return client


_PROJECTS = [
    {"project_id": "p1", "project_name": "Demo", "organization_id": "org_1", "status": "active"},
    {"project_id": "p2", "project_name": "Other", "organization_id": "org_2", "status": "active"},
]

# The documented `org usage --json` contract (docs-site/commands/org.md).
_PAYLOAD_KEYS = {
    "organization_id",
    "project_id",
    "source",
    "window",
    "totals",
    "by_project",
    "by_agent",
    "by_day",
    "breakdown_available",
    "incomplete",
    "projects_errored",
    "projects_skipped",
    "projects_truncated",
}


def _ledger_bodies(client, suffix):
    """Request bodies the command POSTed to paths ending in `suffix`."""
    return [
        c.args[1] for c in client.return_value.post.call_args_list if c.args[0].endswith(suffix)
    ]


def test_usage_reads_ledger_totals_and_breakdown_for_org():
    with (
        patch("machina_cli.commands.org.get_config", return_value=None),
        patch("machina_cli.commands.org.MachinaClient", _client(projects=_PROJECTS)),
    ):
        result = runner.invoke(app, ["org", "usage", "--org", "org_1", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)

    assert payload["source"] == "organization_ledger"
    assert payload["totals"] == {"prompt": 7200, "completion": 240, "total": _TOTAL, "count": 5}
    # by-day is rolled up from chart_data (not from paginated documents)
    assert payload["by_day"]["2026-06-29"] == {"total": 3150, "count": 2}
    assert payload["by_day"]["2026-06-28"] == {"total": 4290, "count": 3}
    # by-agent from the export, ordered by total desc; pid mapped to a readable name
    agents = payload["by_agent"]
    assert agents["support-assistant"]["total"] == 1100 + 2050 + 3060
    assert agents["content-enrich"]["total"] == 520 + 710
    assert next(iter(agents.keys())) == "support-assistant"
    assert "Demo" in payload["by_project"]
    assert payload["breakdown_available"] is True
    # The reconciliation the docs tell consumers to run: a complete breakdown sums
    # exactly to the ledger headline (integers, no rounding).
    assert sum(p["total"] for p in payload["by_project"].values()) == payload["totals"]["total"]
    assert "(no project)" not in payload["by_project"]
    # legacy scan flags retained but inert
    assert payload["incomplete"] is False
    assert payload["projects_errored"] == []
    assert payload["projects_skipped"] == []


def test_project_scope_reads_project_export_field_names():
    # Regression guard: the project export uses input_tokens/output_tokens/project_id,
    # NOT input/output/pid. The breakdown MUST show non-zero tokens.
    with (
        patch("machina_cli.commands.org.get_config", return_value=None),
        patch("machina_cli.commands.org.MachinaClient", _client(export=_EXPORT_PROJECT)),
    ):
        result = runner.invoke(app, ["org", "usage", "--project", "p1", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    agents = payload["by_agent"]
    assert agents["support-assistant"]["total"] == 1100
    assert agents["content-enrich"]["total"] == 520
    assert all(a["total"] > 0 for a in agents.values())  # not silently zero


def test_headline_timeout_is_actionable_not_traceback():
    # The /usage headline call is essential; a timeout must produce a clean error
    # and exit 1, never an unhandled traceback.
    with (
        patch("machina_cli.commands.org.get_config", return_value=None),
        patch("machina_cli.commands.org.MachinaClient", _client(usage=httpx.ReadTimeout("slow"))),
    ):
        result = runner.invoke(app, ["org", "usage", "--org", "org_1", "--json"])
    assert result.exit_code == 1
    assert "timed out" in result.output.lower()


def test_breakdown_failure_degrades_gracefully():
    # If the export (breakdown) call fails, the headline + by-day stay exact and the
    # command still succeeds; breakdown is flagged unavailable.
    with (
        patch("machina_cli.commands.org.get_config", return_value=None),
        patch(
            "machina_cli.commands.org.MachinaClient",
            _client(export=httpx.ReadTimeout("slow"), projects=_PROJECTS),
        ),
    ):
        result = runner.invoke(app, ["org", "usage", "--org", "org_1", "--json"])
    # Exit zero even though the breakdown is missing: the exit code alone does NOT
    # mean "complete" -- `breakdown_available` is the only signal.
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert set(payload) == _PAYLOAD_KEYS
    assert payload["totals"] == {"prompt": 7200, "completion": 240, "total": _TOTAL, "count": 5}
    assert payload["by_day"]["2026-06-29"]["total"] == 3150
    assert payload["breakdown_available"] is False
    # Empty breakdowns here mean "unknown", not "zero usage per project/agent".
    assert payload["by_agent"] == {}
    assert payload["by_project"] == {}
    # The legacy scan flags do not signal this condition; consumers must not rely on them.
    assert payload["incomplete"] is False
    assert payload["projects_errored"] == []


def test_usage_without_project_lands_in_no_project_bucket():
    # Ledger rows with no project id (e.g. non-LLM metered calls) are kept in an
    # explicit "(no project)" / "(unnamed)" bucket -- never dropped or folded into a
    # real project -- so the sum still reconciles and consumers can reject them.
    export = {
        "data": {
            "documents": [
                *_EXPORT_ORG["data"]["documents"][:4],
                {"date": "2026-06-28 08:00:00", "input": 700, "output": 10, "pid": ""},
            ]
        }
    }
    with (
        patch("machina_cli.commands.org.get_config", return_value=None),
        patch("machina_cli.commands.org.MachinaClient", _client(export=export, projects=_PROJECTS)),
    ):
        result = runner.invoke(app, ["org", "usage", "--org", "org_1", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["breakdown_available"] is True
    assert payload["by_project"]["(no project)"]["total"] == 710
    assert payload["by_agent"]["(unnamed)"]["total"] == 710
    assert payload["by_project"]["Demo"]["total"] == _TOTAL - 710
    assert sum(p["total"] for p in payload["by_project"].values()) == payload["totals"]["total"]


def test_resolve_org_projects_maps_names_and_labels_unnamed_stub():
    from machina_cli.commands import org as org_mod

    projects = [
        {"project_id": "p1", "project_name": "Real One", "organization_id": "org_1"},
        {"project_id": "0123456789abcdef01234567", "organization_id": "org_1"},  # bare stub
        {"project_id": "p3", "project_name": "Other Org", "organization_id": "org_2"},
    ]
    with patch("machina_cli.commands.org.MachinaClient", _client(projects=projects)):
        names = org_mod._resolve_org_projects("org_1")
    assert names["p1"] == "Real One"
    assert names["0123456789abcdef01234567"] == "(unnamed:01234567)"
    assert "p3" not in names  # other org excluded


def test_usage_no_org_no_project_errors():
    with patch("machina_cli.commands.org.get_config", return_value=None):
        result = runner.invoke(app, ["org", "usage"])
    assert result.exit_code == 1
    assert "No organization specified" in result.output


def test_usage_console_reports_headline_and_source():
    with (
        patch("machina_cli.commands.org.get_config", return_value=None),
        patch("machina_cli.commands.org.MachinaClient", _client(projects=_PROJECTS)),
    ):
        result = runner.invoke(app, ["org", "usage", "--org", "org_1"])
    assert result.exit_code == 0, result.output
    assert "Token consumption" in result.output
    assert "organization_ledger" in result.output


def test_month_flag_sets_full_calendar_window():
    # Invoicing: --month YYYY-MM must cover the whole calendar month, inclusive.
    from datetime import datetime as _dt
    from datetime import timezone

    client = _client(projects=_PROJECTS)
    with (
        patch("machina_cli.commands.org.get_config", return_value=None),
        patch("machina_cli.commands.org.MachinaClient", client),
    ):
        result = runner.invoke(
            app, ["org", "usage", "--org", "org_1", "--month", "2026-02", "--json"]
        )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    # Monthly output shape: the full documented contract, the explicit org echoed
    # back, and exact integer token totals.
    assert set(payload) == _PAYLOAD_KEYS
    assert payload["organization_id"] == "org_1"
    assert payload["project_id"] is None
    assert payload["source"] == "organization_ledger"
    assert payload["totals"] == {"prompt": 7200, "completion": 240, "total": _TOTAL, "count": 5}
    assert all(isinstance(v, int) for v in payload["totals"].values())
    window = payload["window"]
    assert set(window) == {"from", "to", "label", "days"}
    assert window["from"] == "2026-02-01"
    assert window["to"] == "2026-02-28"  # non-leap year: last day is the 28th
    assert window["label"] == _dt(2026, 2, 1, tzinfo=timezone.utc).strftime("%B %Y")
    # The same inclusive calendar-month bounds reach both ledger calls.
    for body in _ledger_bodies(client, "/usage") + _ledger_bodies(client, "/usage/export"):
        assert (body["start_date"], body["end_date"]) == ("2026-02-01", "2026-02-28")
    paths = [c.args[0] for c in client.return_value.post.call_args_list]
    assert "organization/org_1/usage" in paths


def test_month_flag_handles_leap_year():
    with (
        patch("machina_cli.commands.org.get_config", return_value=None),
        patch("machina_cli.commands.org.MachinaClient", _client(projects=_PROJECTS)),
    ):
        result = runner.invoke(
            app, ["org", "usage", "--org", "org_1", "--month", "2024-02", "--json"]
        )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["window"]["to"] == "2024-02-29"  # leap day included


def test_month_flag_rejects_bad_format():
    with (
        patch("machina_cli.commands.org.get_config", return_value=None),
        patch("machina_cli.commands.org.MachinaClient", _client(projects=_PROJECTS)),
    ):
        result = runner.invoke(
            app, ["org", "usage", "--org", "org_1", "--month", "2026-13", "--json"]
        )
    assert result.exit_code == 1
    assert "YYYY-MM" in result.output


def test_last_month_flag_is_a_full_prior_calendar_month():
    import calendar
    from datetime import datetime as _dt
    from datetime import timedelta, timezone

    def _prior_utc_month():
        now = _dt.now(timezone.utc)
        prev = _dt(now.year, now.month, 1, tzinfo=timezone.utc) - timedelta(days=1)
        last = calendar.monthrange(prev.year, prev.month)[1]
        return (f"{prev:%Y-%m}-01", f"{prev:%Y-%m}-{last:02d}")

    before = _prior_utc_month()
    with (
        patch("machina_cli.commands.org.get_config", return_value=None),
        patch("machina_cli.commands.org.MachinaClient", _client(projects=_PROJECTS)),
    ):
        result = runner.invoke(app, ["org", "usage", "--org", "org_1", "--last-month", "--json"])
    after = _prior_utc_month()
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert set(payload) == _PAYLOAD_KEYS
    assert payload["organization_id"] == "org_1"
    window = payload["window"]
    # Exactly the previous UTC calendar month, first through last day inclusive
    # (before/after brackets a run that straddles a UTC month rollover).
    assert (window["from"], window["to"]) in {before, after}
    assert window["label"] != "last 30d"  # not the rolling window


# --- charts: the rebrand's sparkline / meter, actually wired in ---------------
# theme.sparkline and theme.meter shipped in 0.11.0 defined but unused. These
# pin them to the surface that has the data, so they cannot drift back into
# dead code.


def test_usage_draws_a_sparkline_over_the_window():
    """Two or more days of data render the trend line above the breakdown."""
    with (
        patch("machina_cli.commands.org.get_config", return_value=None),
        patch("machina_cli.commands.org.MachinaClient", _client(projects=_PROJECTS)),
    ):
        result = runner.invoke(app, ["org", "usage", "--org", "org_1"])

    assert result.exit_code == 0, result.output
    # _USAGE carries two distinct days, so the series has two block glyphs.
    assert any(ch in result.output for ch in "▁▂▃▄▅▆▇█"), result.output
    assert "peak" in result.output


def test_usage_renders_a_bar_per_day_against_the_window_peak():
    """Each day gets a bar scaled to the busiest day, so the shape is scannable.

    This fixture has a single project (every export row is pid p1), so the
    by-project table is correctly suppressed -- the by-day bars are what it
    exercises.
    """
    with (
        patch("machina_cli.commands.org.get_config", return_value=None),
        patch("machina_cli.commands.org.MachinaClient", _client(projects=_PROJECTS)),
    ):
        result = runner.invoke(app, ["org", "usage", "--org", "org_1"])

    assert result.exit_code == 0, result.output
    assert "By day" in result.output
    # meter() draws with full/half/empty blocks; the peak day is a full bar.
    assert "█" in result.output, result.output
    assert any(ch in result.output for ch in "▓░"), result.output


def test_usage_json_carries_no_chart_glyphs():
    """--json stays a data contract: no block drawing characters leak into it."""
    with (
        patch("machina_cli.commands.org.get_config", return_value=None),
        patch("machina_cli.commands.org.MachinaClient", _client(projects=_PROJECTS)),
    ):
        result = runner.invoke(app, ["org", "usage", "--org", "org_1", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert "by_day" in payload
    assert not any(ch in result.stdout for ch in "▁▂▃▄▅▆▇█▓░")
