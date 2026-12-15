import json

import pytest
from typer.testing import CliRunner

from machina_cli.commands.verify import check_card
from machina_cli.main import app


def test_provider_comparison_rejects_drift():
    teams = [
        {"homeAway": side, "team": {"displayName": name}, "score": score}
        for side, name, score in [("home", "A", "12"), ("away", "B", "11")]
    ]
    header = {
        "id": "1",
        "competitions": [
            {
                "competitors": teams,
                "date": "2026-03-01T20:00Z",
                "status": {"type": {"state": "post"}},
            }
        ],
    }
    card = {
        "event_id": "1",
        "phase": "final",
        "start_time": "2026-03-01T20:00:00.000Z",
        "home": {"name": "A", "score": 12},
        "away": {"name": "B", "score": 11},
    }
    check_card(header, card)
    for change in [
        {"event_id": "2"},
        {"start_time": "2026-03-01T20:01Z"},
        {"home": {"name": "B", "score": 12}},
        {"away": {"name": "B", "score": 12}},
    ]:
        with pytest.raises(ValueError):
            check_card(header, card | change)


def test_missing_checkout_leaves_failure_receipt(tmp_path):
    out = tmp_path / "proof"
    args = ["verify", "journey", "live-sports", "--root", str(tmp_path), "--output", str(out)]
    runner = CliRunner()
    assert runner.invoke(app, args).exit_code == 1
    receipt = json.loads((out / "report.json").read_text())
    assert not receipt["passed"] and not receipt["steps"][0]["passed"]
    assert runner.invoke(app, args).exit_code == 2


@pytest.mark.parametrize("state,expected", [("pre", "upcoming"), ("in", "live"), ("post", "final")])
@pytest.mark.parametrize("phase", ["upcoming", "live", "final"])
@pytest.mark.parametrize("reverse", [False, True])
def test_phase_and_scores_follow_provider_not_card(state, expected, phase, reverse):
    teams = [
        {"homeAway": side, "team": {"displayName": name}, "score": score}
        for side, name, score in [("home", "A", "1"), ("away", "B", "0")]
    ]
    when = "2026-03-01T20:00Z"
    match = {
        "competitors": teams[::-1] if reverse else teams,
        "date": when,
        "status": {"type": {"state": state}},
    }
    header = {"id": "1", "competitions": [match]}
    card = {
        "event_id": "1",
        "phase": phase,
        "start_time": when,
        "home": {"name": "A", "score": None if phase == "upcoming" else 1},
        "away": {"name": "B", "score": None if phase == "upcoming" else 0},
    }
    if phase != expected:
        with pytest.raises(ValueError, match="phase"):
            check_card(header, card)
    else:
        check_card(header, card)
        if phase != "upcoming":
            card["away"]["score"] = False
            with pytest.raises(ValueError):
                check_card(header, card)


def test_repair_requires_anchors_and_fresh_output(tmp_path):
    path = tmp_path / "cases.json"
    path.write_text(json.dumps([{"source": {}, "observed": {"timeline": {}}}]))
    args = ["verify", "repair", "--incidents", str(path), "--output", str(tmp_path / "new")]
    runner = CliRunner()
    assert runner.invoke(app, [*args, "--matrix"]).exit_code == 2
    result = runner.invoke(app, args)
    assert result.exit_code == 2 and "anchors" in result.output
    assert not (tmp_path / "new" / "after.json").exists()
    assert runner.invoke(app, args).exit_code == 2


@pytest.mark.parametrize("changes", [[], ["answer"]])
def test_repair_check_exit(monkeypatch, tmp_path, changes):
    monkeypatch.setattr("machina_cli.repair.replay", lambda *_: [{"changes": changes}])
    result = CliRunner().invoke(
        app, ["verify", "repair", "--matrix", "--check", "--output", str(tmp_path / "new")]
    )
    assert result.exit_code == int(bool(changes))


@pytest.mark.parametrize("surface", ["bridge", "ios"])
def test_live_repair_cannot_roll_back(surface):
    from machina_cli.repair import check_previous

    ref = {"event_id": "game", "observed_at": "2026-12-15T18:00:00Z"}
    card = {"status": "in_progress", "machina_event": ref}
    check_previous({surface: card}, card)
    for old in [
        {**card, "status": "closed"},
        {"machina_event": {**ref, "event_id": "other"}},
        {"machina_event": {**ref, "observed_at": "2026-12-15T13:00:01-05:00"}},
    ]:
        with pytest.raises(ValueError):
            check_previous({surface: old}, card)


def test_provider_sweep_is_exclusive_and_records_empty_results(tmp_path, monkeypatch):
    runner = CliRunner()
    out = tmp_path / "sweep"
    args = ["verify", "repair", "--providers", "--output", str(out)]
    for option in ("--matrix", "--live-matrix", "--check"):
        assert runner.invoke(app, [*args, option]).exit_code == 2
    import subprocess

    def no_games(cmd, **kwargs):
        assert cmd[-2:] == ("scripts.provider_sweep", "--sources")
        return subprocess.CompletedProcess(
            cmd, 0, stdout=json.dumps({"cases": [], "issues": [{"feed": "nba"}]})
        )

    monkeypatch.setattr("machina_cli.repair.subprocess.run", no_games)
    result = runner.invoke(app, args)
    assert result.exit_code == 2 and "No live observations" in result.output
    assert json.loads((out / "providers.json").read_text())["issues"] == [{"feed": "nba"}]
    assert not (out / "after.json").exists()
