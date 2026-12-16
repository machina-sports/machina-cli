"""Local verification. This command has no paid transport."""

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import httpx

from . import discovery, staging
from .replay import audit, replay


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["discover", "replay", "canary", "reconcile", "stage"])
    parser.add_argument("--report", type=Path)
    parser.add_argument("--evidence", type=Path)
    parser.add_argument("--draft", type=Path)
    args = parser.parse_args()
    if (args.mode == "stage") != bool(args.draft):
        parser.error("only stage requires --draft")
    if args.mode != "stage" and (args.mode == "reconcile") != bool(args.evidence):
        parser.error("only reconcile requires --evidence")
    report = {
        "mode": args.mode,
        "started": datetime.now(timezone.utc).isoformat(),
        "paid": "not-run",
    }
    try:
        if args.mode == "stage":
            report.update(
                staging.preflight(
                    json.loads(args.draft.read_bytes()),
                    json.loads(args.evidence.read_bytes()) if args.evidence else None,
                )
            )
        elif args.mode == "canary":
            report.update(status="blocked", reason="no approved live payment transport")
        elif args.mode == "reconcile":
            report.update(audit(json.loads(args.evidence.read_bytes())))
            state = report["reconciliation"]["status"]
            report["status"] = (
                "passed" if state == "matched" else "blocked" if state == "pending" else "failed"
            )
        elif args.mode == "discover":
            report.update(discovery.inspect(discovery.fetch))
            report["status"] = "blocked" if report["blockers"] else "passed"
        else:
            result = replay()
            report.update(discovery.inspect(discovery.example().__getitem__), **result)
            report["reconciliation"] = report.pop("status")
            report["status"] = "passed"
    except discovery.Drift as exc:
        report.update(status="failed", reason=str(exc))
    except (
        OSError,
        ArithmeticError,
        ValueError,
        KeyError,
        IndexError,
        AttributeError,
        TypeError,
        httpx.HTTPError,
    ) as exc:
        report.update(status="failed", reason=type(exc).__name__)
    output = json.dumps(report, sort_keys=True)
    if args.report:
        args.report.write_text(output + "\n")
    print(output)
    return {"passed": 0, "ready_for_review": 0, "failed": 1, "blocked": 2}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
