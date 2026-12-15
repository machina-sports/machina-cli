"""Run trusted local checkouts and leave reviewable evidence even on failure."""

import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import typer

app = typer.Typer(help="Verify local integrations")


def check_card(header, card):
    """Compare the API response directly to ESPN, independently of normalization."""
    (match,) = header["competitions"]
    if header["id"] != card["event_id"] or len(match["competitors"]) != 2:
        raise ValueError("Event identity mismatch")
    if datetime.fromisoformat(match["date"].replace("Z", "+00:00")) != datetime.fromisoformat(
        card["start_time"].replace("Z", "+00:00")
    ):
        raise ValueError("Start time mismatch")
    phase = {"pre": "upcoming", "in": "live", "post": "final"}.get(match["status"]["type"]["state"])
    if phase is None or phase != card["phase"]:
        raise ValueError("Game phase mismatch")
    for side in ("home", "away"):
        (team,) = (t for t in match["competitors"] if t["homeAway"] == side)
        score = None if phase == "upcoming" else int(team["score"])
        actual = card[side]["score"]
        if (
            team["team"]["displayName"] != card[side]["name"]
            or type(actual) is not type(score)
            or score != actual
        ):
            raise ValueError(f"{side} name or score mismatch")


@app.command()
def journey(
    name: str,
    sport: str = typer.Option("nba"),
    root: Path = typer.Option(Path("."), help="Trusted directory containing sibling repositories"),
    env_root: Path | None = None,
    output: Path | None = None,
):
    """Run live-sports through the NBA prototype and a disposable iOS simulator."""
    if name != "live-sports" or sport != "nba":
        raise typer.BadParameter("Supported journey is live-sports --sport nba")
    root = root.resolve()
    if root.name == "machina-cli":
        root = root.parent
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = (output or root / "evidence" / stamp).resolve()
    if out.exists():
        raise typer.BadParameter("Use a fresh evidence directory")
    out.mkdir(mode=0o700, parents=True)
    typer.echo(f"Prototype evidence in {out}")
    steps = []

    def run(repo, *args):
        cwd = root / repo
        env = os.environ.copy()
        if args[0] == "python":
            venv = env_root.resolve() / repo if env_root else cwd / ".venv"
            interpreter = venv / "bin/python"
            args = (str(interpreter) if interpreter.exists() else sys.executable, *args[1:])
            env["PYTHONPATH"] = str(cwd / "src")
        step = {"repo": repo, "command": list(args), "passed": False}
        steps.append(step)
        typer.echo(f"Checking {repo}")
        start = time.monotonic()
        try:
            step["commit"] = subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=cwd, text=True
            ).strip()
            with (out / f"{len(steps)}-{repo}.log").open("w") as log:
                subprocess.run(
                    args,
                    cwd=cwd,
                    env=env,
                    check=True,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    timeout=600,
                )
            step["passed"] = True
        finally:
            step["seconds"] = round(time.monotonic() - start, 3)

    report = {"passed": False, "tier": "prototype", "steps": steps}
    try:
        run("sports-skills", "python", "-m", "scripts.capture_nba", str(out))
        run("machina-templates", "python", "-m", "tools.iptc.check_nba_capture", str(out))
        for repo, script in [("sportsclaw", "check-nba"), ("sportsclaw-machina", "replay-nba")]:
            run(repo, "npm", "run", "build")
            run(repo, "node", f"scripts/{script}.mjs", str(out))
        card = json.loads((out / "card.json").read_text())
        check_card(json.loads((out / "provider.json").read_text())["header"], card)
        run("sportsclaw-ios", "./scripts/verify-sdlc")
        run("sportsclaw-ios", "./scripts/capture-nba", str(out / "card.json"), str(out / "ios.png"))
        turn = json.loads((out / "turn.json").read_text())
        if not (out / "ios.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("Simulator screenshot missing")
        report.update(
            passed=True,
            event=turn["event"]["eventId"],
            provider_id=card["event_id"],
            answer=turn["answer"],
            production_allowed=False,
            verified=[
                "canonical serialization",
                "rights refusal",
                "scoreboard answer",
                "feed authorization",
                "provider ID, start, teams and scores",
                "simulator receipt",
            ],
            transport="loopback native scoreboard, simulated odds and headlines",
            markets=len(json.loads((out / "markets.json").read_text())["data"]),
        )
        typer.echo(turn["answer"])
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    finally:
        report["sha256"] = {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in out.iterdir() if p.is_file()
        }
        (out / "report.json").write_text(json.dumps(report, indent=2) + "\n")


@app.command()
def repair(
    output: Path = typer.Option(..., help="Fresh local evidence directory"),
    incidents: Path | None = typer.Option(None, exists=True, dir_okay=False),
    matrix: bool = False,
    live_matrix: bool = False,
    sources: Path | None = typer.Option(
        None,
        exists=True,
        dir_okay=False,
        help="Additional trusted non-ESPN source objects for --providers",
    ),
    providers: bool = typer.Option(False, help="Read public live scoreboards beyond ESPN"),
    root: Path = Path("."),
    env_root: Path | None = None,
    check: bool = False,
):
    """Replay trusted local captures or rehearse faults for every sports-skills competition."""
    from machina_cli.repair import replay

    if sources and not providers:
        raise typer.BadParameter("--sources requires --providers")
    if providers and check:
        raise typer.BadParameter("Use --check with --incidents after capture")
    if sum((matrix, live_matrix, providers, bool(incidents))) != 1 or output.exists():
        raise typer.BadParameter(
            "Choose --matrix, --live-matrix, --providers or --incidents and a fresh --output"
        )
    root = root.resolve()
    if root.name == "machina-cli":
        root = root.parent
    try:
        rows = replay(root, env_root, output.resolve(), incidents, live_matrix, providers, sources)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        typer.echo(f"Repair held. {exc}", err=True)
        raise typer.Exit(2) from exc
    if providers:
        coverage = json.loads((output / "providers.json").read_text())
        typer.echo(
            f"{len(rows)} live observations, {len(coverage['issues'])} provider issues. See providers.json."
        )
        return
    changed = sum(bool(row["changes"]) for row in rows)
    typer.echo(f"{changed} of {len(rows)} events changed. Evidence in {output}")
    if check and changed:
        raise typer.Exit(1)
