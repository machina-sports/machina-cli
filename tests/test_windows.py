"""What a Windows user hits, reproduced on any system.

Windows Python has no ``readline``, opens files as cp1252 unless told otherwise,
and gives a redirected stdout the same encoding.
"""

import io
import json
import os
import subprocess
import sys
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from machina_cli import agent_mode, config_resources, main, updater

runner = CliRunner(env={"COLUMNS": "200"})


def test_session_opens_without_readline(tmp_path):
    code = (
        "import sys; sys.modules['readline'] = None\n"
        "from machina_cli.main import run\n"
        "sys.argv = ['machina']; run()"
    )
    env = {**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
    result = subprocess.run(
        [sys.executable, "-c", code],
        input="version\nexit\n",
        env=env,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "machina-cli v" in result.stdout and "Goodbye" in result.stdout
    assert "\001" not in result.stdout


def test_definition_files_are_read_as_utf8(tmp_path, monkeypatch):
    path = tmp_path / "agent.json"
    path.write_bytes('{"name": "S\u00e3o Paulo"}'.encode())
    real = io.text_encoding
    monkeypatch.setattr(
        io, "text_encoding", lambda enc, *a: "cp1252" if enc is None else real(enc, *a)
    )
    assert config_resources.load_file(str(path)) == {"name": "S\u00e3o Paulo"}


def cp1252():
    return io.TextIOWrapper(io.BytesIO(), encoding="cp1252", newline="")


def test_json_is_valid_on_a_cp1252_stream(monkeypatch):
    out = cp1252()
    monkeypatch.setattr(sys, "stdout", out)
    agent_mode.write_json({"name": "\u0141\u00f3d\u017a \u2726"})
    assert (
        json.loads(out.buffer.getvalue().decode("cp1252"))["name"] == "\u0141\u00f3d\u017a \u2726"
    )


def test_text_output_survives_a_cp1252_stream(monkeypatch):
    out = cp1252()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "argv", ["machina", "--help"])
    with pytest.raises(SystemExit) as stop:
        main.run()
    assert not stop.value.code
    assert b"workflow" in out.buffer.getvalue()


def update(*args, **patches):
    defaults = {
        "get_latest_version": lambda: "99.0.0",
        "_show_release_notes": lambda version: None,
        "_installation_kind": lambda: "binary",
    }
    with patch.multiple(updater, **{**defaults, **patches}):
        return runner.invoke(main.app, ["update", *args])


def test_windows_binary_gets_the_powershell_installer():
    with patch("platform.system", return_value="Windows"):
        result = update()
    assert result.exit_code == 1
    assert "install.ps1 | iex" in result.output and "bash" not in result.output


@pytest.mark.parametrize("kind", ["binary", "python"])
def test_failed_update_exits_non_zero(kind):
    result = update(
        _installation_kind=lambda: kind,
        _update_binary=lambda version: False,
        _update_python_package=lambda version, force: False,
    )
    assert result.exit_code == 1


def test_failed_check_exits_non_zero():
    assert update("--check", get_latest_version=lambda: None).exit_code == 1


def test_nothing_to_update_is_success():
    assert update(get_latest_version=lambda: updater.__version__).exit_code == 0
