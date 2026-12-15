"""Run local gates in trusted sibling checkouts. See scripts/verification.md."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

REPOS = [
    "machina-cli",
    "machina-factory-customer",
    "machina-organization-api",
    "sports-skills",
    "sportsclaw",
    "sportsclaw-machina",
    "sportsclaw-ios",
    "machina-core-api",
    "machina-templates",
    "machina-client-api",
    "machina-sports-intelligence",
    "machina-factory",
    "machina-studio",
]
CONTRACTS = [
    [
        "machina-templates/tests/sports/nba-synthetic-envelope.json",
        "sportsclaw/test/fixtures/machina-sports-schema/nba-synthetic-envelope.json",
        "sportsclaw-machina/test/fixtures/nba-synthetic-envelope.json",
        "machina-sports-intelligence/testdata/nba-synthetic-envelope.json",
    ],
    [
        "machina-templates/tests/sports/nba-feed-game.json",
        "sports-skills/tests/fixtures/nba-feed-game.json",
        "sportsclaw-machina/test/fixtures/nba-feed-game.json",
        "sportsclaw-ios/SportsClawTests/Fixtures/nba-feed-game.json",
        "machina-sports-intelligence/testdata/nba-feed-game.json",
    ],
    [
        "sports-skills/tests/fixtures/kalshi-turn-v1.json",
        "sportsclaw/test/fixtures/kalshi-turn-v1.json",
        "sportsclaw-machina/test/fixtures/kalshi-turn-v1.json",
    ],
    [
        "sports-skills/tests/fixtures/ucl_market_links/kalshi-canonical.json",
        "sportsclaw/test/fixtures/machina-sports-schema/kalshi-canonical.json",
    ],
    [
        "sports-skills/tests/fixtures/golf-market.json",
        "sportsclaw/test/fixtures/machina-sports-schema/golf-market.json",
    ],
    [
        "machina-client-api/tests/fixtures/follow-list-v1.json",
        "sportsclaw-machina/test/fixtures/follow-list-v1.json",
        "sportsclaw-ios/scripts/follows/fixtures/follow-list-v1.json",
    ],
    [
        "machina-templates/connectors/sociavault/test-credentials.yml",
        "machina-client-api/tests/fixtures/sociavault-credentials.yml",
    ],
    *[
        [f"machina-factory/packages/shared/{a}", f"sportsclaw/{b}"]
        for a, b in [
            ("lib/build-brief.ts", "src/build-brief.ts"),
            ("fixtures/build-brief.valid.json", "fixtures/build-brief.valid.json"),
            ("fixtures/build-brief.invalid.json", "fixtures/build-brief.invalid.json"),
        ]
    ],
]
# Use POSIX ERE syntax for BSD and GNU git grep. Keep patterns outside source counts.
SUPPRESSIONS = Path(__file__).with_name("suppression-patterns.txt")


def compare(root, paths):
    hashes = {
        p: hashlib.sha256((root / p).read_bytes()).hexdigest() if (root / p).is_file() else None
        for p in paths
    }
    return {
        "files": hashes,
        "passed": None not in hashes.values() and len(set(hashes.values())) == 1,
    }


def verify(path, env_root):
    start = time.monotonic()
    env = os.environ.copy()
    venv = env_root / path.name if env_root else path / ".venv"
    if (venv / "bin").is_dir():
        env["PATH"] = str(venv.resolve() / "bin") + os.pathsep + env["PATH"]
        env["VIRTUAL_ENV"] = str(venv.resolve())
    row = {"repo": path.name, "passed": False}
    try:

        def git(*args):
            return subprocess.check_output(["git", *args], cwd=path, text=True).strip()

        row["commit"] = git("rev-parse", "HEAD")
        row["dirty"] = bool(git("status", "--porcelain"))
        inventory = subprocess.run(
            [
                "git",
                "grep",
                "-I",
                "-E",
                "-c",
                "-f",
                str(SUPPRESSIONS),
                "--",
                "*.py",
                "*.ts",
                "*.tsx",
                "*.js",
                "*.jsx",
                "*.rs",
                "*.mjs",
                "*.cjs",
                "*.swift",
            ],
            cwd=path,
            text=True,
            stdout=subprocess.PIPE,
            check=False,
        )
        if inventory.returncode not in (0, 1):
            raise RuntimeError("Cannot inventory suppressions")
        row["suppression_lines"] = sum(
            int(line.rsplit(":", 1)[1]) for line in inventory.stdout.splitlines()
        )
        result = subprocess.run(
            ["./scripts/verify-sdlc"], cwd=path, env=env, stdin=subprocess.DEVNULL, check=False
        )
        row.update(exit_code=result.returncode, passed=result.returncode == 0)
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        row["error"] = str(error)
    row["seconds"] = round(time.monotonic() - start, 3)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--env-root", type=Path)
    parser.add_argument("--only", choices=REPOS, nargs="+")
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--task", required=True)
    parser.add_argument("--attempt", type=int, default=1)
    parser.add_argument("--cost-usd", type=float)
    parser.add_argument("--agent-seconds", type=float)
    parser.add_argument("--interventions", type=int)
    parser.add_argument("--regressions", type=int)
    args = parser.parse_args()
    if not re.fullmatch(r"[\w.-]+", args.task) or args.attempt < 1:
        parser.error("Use a short case ID and a positive attempt number")
    metrics = {
        k: vars(args)[k] for k in ("cost_usd", "agent_seconds", "interventions", "regressions")
    }
    if any(v is not None and not 0 <= v < float("inf") for v in metrics.values()):
        parser.error("Metrics must be finite and nonnegative")
    repos = args.only or REPOS
    checks = []
    for paths in CONTRACTS:
        selected = [p for p in paths if p.split("/")[0] in repos]
        if len(selected) >= 2:
            checks.append(compare(args.root, selected))
    rows = []
    for repo in repos:
        print(f"Checking {repo}", flush=True)
        row = verify(args.root / repo, args.env_root)
        print(json.dumps(row), flush=True)
        rows.append(row)
    passed = all(r["passed"] for r in rows + checks)
    with args.report.open("a", encoding="utf-8") as report:
        print(
            json.dumps(
                dict(
                    time=datetime.now(timezone.utc).isoformat(),
                    task=args.task,
                    attempt=args.attempt,
                    passed=passed,
                    checks=checks,
                    repos=rows,
                    **metrics,
                )
            ),
            file=report,
        )
    for check in checks:
        if not check["passed"]:
            print("Contract mismatch", check)
    return int(not passed)


if __name__ == "__main__":
    raise SystemExit(main())
