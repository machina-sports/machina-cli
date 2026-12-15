import json
import subprocess
import sys

import pytest

from scripts import verify_workspace as workspace


def test_shared_evidence_fails_closed(tmp_path):
    paths = ["one", "two"]
    assert not workspace.compare(tmp_path, paths)["passed"]
    for path in paths:
        (tmp_path / path).write_bytes(b"fixture")
    assert workspace.compare(tmp_path, paths)["passed"]
    (tmp_path / "two").write_bytes(b"changed")
    assert not workspace.compare(tmp_path, paths)["passed"]


@pytest.mark.parametrize("exit_code", [0, 4])
def test_local_case_receipt(tmp_path, monkeypatch, exit_code):
    repo = tmp_path / "machina-cli"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    gate = repo / "scripts/verify-sdlc"
    gate.parent.mkdir()
    gate.write_text(f"#!/bin/sh\nexit {exit_code}\n")
    gate.chmod(0o755)
    (gate.parent / "sample.py").write_text("x = 1  #" + " noqa\ny = 2  #" + " type: ignore\n")
    subprocess.run(["git", "add", "scripts"], cwd=repo, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "fixture",
        ],
        cwd=repo,
        check=True,
    )
    report = tmp_path / "report.jsonl"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "verify",
            "--root",
            str(tmp_path),
            "--report",
            str(report),
            "--task",
            "json-error",
            "--only",
            repo.name,
        ],
    )
    assert workspace.main() == int(exit_code != 0)
    result = json.loads(report.read_text())
    assert result["passed"] == (exit_code == 0)
    assert result["cost_usd"] is None
    assert result["repos"][0]["exit_code"] == exit_code
    assert result["repos"][0]["dirty"] is False
    assert result["repos"][0]["suppression_lines"] == 2


def test_ios_and_bridge_detect_drift_without_python_checkout(tmp_path, monkeypatch):
    repos = ["sportsclaw-ios", "sportsclaw-machina"]
    for repo in repos:
        for paths in workspace.CONTRACTS:
            for path in paths:
                if path.startswith(repo + "/"):
                    fixture = tmp_path / path
                    fixture.parent.mkdir(parents=True, exist_ok=True)
                    fixture.write_text(repo if path.endswith("follow-list-v1.json") else "same")
    report = tmp_path / "receipts.jsonl"
    monkeypatch.setattr(workspace, "verify", lambda *_: {"passed": True})
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "verify",
            "--root",
            str(tmp_path),
            "--only",
            *repos,
            "--report",
            str(report),
            "--task",
            "follows",
        ],
    )
    assert workspace.main() == 1
    checks = json.loads(report.read_text())["checks"]
    assert len(checks) == 2
    assert all(len(check["files"]) == 2 for check in checks)
    assert sorted(check["passed"] for check in checks) == [False, True]
