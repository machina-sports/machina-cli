"""Installing and pushing skills: say what really happened, send only the template."""

import json
import zipfile

import httpx
import pytest
from typer.testing import CliRunner

from machina_cli.commands import template
from machina_cli.main import app

REAL_CLIENT = httpx.Client
runner = CliRunner(env={"COLUMNS": "200", "GH_TOKEN": "", "GITHUB_TOKEN": ""})


@pytest.fixture
def project(tmp_path, monkeypatch):
    """An empty workspace and a project that accepts everything."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BROWSER", "/usr/bin/true")
    sent = {}

    class Project:
        def __init__(self, project_id):
            pass

        def post(self, path, body):
            sent["install"] = json.loads(json.dumps(body))  # what httpx has to do with it
            return {"status": True}

        def post_file(self, path, file):
            with zipfile.ZipFile(file) as archive:
                sent["files"] = {name for name in archive.namelist() if not name.endswith("/")}
            return {"status": True}

    monkeypatch.setattr(template, "ProjectClient", Project)
    return sent


@pytest.fixture
def github(monkeypatch):
    """Answer GitHub with ``files``: {path: content}, or refuse everything."""

    def serve(files=None, status=200, broken=()):
        def handler(request):
            path = request.url.path.split("/contents/")[-1].lstrip("/")
            if status != 200 or path in broken:
                return httpx.Response(status if status != 200 else 500)
            if request.url.host == "raw.example.test":
                return httpx.Response(200, text=files[path])
            entries = {}
            for name in files or {}:
                if name.startswith(path + "/"):
                    head, _, rest = name[len(path) + 1 :].partition("/")
                    entries[head] = (
                        {"type": "dir", "name": head}
                        if rest
                        else {
                            "type": "file",
                            "name": head,
                            "download_url": f"https://raw.example.test/{name}",
                        }
                    )
            return httpx.Response(200, json=list(entries.values()))

        monkeypatch.setattr(
            httpx,
            "Client",
            lambda **kw: REAL_CLIENT(transport=httpx.MockTransport(handler), **kw),
        )

    return serve


FILES = {
    "skills/foo/SKILL.md": "# Foo",
    "skills/mkn-constructor/SKILL.md": "# Constructor",
    "skills/mkn-constructor/references/init.md": "init",
}


def test_skills_install_installs(project, github, tmp_path):
    github(FILES)
    result = runner.invoke(app, ["skills", "install", "skills/foo"])
    assert result.exit_code == 0, (result.output, result.exception)
    assert project["install"] == [
        {
            "repo_url": template.DEFAULT_REPO,
            "repo_branch": "main",
            "template": "skills/foo",
            "private_repository": False,
        }
    ]
    assert (tmp_path / "foo/SKILL.md").read_text() == "# Foo"
    assert (tmp_path / "mkn-constructor/references/init.md").read_text() == "init"


@pytest.mark.parametrize("group", ["template", "skills"])
@pytest.mark.parametrize("answer", [{"status": 403}, {"files": {}}])
def test_missing_local_files_are_not_a_success(project, github, tmp_path, group, answer):
    github(**answer)
    result = runner.invoke(app, [group, "install", "skills/foo", "--json"])
    assert result.exit_code == 1
    assert '"status": "partial"' in result.output and '"cloud_provisioned": true' in result.output
    assert "success" not in result.output
    assert list(tmp_path.iterdir()) == []


def test_half_a_download_leaves_nothing_behind(project, github, tmp_path):
    github({"skills/foo/a.md": "a", "skills/foo/b.md": "b"}, broken=["skills/foo/b.md"])
    result = runner.invoke(app, ["template", "install", "skills/foo"])
    assert result.exit_code == 1
    assert "local files are missing" in result.output
    assert list(tmp_path.iterdir()) == []


def test_push_goes_on_without_the_constructor_and_retries_it_next_time(project, github, tmp_path):
    github(status=403)
    (tmp_path / "mine").mkdir()
    (tmp_path / "mine/SKILL.md").write_text("mine")
    result = runner.invoke(app, ["skills", "push", "mine"])
    assert result.exit_code == 0, result.exception
    assert project["files"] == {"SKILL.md"}
    assert not (tmp_path / "mkn-constructor").exists()

    github(FILES)
    assert runner.invoke(app, ["skills", "push", "mine"]).exit_code == 0
    assert (tmp_path / "mkn-constructor/SKILL.md").exists()


def test_an_empty_constructor_folder_is_filled(project, github, tmp_path):
    github(FILES)
    (tmp_path / "mkn-constructor").mkdir()
    assert runner.invoke(app, ["skills", "constructor"]).exit_code == 0
    assert (tmp_path / "mkn-constructor/SKILL.md").exists()


def test_constructor_command_fails_when_it_cannot_download(project, github):
    github(status=403)
    result = runner.invoke(app, ["skills", "constructor"])
    assert result.exit_code == 1 and isinstance(result.exception, SystemExit)


def test_push_leaves_local_files_out(project, github, tmp_path):
    mine = tmp_path / "mine"
    for name in (
        "SKILL.md",
        "workflows/a.yml",
        ".env",
        ".env.local",
        "workflows/.env",
        ".git/config",
        "vendor/.git",
        ".env.example",
        ".gitignore",
        "environment.yml",
    ):
        path = mine / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")
    result = runner.invoke(app, ["template", "push", "mine"])
    assert result.exit_code == 0, result.exception
    assert project["files"] == {
        "SKILL.md",
        "workflows/a.yml",
        ".env.example",
        ".gitignore",
        "environment.yml",
    }
