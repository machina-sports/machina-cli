"""Text from the API is printed as it is, and errors do not crash while being printed."""

import httpx
import pytest
from typer.testing import CliRunner

from machina_cli import config, factory_client
from machina_cli.client import MachinaClient
from machina_cli.main import app
from machina_cli.project_client import ProjectClient

# "[key]" used to vanish and "[/v1/items]" used to raise MarkupError.
TEXT = "Reads [/v1/items] with [key]"
KEY = "key-" + "a" * 200

runner = CliRunner(env={"COLUMNS": "80"})


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(config, "CREDS_FILE", tmp_path / "credentials.json")
    monkeypatch.setenv("MACHINA_API_KEY", KEY)
    monkeypatch.setattr(ProjectClient, "__init__", lambda self, project_id=None: None)


def serve(monkeypatch, record):
    monkeypatch.setattr(ProjectClient, "get", lambda self, *a, **k: {"data": record})
    monkeypatch.setattr(
        ProjectClient, "post", lambda self, *a, **k: {"data": {"workflow_run_id": "r1"}}
    )


@pytest.mark.parametrize("kind", ["agent", "workflow", "connector", "mapping", "prompt"])
def test_get_shows_the_description_as_written(monkeypatch, kind):
    field = "prompt" if kind == "prompt" else "description"
    serve(monkeypatch, {"_id": "1", "name": "demo", field: TEXT})
    result = runner.invoke(app, [kind, "get", "demo"])
    assert result.exit_code == 0, result.exception
    assert TEXT in result.output


def test_document_content_is_shown_as_written(monkeypatch):
    serve(monkeypatch, {"_id": "1", "name": "demo", "content": TEXT})
    assert TEXT in runner.invoke(app, ["document", "get", "1"]).output


def test_failed_run_shows_its_error(monkeypatch):
    serve(monkeypatch, {"_id": "r1", "status": "failed", "error": TEXT, "audit": {"reason": TEXT}})
    result = runner.invoke(app, ["workflow", "run", "demo", f"note={TEXT}"])
    assert result.exit_code == 1 and isinstance(result.exception, SystemExit)
    assert result.output.count(TEXT) == 2
    result = runner.invoke(app, ["execution", "get", "--workflow", "r1"])
    assert result.exit_code == 0 and TEXT in result.output


def core(monkeypatch, data):
    monkeypatch.setattr(MachinaClient, "post", lambda self, *a, **k: {"data": data})


def test_new_key_is_on_one_line(monkeypatch):
    core(monkeypatch, {"api_key": KEY})
    result = runner.invoke(app, ["credentials", "generate", "--org", "o", "--project", "p"])
    assert KEY in result.output


def test_show_keys_shows_whole_keys(monkeypatch):
    core(monkeypatch, [{"_id": "k1", "name": "main", "key": KEY}])
    assert KEY in runner.invoke(app, ["credentials", "list", "-p", "p", "--show-keys"]).output
    assert KEY not in runner.invoke(app, ["credentials", "list", "-p", "p"]).output


def test_connect_reveal_prints_a_usable_token(monkeypatch):
    monkeypatch.setattr(
        "machina_cli.commands.connect.resolve_base_url",
        lambda project_id, json_output: (project_id, "https://" + "long-name-" * 9 + ".test"),
    )
    output = runner.invoke(app, ["connect", "p1", "--reveal"]).output
    assert KEY in output
    assert "https://" + "long-name-" * 9 + ".test/mcp" in output


def test_skill_without_entrypoints_is_an_error_message(monkeypatch, tmp_path):
    (tmp_path / "demo").mkdir()
    (tmp_path / "demo" / "skill.yml").write_text("skill:\n  name: demo\n")
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["skills", "run", "demo"])
    assert result.exit_code == 1 and isinstance(result.exception, SystemExit)
    assert "No runnable entrypoints" in result.output


@pytest.mark.parametrize("status", [401, 402, 403, 404, 500, 503])
def test_factory_errors_are_messages(monkeypatch, capsys, status):
    client = factory_client.FactoryClient()
    with pytest.raises(SystemExit) as stop:
        client._handle_response(httpx.Response(status, json={"error": "the reason"}))
    assert stop.value.code == 1
    assert capsys.readouterr().err.strip()


def test_factory_whoami_without_identity(monkeypatch):
    monkeypatch.setattr(factory_client.FactoryClient, "get", lambda self, path: {})
    result = runner.invoke(app, ["factory", "whoami"])
    assert result.exit_code == 0 and "does not recognize you" in result.output
