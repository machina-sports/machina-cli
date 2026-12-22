"""The `--json` contract an agent relies on, checked for every command.

See ``machina_cli.agent_mode``. Each command runs the way an agent would run
it: no terminal on stdin, no credentials, and an API that refuses connections.
Whatever happens, stdout must hold JSON only and the exit code must be one of
the documented ones.
"""

from __future__ import annotations

import json
import sys

import pytest
import typer

from machina_cli import __version__, agent_mode, config, theme, update_check, updater
from machina_cli.main import app

ROOT = typer.main.get_command(app)
DOCUMENTED_EXIT_CODES = {
    agent_mode.EXIT_OK,
    agent_mode.EXIT_ERROR,
    agent_mode.EXIT_USAGE,
    3,  # run commands only: outcome unknown
    agent_mode.EXIT_AUTH,
}


def _leaves(command, path=()):
    commands = getattr(command, "commands", None)
    if commands:
        for name, sub in commands.items():
            yield from _leaves(sub, (*path, name))
    else:
        yield path, command


def _argv(path, command):
    args = []
    for param in command.params:
        if getattr(param, "param_type_name", "") == "argument" and param.required:
            args += ["x"] * max(param.nargs, 1)
    return [*path, *args, "--json"]


COMMANDS = [(path, cmd) for path, cmd in _leaves(ROOT) if path and path[0] != "sports"]


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    home = tmp_path / ".machina"
    monkeypatch.setattr(config, "CONFIG_DIR", home)
    monkeypatch.setattr(config, "CONFIG_FILE", home / "config.json")
    monkeypatch.setattr(config, "CREDS_FILE", home / "credentials.json")
    monkeypatch.setattr(update_check, "CONFIG_DIR", home)
    for name in [k for k in list(__import__("os").environ) if k.startswith("MACHINA_")]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MACHINA_API_URL", "http://127.0.0.1:9")
    monkeypatch.setattr("webbrowser.open", lambda *a, **k: True)
    monkeypatch.setattr(updater, "get_latest_version", lambda: __version__)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _run(argv, capsys):
    code = agent_mode.run(ROOT, argv)
    out = capsys.readouterr().out
    documents = [json.loads(line) for line in out.splitlines() if line.strip()]
    return code, out, documents


@pytest.mark.parametrize(
    ("path", "command"), COMMANDS, ids=[" ".join(path) for path, _ in COMMANDS]
)
def test_every_command_answers_in_json(path, command, isolated, capsys):
    code, out, documents = _run(_argv(path, command), capsys)

    assert documents, f"no JSON on stdout for `machina {' '.join(path)} --json`"
    assert "\x1b[" not in out
    assert code in DOCUMENTED_EXIT_CODES
    if code == agent_mode.EXIT_AUTH:
        assert documents[-1].get("ok") is False or "authenticated" in documents[-1]


def test_not_signed_in_is_exit_77_with_a_fix(isolated, capsys):
    code, _, (doc,) = _run(["workflow", "list", "--json"], capsys)

    assert code == agent_mode.EXIT_AUTH
    assert doc == {
        "ok": False,
        "command": "workflow list",
        "exit_code": 77,
        "error": {
            "message": "Not authenticated.",
            "detail": None,
            "fix": "machina login",
            "type": "auth_required",
        },
    }


def test_usage_error_is_exit_2(isolated, capsys):
    code, _, (doc,) = _run(["workflow", "create", "--json"], capsys)

    assert code == agent_mode.EXIT_USAGE
    assert doc["error"]["type"] == "usage"
    assert "--file" in doc["error"]["message"]


def test_command_without_its_own_json_option_still_answers(isolated, capsys):
    code, out, (doc,) = _run(["auth", "logout", "--json"], capsys)

    assert code == 0
    assert doc["ok"] is True
    assert doc["command"] == "auth logout"
    assert {"level": "ok", "message": "Local credentials cleared."} in doc["messages"]
    assert "Opening browser" not in out  # the human lines went to stderr


def test_login_without_a_terminal_names_the_flag_instead_of_waiting(isolated, capsys):
    code, _, (doc,) = _run(["auth", "login", "--json"], capsys)

    assert code == agent_mode.EXIT_USAGE
    assert doc["error"]["type"] == "usage"
    assert "--api-key" in doc["error"]["fix"]


def test_login_without_a_terminal_fails_in_human_mode_too(isolated, monkeypatch, capsys):
    from typer.testing import CliRunner

    result = CliRunner().invoke(app, ["auth", "login"])

    assert result.exit_code == agent_mode.EXIT_USAGE
    assert "--api-key" in result.output


def test_machina_output_env_turns_json_on(isolated, monkeypatch, capsys):
    monkeypatch.setenv("MACHINA_OUTPUT", "json")
    argv = ["version"]
    assert agent_mode.json_requested(argv)

    code, _, (doc,) = _run(argv, capsys)

    assert code == 0
    assert doc == {"name": "machina-cli", "version": __version__}


def test_no_command_is_a_usage_error(isolated, capsys):
    code, _, (doc,) = _run(["--json"], capsys)

    assert code == agent_mode.EXIT_USAGE
    assert doc["error"]["message"] == "no command given"


def test_mutation_commands_report_what_they_changed(isolated, capsys):
    code, _, (doc,) = _run(["config", "set", "output_format", "json", "--json"], capsys)

    assert code == 0
    assert doc == {"key": "output_format", "value": "json"}
    assert config.get_config("output_format") == "json"


def test_require_terminal_exits_2_and_names_the_flag(monkeypatch, capsys):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)

    with pytest.raises(SystemExit) as exc:
        theme.require_terminal("Confirmation", "--yes", "pass")

    assert exc.value.code == agent_mode.EXIT_USAGE
    assert "--yes" in capsys.readouterr().err


def test_human_output_is_unchanged_without_json(isolated, capsys):
    from typer.testing import CliRunner

    result = CliRunner().invoke(app, ["config", "set", "output_format", "json"])

    assert result.exit_code == 0
    assert "output_format" in result.output
    with pytest.raises(json.JSONDecodeError):
        json.loads(result.output)
