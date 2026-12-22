"""Input the CLI does not understand stops the command, and a failed build exits non-zero."""

import json

import pytest
from typer.testing import CliRunner

from machina_cli import config
from machina_cli.commands import factory
from machina_cli.main import app
from tests.test_execution_truth import RUN, WF_RUN, api  # noqa: F401  (fixture)

runner = CliRunner(env={"COLUMNS": "200", "BROWSER": "/usr/bin/true"})


def run(kind, *params):
    return runner.invoke(app, [kind, "run", "thing", "--project", "p", "--json", *params])


@pytest.mark.parametrize("kind", ["agent", "workflow"])
@pytest.mark.parametrize("bad", ["season", "=2026"])
def test_a_parameter_without_a_name_or_value_stops_the_run(api, kind, bad):  # noqa: F811
    result = run(kind, "team=50", bad)
    assert result.exit_code == 2
    assert bad in result.output and "key=value" in result.output
    assert api.posts() == []


@pytest.mark.parametrize(("kind", "run_id"), [("agent", RUN), ("workflow", WF_RUN)])
def test_values_that_are_not_plain_numbers_stay_as_written(api, kind, run_id):  # noqa: F811
    api.submit = (200, {"status": True, "data": {f"{kind}_run_id": run_id}})
    extra = ["--async"] if kind == "workflow" else []
    result = run(
        kind, "id=007", "zero=0", "n=50", "odd=\u00b2", "live=TRUE", "empty=", "q=a=b", *extra
    )
    assert result.exit_code == 0, (result.output, result.exception)
    body = json.loads(api.posts()[-1].content)
    assert body.get("context-agent", body) == {
        "id": "007",
        "zero": 0,
        "n": 50,
        "odd": "\u00b2",
        "live": True,
        "empty": "",
        "q": "a=b",
    }


@pytest.fixture
def build(monkeypatch):
    """A Factory whose job is in ``status``."""

    def set_status(status):
        class Factory:
            mode = "session"

            def __init__(self, project_id):
                pass

            def get(self, path):
                node = {"id": "j1", "status": status, "task": "t"}
                return {"root": node, "current": node}

            def post(self, path, body=None):
                return {"projectId": "j1"} if "open-pr" not in path else {}

        monkeypatch.setattr(factory, "FactoryClient", Factory)
        ticks = iter(range(10_000))
        monkeypatch.setattr(factory.time, "sleep", lambda seconds: next(ticks))

    return set_status


@pytest.mark.parametrize(
    ("status", "code"),
    [("completed", 0), ("failed", 1), ("cancelled", 1), ("running", 3), ("", 3)],
)
@pytest.mark.parametrize(
    "argv", [["watch", "j1"], ["run", "x", "--watch"], ["follow-up", "j1", "x", "--watch"]]
)
def test_watching_a_build_exits_with_its_result(build, argv, status, code):
    build(status)
    assert runner.invoke(app, ["factory", *argv]).exit_code == code


def test_json_watch_waits_and_reports_the_status(build):
    build("failed")
    result = runner.invoke(app, ["factory", "run", "x", "--watch", "--json"])
    assert result.exit_code == 1
    assert '"status": "failed"' in result.output


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.json")


@pytest.mark.parametrize("flag", [[], ["--json"]])
@pytest.mark.parametrize("key", ["default_project", "api_token"])
def test_an_unknown_setting_is_refused_without_repeating_the_value(home, key, flag):
    result = runner.invoke(app, ["config", "set", key, "typed-value", *flag])
    assert result.exit_code == 2
    assert key in result.output and "default_project_id" in result.output
    assert "typed-value" not in result.output
    assert config.get_config(key) is None


def test_every_setting_can_be_set(home):
    for key in config.DEFAULT_CONFIG:
        assert runner.invoke(app, ["config", "set", key, "v"]).exit_code == 0
        assert config.get_config(key) == "v"


def test_getting_an_unknown_setting_fails(home):
    assert runner.invoke(app, ["config", "get", "default_project"]).exit_code == 1
