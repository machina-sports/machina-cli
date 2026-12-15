import pytest

from scripts import verify_github as gate

SHA = "1" * 40
BASE = "2" * 40


@pytest.mark.parametrize("problem", ["dirty", "wrong", "draft", "closed", "fork", "behind"])
def test_preconditions_fail_closed(tmp_path, monkeypatch, problem):
    path = tmp_path / "sports-skills"
    pr = {
        "state": "closed" if problem == "closed" else "open",
        "draft": problem == "draft",
        "head": {
            "sha": SHA,
            "repo": {
                "full_name": "fork/repo" if problem == "fork" else "machina-sports/sports-skills"
            },
        },
        "base": {"sha": BASE},
    }

    def git(path, *args):
        if args[0] == "status":
            return "M file" if problem == "dirty" else ""
        if args[0] == "rev-parse":
            return BASE if problem == "wrong" else SHA
        return SHA if problem == "behind" else BASE

    monkeypatch.setattr(gate, "git", git)
    with pytest.raises(ValueError):
        gate.check(path, SHA, pr)


@pytest.mark.parametrize(
    "problem,expected",
    [("", "success"), ("failed", "failure"), ("moved", "error"), ("dirty", "error")],
)
def test_only_fresh_success_is_green(monkeypatch, tmp_path, problem, expected):
    calls = []

    def check(*args):
        if calls and problem == "dirty":
            raise ValueError("changed")
        return SHA if calls and problem == "moved" else BASE

    def api(url, *args):
        if args:
            calls.append(args)

    monkeypatch.setattr(gate, "check", check)
    monkeypatch.setattr(gate, "api", api)
    monkeypatch.setattr(
        gate, "verify", lambda *_: {"passed": problem != "failed", "commit": SHA, "dirty": False}
    )
    assert gate.run(tmp_path / "sports-skills", 1, SHA, None) == (expected == "success")
    assert len(calls) == 2
    assert "state=pending" in calls[0]
    assert "state=" + expected in calls[-1]
    assert "context=machina/local-verify-sdlc" in calls[-1]
