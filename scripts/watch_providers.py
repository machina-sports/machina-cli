"""Run one idempotent provider verification poll from a trusted workspace."""

import argparse
import fcntl
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from machina_cli.repair import replay


def save(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")
    temp.replace(path)


def fetch(root, env_root, sources):
    cwd = root / "sports-skills"
    python = env_root / "sports-skills/bin/python"
    payload = sources.read_text() if sources and sources.is_file() else "[]"
    result = subprocess.run(
        [str(python), "-m", "scripts.provider_sweep", "--sources"],
        cwd=cwd,
        env={**os.environ, "PYTHONPATH": str(cwd / "src")},
        input=payload,
        capture_output=True,
        text=True,
        check=True,
        timeout=360,
    )
    return json.loads(result.stdout)


def identity(case):
    target = case["source"]["target"]
    return json.dumps([target[k] for k in ("provider_namespace", "sport", "league", "event_id")])


def poll(root, env_root, state, sources=None):
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (state / "lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        ledger = state / "verified.json"
        verified = json.loads(ledger.read_text()) if ledger.exists() else {}
        started = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        status = {"started": started, "status": "polling"}
        save(state / "latest.json", status)
        try:
            report = fetch(root, env_root, sources)
            registered = {row["league"] for row in report["coverage"] if row.get("registered")}
            cases = report.pop("cases")
            fresh = [
                case
                for case in cases
                if case["source"]["target"]["league"] in registered
                and identity(case) not in verified
            ]
            status.update(report, accepted=len(cases), new=len(fresh))
            if fresh:
                with tempfile.TemporaryDirectory(dir=state) as tmp:
                    batch = Path(tmp) / "batch.json"
                    save(batch, fresh)
                    out = Path(tmp) / "evidence"
                    rows = replay(root, env_root, out, batch)
                    if len(rows) != len(fresh) or any(
                        row["status"] != "in_progress" for row in rows
                    ):
                        raise ValueError("Incomplete verification")
                    # Retain JSON and the command log, not a Swift binary per poll.
                    (out / "check-preview").unlink(missing_ok=True)
                    out.rename(state / started)
                for case, row in zip(fresh, rows, strict=True):
                    verified[identity(case)] = {
                        "run": started,
                        "event": row["event"],
                        "league": row["league"],
                    }
                save(ledger, verified)
            status["verified_leagues"] = sorted({row["league"] for row in verified.values()})
            status["status"] = "partial" if report["issues"] else "ok"
        except Exception as exc:
            status.update(status="failed", error=str(exc)[:300])
            raise
        finally:
            save(state / "latest.json", status)
    return status


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--env-root", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--sources", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    result = poll(args.root.resolve(), args.env_root.resolve(), args.state.resolve(), args.sources)
    sys.stdout.write(f"{result['status']}: {result['new']} newly verified observations\n")
