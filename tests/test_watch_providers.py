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


def test_isolate_and_recover_failed_event(tmp_path, monkeypatch):
    cases = [
        {
            "source": {
                "target": {
                    "sport": "tennis",
                    "league": "atp",
                    "provider_namespace": "sports-skills/test",
                    "event_id": key,
                }
            }
        }
        for key in ("a", "b")
    ]

    def fetch(*_):
        return {"cases": cases, "coverage": [{"registered": True, "league": "atp"}], "issues": []}

    broken = True

    def replay(root, env, out, batch):
        out.mkdir()
        values = json.loads(batch.read_text())
        if broken and cases[1] in values:
            (out / "steps.log").write_text("projection failed")
            raise ValueError("Unstable replay")
        return [{"league": "atp", "status": "in_progress", "event": "urn:test"} for c in values]

    monkeypatch.setattr(watch, "fetch", fetch)
    monkeypatch.setattr(watch, "replay", replay)
    first = watch.poll(tmp_path, tmp_path, tmp_path)
    assert first["new"] == 1 and first["status"] == "partial"
    assert first["issues"][0]["category"] == "projection"
    assert list(tmp_path.glob("*/failed*/steps.log"))
    assert len(json.loads((tmp_path / "verified.json").read_text())) == 1
    broken = False
    second = watch.poll(tmp_path, tmp_path, tmp_path)
    assert second["status"] == "ok" and second["new"] == 1
    assert watch.poll(tmp_path, tmp_path, tmp_path)["new"] == 0


@pytest.mark.parametrize("build,limit", [(True, 1), (False, 7)])
def test_bound_failures_and_keep_ledger_clean(tmp_path, monkeypatch, build, limit):
    cases = [
        {
            "source": {
                "target": {
                    "sport": "tennis",
                    "league": "atp",
                    "provider_namespace": "sports-skills/test",
                    "event_id": str(i),
                }
            }
        }
        for i in range(16)
    ]

    def fetch(*_):
        return {"cases": cases, "coverage": [{"registered": True, "league": "atp"}], "issues": []}

    def fail(*_):
        if build:
            raise watch.subprocess.CalledProcessError(1, ["npm", "run", "build"])
        raise ValueError("Unstable replay")

    monkeypatch.setattr(watch, "fetch", fetch)
    monkeypatch.setattr(watch, "replay", fail)
    with pytest.raises((ValueError, watch.subprocess.CalledProcessError)):
        watch.poll(tmp_path, tmp_path, tmp_path)
    assert len(list(tmp_path.glob("*/failed*/diagnosis.json"))) == limit
    assert not (tmp_path / "verified.json").exists()
    status = json.loads((tmp_path / "latest.json").read_text())
    assert status["new"] == 0 and status["status"] == "failed"
    assert status["issues"][0]["category"] == ("build" if build else "deferred")
