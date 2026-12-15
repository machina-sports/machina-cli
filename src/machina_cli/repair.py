"""Offline repair of derived artifacts. Never execute commands from an incident."""

import json
import os
import subprocess
import sys
from copy import deepcopy
from datetime import datetime


def encode(value):
    return json.dumps(value, allow_nan=False, sort_keys=True)


def rehearsal(row):
    doc = row["document"]
    event = doc["machina_sports_schema"]["event_view"]["event_id"]
    recording = {
        "event_id": event,
        "clip_id": "synthetic-" + doc["event_id"],
        "duration_ms": 9000,
        "anchors": [{"elapsed_ms": 0, "video_ms": 250}, {"elapsed_ms": 8000, "video_ms": 8250}],
        "actions": [{"action_id": "mark", "elapsed_ms": 3500}],
    }
    source = row["source"]
    if "live" in doc:
        recording["actions"][0]["observed_at"] = doc["live"]["observed_at"]
    observed = {
        "mapping": source.get("comparison", {}),
        "provider": {} if "live" in doc else source["scoreboard"]["events"][0],
        "answer": "Final, 99–99." if "live" in doc else "Cancelled.",
        "bridge": {"league": "wrong"},
        "ios": {"entrants": []},
        "timeline": {
            "event_id": event,
            "clip_id": recording["clip_id"],
            "video_ms": {"mark": 3500},
        },
    }
    return {"source": source, "recording": recording, "observed": observed}


def verify_projection(doc, answer, card, ios):
    view = doc["machina_sports_schema"]["event_view"]
    ref = card["machina_event"]
    entrants = view.get("players") or view["participants"]
    expected = [
        {"id": p["id"], "name": p["name"], "role": p.get("role", "individual")} for p in entrants
    ]
    names = [p["name"] for p in entrants]
    if view.get("players"):
        field = ", ".join(names)
    else:
        teams = {p["role"]: p["name"] for p in entrants}
        field = f"{teams['away']} at {teams['home']}"
    label = f"{view['competition']['name']} ({view['sport']})"
    schedule = f"{label} — {field}. Scheduled for {doc['start_time']}."
    live = doc.get("live")
    if live:
        prefix = "P" if live["metric"] == "position" else ""
        facts = [
            p["name"]
            if live["metric"] == "stage"
            else f"{p['name']} {prefix}{live['values'][p['id']]}"
            for p in entrants
        ]
        schedule = f"{label} — {', '.join(facts)}. Live at {live['observed_at']} · {live['stage']}."
    if (
        card != ios
        or card.get("live") != live
        or card["entrants"] != expected
        or card["league"] != doc["league"]
        or card["sport"] != doc["sport_key"]
        or card["start"] != doc["start_time"]
        or ref["event_id"] != view["event_id"]
        or ref["provider_id"] != doc["event_id"]
        or ref["provider_namespace"] != doc["provider_namespace"]
        or ref["rights"] != doc["machina_sports_schema"]["rights"]
        or ref["observed_at"] != doc["machina_sports_schema"]["provenance"]["observed_at"]
        or card["status"] != view["status"]
        or answer != schedule
    ):
        raise ValueError("Schedule projection disagrees with verified source")


def check_previous(observed, card):
    """A delayed snapshot must never roll back newer facts or a final."""
    ref = card["machina_event"]
    for key in ("bridge", "ios"):
        old = observed.get(key, {})
        previous = old.get("machina_event", {})
        if "live" in old and not previous:
            raise ValueError("Live card lacks its event reference")
        if old.get("status") not in (None, "in_progress", "not_started"):
            raise ValueError("Cannot overwrite a terminal or unknown phase")
        if previous:
            if any(
                previous.get(k) != ref.get(k)
                for k in ("event_id", "provider_namespace", "provider_id")
            ):
                raise ValueError("Cannot overwrite another event")
            if "live" in old and (
                old["live"]["observed_at"] != previous["observed_at"]
                or old["live"]["event_id"] != previous["event_id"]
            ):
                raise ValueError("Conflicting previous observation")
            if datetime.fromisoformat(
                previous["observed_at"].replace("Z", "+00:00")
            ) > datetime.fromisoformat(ref["observed_at"].replace("Z", "+00:00")):
                raise ValueError("Cannot roll back a newer observation")


def replay(root, env_root, out, incidents, live_matrix=False, providers=False, sources=None):
    out.mkdir(parents=True, mode=0o700)

    def write(name, value):
        (out / name).write_text(json.dumps(value, allow_nan=False, indent=2) + "\n")

    def run(repo, *args, payload=None):
        cwd = root / repo
        env = os.environ.copy()
        if args[0] == "python":
            interpreter = (env_root.resolve() / repo if env_root else cwd / ".venv") / "bin/python"
            args = (str(interpreter) if interpreter.exists() else sys.executable, *args[1:])
            env["PYTHONPATH"] = str(cwd / "src")
        with (out / "steps.log").open("a") as log:
            print(repo, *args, file=log, flush=True)
            result = subprocess.run(
                args,
                cwd=cwd,
                text=True,
                env=env,
                check=True,
                timeout=600,
                input=encode(payload) if payload is not None else "",
                stdout=subprocess.PIPE if payload is not None else log,
                stderr=log,
            )
        if payload is not None:
            return json.loads(result.stdout)

    skills = "sports-skills"
    command = ("python", "-m", "scripts.repair_event")
    if providers:
        extra = json.loads(sources.read_text()) if sources else []
        if not isinstance(extra, list):
            raise ValueError("Expected a list of source objects")
        report = run(skills, "python", "-m", "scripts.provider_sweep", "--sources", payload=extra)
        cases = report.pop("cases")
        write("providers.json", report)
        if not cases:
            raise ValueError("No live observations accepted. See providers.json")
    elif incidents:
        cases = json.loads(incidents.read_text())
        if not isinstance(cases, list) or not cases:
            raise ValueError("Expected a nonempty list of incidents")
    else:
        cases = [
            rehearsal(row)
            for row in run(
                skills, *command, "--live-matrix" if live_matrix else "--matrix", payload=[]
            )
        ]
    for case in cases:
        if (
            not isinstance(case, dict)
            or not isinstance(case.get("observed"), dict)
            or not isinstance(case.get("source"), dict)
        ):
            raise TypeError("Expected source and observed objects")
        if "timeline" in case["observed"] and not case.get("recording"):
            raise ValueError("A timeline needs independent recording anchors")
    write("before.json", cases)
    engine, bridge, ios = "sportsclaw", "sportsclaw-machina", "sportsclaw-ios"
    for repo in (engine, bridge):
        run(repo, "npm", "run", "build")
    binary = str(out / "check-preview")
    run(
        ios,
        "swiftc",
        "SportsClaw/API/MachinaEvent.swift",
        "scripts/preview/main.swift",
        "-o",
        binary,
    )

    def project(batch):
        rows = run(skills, *command, payload=[c["source"] for c in batch])
        docs = [row["document"] for row in rows]

        def render(repo, module, fn, values):
            code = f"""import {{ {fn} }} from './dist/{module}.js';
            import {{readFileSync}} from 'node:fs';
            console.log(JSON.stringify(JSON.parse(readFileSync(0,'utf8')).map({fn})));"""
            return run(repo, "node", "--input-type=module", "-e", code, payload=values)

        seen = {}
        for doc in docs:
            if "live" in doc:
                live = doc["live"]
                key = (
                    live["event_id"],
                    datetime.fromisoformat(live["observed_at"].replace("Z", "+00:00")),
                )
                if seen.setdefault(key, doc) != doc:
                    raise ValueError("Conflicting captures of one live event")
        answers = render(engine, "schema/machina-sports", "scheduleAnswer", docs)
        cards = render(bridge, "app-feed", "eventPreview", docs)
        decoded = run(ios, binary, payload=cards)
        videos = []
        for c, card in zip(batch, cards, strict=True):
            recording = c.get("recording")
            videos.append(
                {
                    "event_id": card["machina_event"]["event_id"],
                    "capture": recording,
                    "live": card.get("live"),
                }
                if recording is not None
                else None
            )
        times = run("machina-sports-intelligence", "python", "align_event.py", payload=videos)
        repaired = deepcopy(batch)
        for c, row, answer, card, preview, timeline in zip(
            repaired, rows, answers, cards, decoded, times, strict=True
        ):
            verify_projection(row["document"], answer, card, preview)
            if "live" in card:
                check_previous(c["observed"], card)
                if timeline is not None and timeline.get("live") != card["live"]:
                    raise ValueError("Live timeline mismatch")
            result = {
                "mapping": row["mapping"],
                "provider": row["provider"],
                "answer": answer,
                "bridge": card,
                "ios": preview,
            }
            if timeline is not None:
                result["timeline"] = timeline
            if c["observed"].keys() - result.keys():
                raise ValueError("Unrecognized observed field")
            c["observed"] = result
        return repaired

    after = project(cases)
    if encode(project(after)) != encode(after):
        raise ValueError("Unstable replay")
    report = []
    for old, new in zip(cases, after, strict=True):
        values = new["observed"]
        card = values["bridge"]
        changes = [k for k in values if encode(values[k]) != encode(old["observed"].get(k))]
        if (
            not incidents
            and not providers
            and (len(changes) != 6 or values["timeline"]["video_ms"] != {"mark": 3750})
        ):
            raise ValueError("Rehearsal missed an injected fault")
        report.append(
            {
                "provider": card["machina_event"]["provider_namespace"],
                "sport": card["sport"],
                "status": card["status"],
                "observed_at": card["machina_event"]["observed_at"],
                "league": card["league"],
                "event": card["machina_event"]["event_id"],
                "changes": changes,
                "video": "aligned" if "timeline" in values else "unavailable",
            }
        )
    write("after.json", after)
    write(
        "report.json",
        {
            "mode": "providers" if providers else "capture" if incidents else "synthetic",
            "second_pass_changes": 0,
            "cases": report,
        },
    )
    return report
