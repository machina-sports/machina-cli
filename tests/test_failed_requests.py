"""A request that was refused, lost or not understood must never look like success."""

import json
import sys

import httpx
import pytest

from machina_cli import client, config, execution_outcome, main, project_client

REAL_CLIENT = httpx.Client


@pytest.fixture
def api(tmp_path, monkeypatch):
    """Run the CLI's real entry point against a scripted API."""
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(config, "CREDS_FILE", tmp_path / "credentials.json")
    monkeypatch.setenv("MACHINA_API_KEY", "test-key")
    monkeypatch.setenv("MACHINA_API_URL", "https://api.example.test")

    def answer(handler):
        monkeypatch.setattr(
            httpx,
            "Client",
            lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler), **kw),
        )

    return answer


def run(monkeypatch, *argv) -> int:
    monkeypatch.setattr(sys, "argv", ["machina", *argv])
    with pytest.raises(SystemExit) as stop:
        main.run()
    code = stop.value.code
    return code if isinstance(code, int) else int(code is not None)  # as the shell sees it


@pytest.mark.parametrize("status", [301, 400, 405, 409, 413, 422, 429])
@pytest.mark.parametrize(
    "argv",
    [
        ["credentials", "revoke", "key-1"],
        ["credentials", "generate", "--org", "o1", "--project", "p1"],
        ["project", "create", "Demo", "--org", "o1", "--slug", "demo"],
        ["project", "list"],
        ["deploy", "restart", "--org", "o1"],
    ],
)
def test_refused_request_fails(api, monkeypatch, capsys, status, argv):
    api(lambda request: httpx.Response(status, text="<html>refused</html>"))
    assert run(monkeypatch, *argv) == 1
    out = capsys.readouterr()
    assert f"HTTP {status}" in out.err
    assert "revoked" not in out.out and "created" not in out.out
    assert not config.get_config("default_project_id")


def test_web_page_instead_of_json_fails(api, monkeypatch, capsys):
    api(lambda request: httpx.Response(200, text="<html>Sign in</html>"))
    assert run(monkeypatch, "credentials", "revoke", "key-1") == 1
    assert "not JSON" in capsys.readouterr().err


def test_empty_success_is_still_success(api, monkeypatch):
    api(lambda request: httpx.Response(204))
    assert run(monkeypatch, "credentials", "revoke", "key-1") == 0


def test_plain_text_error_is_shown(api, monkeypatch, capsys):
    api(lambda request: httpx.Response(401, json={"error": "Invalid Api Key"}))
    assert run(monkeypatch, "project", "list") == 1
    assert "Invalid Api Key" in capsys.readouterr().err


def _slow(request):
    raise httpx.ReadTimeout("timed out", request=request)


def test_timeout_is_one_sentence(api, monkeypatch, capsys):
    api(_slow)
    assert run(monkeypatch, "credentials", "revoke", "key-1") == 1
    out = capsys.readouterr()
    assert "did not answer in time" in out.err
    assert "check before retrying" in out.err.replace("\n", " ")
    assert "Traceback" not in out.err + out.out


def test_timeout_in_json_mode(api, monkeypatch, capsys):
    api(_slow)
    assert run(monkeypatch, "project", "list", "--json") == 1
    error = json.loads(capsys.readouterr().out)["error"]
    assert "did not answer in time" in error["message"]


@pytest.fixture
def project(monkeypatch):
    monkeypatch.setattr(
        project_client,
        "_get_project_session",
        lambda project_id: {"token": "t", "api_url": "https://project.example.test"},
    )


@pytest.mark.parametrize("status, body", [(301, ""), (200, "<html>Sign in</html>")])
def test_push_does_not_claim_a_deploy(api, project, monkeypatch, tmp_path, capsys, status, body):
    (tmp_path / "agent").mkdir()
    api(lambda request: httpx.Response(status, text=body))
    assert run(monkeypatch, "template", "push", str(tmp_path / "agent"), "-p", "p1") == 1
    assert "Successfully deployed" not in capsys.readouterr().out


def test_unreadable_answer_to_a_run_stays_unknown(api, project, monkeypatch):
    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json={"status": True, "data": {"name": "w"}})
        return httpx.Response(200, text="<html>gateway</html>")

    api(handler)
    code = run(monkeypatch, "workflow", "run", "w", "a=1", "-p", "p1")
    assert code == execution_outcome.EXIT_UNKNOWN


def test_transport_failure_without_a_request():
    message, detail = client.transport_failure(httpx.ReadError("reset"))
    assert "was lost" in message and detail is None
