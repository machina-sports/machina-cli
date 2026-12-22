"""The prompt must name the project and organization that commands really use."""

import json

import pytest
from typer.testing import CliRunner

from machina_cli import config
from machina_cli.client import MachinaClient
from machina_cli.main import app
from machina_cli.repl import _build_prompt

runner = CliRunner(env={"COLUMNS": "200"})

ROWS = {
    "user/projects/search": [
        {"project_id": "p1", "project_name": "Alpha"},
        {"project_id": "p2", "project_name": "Beta"},
    ],
    "user/organizations/search": [
        {"organization_id": "o1", "organization_name": "First"},
        {"organization_id": "o2", "organization_name": "Second"},
    ],
}
CASES = [("project", "p", "Alpha", "Beta"), ("org", "o", "First", "Second")]


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(config, "CREDS_FILE", tmp_path / "credentials.json")
    monkeypatch.setenv("MACHINA_API_KEY", "test-key")
    monkeypatch.setattr(MachinaClient, "post", lambda self, path, *a, **k: {"data": ROWS[path]})


def prompt() -> str:
    shell = runner.invoke(app, ["shell-prompt"]).output
    assert shell.strip().removeprefix("✦ ") in _build_prompt()
    return shell


@pytest.mark.parametrize("group, prefix, first, second", CASES)
def test_known_id_shows_its_name(group, prefix, first, second):
    runner.invoke(app, [group, "use", f"{prefix}1"])
    assert first in prompt()
    result = runner.invoke(app, [group, "use", f"{prefix}2"])
    assert result.exit_code == 0 and "not in your" not in result.output
    assert second in prompt()


@pytest.mark.parametrize("group, prefix, first, second", CASES)
def test_unknown_id_warns_and_drops_the_old_name(group, prefix, first, second):
    runner.invoke(app, [group, "use", f"{prefix}1"])
    result = runner.invoke(app, [group, "use", "typo"])
    assert result.exit_code == 0
    assert "typo is not in your" in result.output
    assert first not in prompt() and "typo" in prompt()


@pytest.mark.parametrize("group, prefix, first, second", CASES)
def test_failed_lookup_drops_the_old_name(monkeypatch, group, prefix, first, second):
    runner.invoke(app, [group, "use", f"{prefix}1"])

    def down(self, path, *a, **k):
        raise SystemExit(1)

    monkeypatch.setattr(MachinaClient, "post", down)
    result = runner.invoke(app, [group, "use", f"{prefix}2"])
    assert "not in your" not in result.output  # unknown is not the same as absent
    assert first not in prompt()


@pytest.mark.parametrize(
    "argv, key",
    [
        (["project", "create", "New", "--org", "o1", "--slug", "new"], "project"),
        (["org", "create", "New", "--slug", "new"], "organization"),
    ],
)
def test_create_sets_a_complete_default(monkeypatch, argv, key):
    monkeypatch.setattr(MachinaClient, "post", lambda self, *a, **k: {"data": {"id": "n1"}})
    config.set_config(f"default_{key}_name", "Old")
    result = runner.invoke(app, [*argv, "--json"])
    assert json.loads(result.stdout)["set_as_default"] is True
    assert config.get_config(f"default_{key}_id") == "n1"
    assert "New" in prompt() and "Old" not in prompt()
