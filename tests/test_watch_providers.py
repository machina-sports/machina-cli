import json

import pytest

from scripts import watch_providers as watch


def test_idle_live_retry_duplicate_and_new_event(tmp_path, monkeypatch):
    candidates = []
    target = {
        "league": "gleague",
        "sport": "gleague",
        "event_id": "42",
        "provider_namespace": "sports-skills/gleague-stats",
    }

    def fetch(*_):
        return {
            "cases": candidates,
            "coverage": [{"league": "gleague", "registered": True}],
            "issues": [],
        }

    monkeypatch.setattr(watch, "fetch", fetch)

    def run():
        return watch.poll(tmp_path, tmp_path, tmp_path)

    assert run()["new"] == 0
    candidates.append({"source": {"target": target}})
    monkeypatch.setattr(watch, "replay", lambda *_: [])
    with pytest.raises(ValueError, match="Incomplete"):
        run()
    assert not (tmp_path / "verified.json").exists()
    assert json.loads((tmp_path / "latest.json").read_text())["status"] == "failed"

    def success(root, env, out, batch):
        out.mkdir()
        return [{"event": "urn:game", "status": "in_progress", "league": "gleague"}]

    monkeypatch.setattr(watch, "replay", success)
    assert run()["new"] == 1
    assert run()["new"] == 0
    target["event_id"] = "43"
    assert run()["new"] == 1
    assert len(json.loads((tmp_path / "verified.json").read_text())) == 2
