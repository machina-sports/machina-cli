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


def diagnose(reason):
    text = reason.lower()
    if any(word in text for word in ("stale", "future", "old listing")):
        return "freshness", "wait for a fresh observation"
    if any(word in text for word in ("conflict", "identity", "wrong", "ambiguous")):
        return "integrity", "hold until identities and facts agree"
    if any(
        word in text for word in ("timeout", "timed out", "offline", "429", "503", "connection")
    ):
        return "availability", "retry next poll"
    if any(word in text for word in ("score", "field", "phase", "format")):
        return "format", "hold unsupported input for review"
    return "unknown", "inspect provider response"


def verify_batch(root, env_root, state, started, cases, verified, status):
    # Cap rebuilds when a downstream change breaks every event.
    pending = [cases]
    last_error = None
    for attempt in range(7):
        if not pending:
            break
        group = pending.pop(0)
        run = started if not attempt else f"{started}-{attempt}"
        with tempfile.TemporaryDirectory(dir=state) as tmp:
            batch = Path(tmp) / "batch.json"
            save(batch, group)
            out = Path(tmp) / "evidence"
            try:
                rows = replay(root, env_root, out, batch)
                if len(rows) != len(group) or any(
                    row["status"] != "in_progress"
                    or row["league"] != case["source"]["target"]["league"]
                    for case, row in zip(group, rows, strict=True)
                ):
                    raise ValueError("Incomplete verification")
            except (ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
                last_error = exc
                out.mkdir(exist_ok=True)
                (out / "check-preview").unlink(missing_ok=True)
                batch.rename(out / "batch.json")
                failed = state / started / f"failed-{attempt}"
                failed.parent.mkdir(exist_ok=True)
                out.rename(failed)
                command = getattr(exc, "cmd", [])
                build = command and command[0] in ("npm", "swiftc")
                split = (
                    len(group) > 1 and not build and not isinstance(exc, subprocess.TimeoutExpired)
                )
                problem = {
                    "category": "build" if build else "projection",
                    "reason": str(exc)[:300],
                    "evidence": str(failed.relative_to(state)),
                    "count": len(group),
                    "action": "split batch" if split else "retain evidence and retry next poll",
                }
                save(failed / "diagnosis.json", problem)
                if split:
                    middle = len(group) // 2
                    pending.extend((group[:middle], group[middle:]))
                    status["recoveries"].append(problem)
                    continue
                status["issues"].append(problem)
                if build or isinstance(exc, subprocess.TimeoutExpired):
                    break
                continue
            (out / "check-preview").unlink(missing_ok=True)
            out.rename(state / run)
        for case, row in zip(group, rows, strict=True):
            verified[identity(case)] = {"run": run, "event": row["event"], "league": row["league"]}
        save(state / "verified.json", verified)
        status["new"] += len(group)
    if pending:
        status["issues"].append(
            {"category": "deferred", "count": sum(map(len, pending)), "action": "retry next poll"}
        )
    if last_error and not status["new"]:
        raise last_error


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
            for issue in report["issues"]:
                issue["category"], issue["action"] = diagnose(issue["reason"])
            status.update(
                report,
                accepted=len(cases),
                new=0,
                recoveries=[
                    {"event": identity(case), **case["recovery"]}
                    for case in cases
                    if case.get("recovery")
                ],
            )
            if fresh:
                verify_batch(root, env_root, state, started, fresh, verified, status)
            status["verified_leagues"] = sorted({row["league"] for row in verified.values()})
            status["status"] = "partial" if report["issues"] else "ok"
        except Exception as exc:
            status.update(status="failed", error=str(exc)[:300])
            if not status.get("issues"):
                status["issues"] = [
                    {"category": "poll", "action": "check sweep and retry next poll"}
                ]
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
