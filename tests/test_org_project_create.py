"""`org create` / `project create`: the slug lookup must send what Core's routes read.

Regression: both commands posted ``{"name": ...}`` to ``generate-slug``. The org
route reads ``organization_name`` and the project route reads ``organization_id`` +
``project_name``; for anything else Core answers with a string error code
(``DATA_REQUIRED``) that it also uses as the HTTP status, i.e. the illegal status line
``HTTP/1.1 0 DATA_REQUIRED``. So neither command could create anything without
``--slug``, for any user.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import httpx
import pytest
from typer.testing import CliRunner

from machina_cli.client import MachinaClient
from machina_cli.main import app

runner = CliRunner()


def _client(slug="fightwise", created_id="id_1"):
    """MachinaClient mock: records posts, answers slug and create calls."""
    client = MagicMock()

    def _post(path, payload=None, **_):
        if path.endswith("generate-slug"):
            return {"data": {"slug": slug}}
        return {"data": {"id": created_id}}

    client.return_value.post.side_effect = _post
    return client


def _posts(client):
    return [(c.args[0], c.args[1]) for c in client.return_value.post.call_args_list]


def test_org_create_asks_for_the_slug_with_organization_name():
    client = _client()
    with (
        patch("machina_cli.commands.org.MachinaClient", client),
        patch("machina_cli.commands.org.get_config", return_value="org_default"),
        patch("machina_cli.commands.org.set_config"),
    ):
        result = runner.invoke(app, ["org", "create", "FightWise", "--json"])
    assert result.exit_code == 0, result.output
    assert _posts(client) == [
        ("organization/generate-slug", {"organization_name": "FightWise"}),
        ("organization", {"name": "FightWise", "slug": "fightwise", "status": "active"}),
    ]
    assert json.loads(result.output)["slug"] == "fightwise"


def test_org_create_with_slug_skips_the_lookup():
    client = _client()
    with (
        patch("machina_cli.commands.org.MachinaClient", client),
        patch("machina_cli.commands.org.get_config", return_value="org_default"),
        patch("machina_cli.commands.org.set_config"),
    ):
        result = runner.invoke(app, ["org", "create", "FightWise", "--slug", "fw", "--json"])
    assert result.exit_code == 0, result.output
    assert [path for path, _ in _posts(client)] == ["organization"]


def test_project_create_asks_for_the_slug_with_org_and_project_name():
    client = _client(slug="fight-analytics")
    with (
        patch("machina_cli.commands.project.MachinaClient", client),
        patch("machina_cli.commands.project.get_config", return_value="org_default"),
        patch("machina_cli.commands.project.set_config"),
    ):
        result = runner.invoke(
            app, ["project", "create", "Fight Analytics", "--org", "org_1", "--json"]
        )
    assert result.exit_code == 0, result.output
    assert _posts(client) == [
        (
            "project/generate-slug",
            {"organization_id": "org_1", "project_name": "Fight Analytics"},
        ),
        (
            "project",
            {
                "name": "Fight Analytics",
                "slug": "fight-analytics",
                "organization_id": "org_1",
                "status": "active",
            },
        ),
    ]


def test_malformed_status_line_is_an_error_not_a_traceback(capsys):
    boom = MagicMock()
    boom.return_value.__enter__.return_value.post.side_effect = httpx.RemoteProtocolError(
        "illegal status line: bytearray(b'HTTP/1.1 0 DATA_REQUIRED')"
    )
    with (
        patch("machina_cli.client.resolve_auth_token", return_value=("X-Session-Token", "s")),
        patch("machina_cli.client.httpx.Client", boom),
        pytest.raises(SystemExit) as exit_info,
    ):
        MachinaClient("https://api.example").post("organization/generate-slug", {})
    assert exit_info.value.code == 1
    assert "malformed response" in " ".join(capsys.readouterr().err.split())
