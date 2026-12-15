"""Mechanical controls for guidance experiments. Does not invoke a coding model."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# Only the named reminder changes. Keep all safety and review instructions.
CASES = {
    "machina-cli": ("CLAUDE.md", "- Standard Output:"),
    "machina-factory": ("AGENTS.md", "turbo typecheck  "),
    "machina-sports-intelligence": ("CLAUDE.md", "Until the talks on 1 Dec"),
}


def check(name, source, work):
    if name == "machina-factory":
        # Exercise the production renderer with a deliberately invalid prop.
        web = work / "apps/web"
        (web / "node_modules").symlink_to(source / "apps/web/node_modules")
        card = Path("app/factory/[jobId]/_components/shell-report-card.tsx")
        original = (web / card).read_text()
        cmd = [
            "node_modules/.bin/tsc",
            "--noEmit",
            "--skipLibCheck",
            "--jsx",
            "react-jsx",
            "--module",
            "esnext",
            "--moduleResolution",
            "bundler",
            "--target",
            "es2022",
            "--strict",
            str(card),
        ]
        subprocess.run(cmd, cwd=web, check=True, timeout=90)
        (web / card).write_text(original.replace("p.children", "p.invalidChild", 1))
        bad = subprocess.run(cmd, cwd=web, text=True, capture_output=True, check=False, timeout=90)
        return bad.returncode != 0 and "invalidChild" in bad.stdout and "TS2339" in bad.stdout
    args = (
        ["-m", "pytest", "-q", "tests/test_agent_contract.py"]
        if name == "machina-cli"
        else ["-m", "unittest", "test_check_lines_job.ArchivePayoffTests", "test_replay_director"]
    )
    subprocess.run(
        [sys.executable, *args],
        cwd=work,
        stdin=subprocess.DEVNULL,
        env={**os.environ, "HOME": str(work), "PYTHONPATH": str(work / "src")},
        check=True,
        timeout=90,
    )
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--only", choices=CASES)
    options = parser.parse_args()
    for name in [options.only] if options.only else CASES:
        filename, marker = CASES[name]
        repo = Path(__file__).resolve().parents[2] / name
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
        for trial in range(1, 6):
            for enabled in [True, False] if trial % 2 else [False, True]:
                with tempfile.TemporaryDirectory() as temp:
                    work = Path(temp)
                    archive = subprocess.check_output(["git", "archive", commit], cwd=repo)
                    subprocess.run(["tar", "-xf", "-"], input=archive, cwd=work, check=True)
                    doc = work / filename
                    lines = doc.read_text().splitlines(keepends=True)
                    (index,) = [i for i, line in enumerate(lines) if line.startswith(marker)]
                    if not enabled:
                        if name == "machina-cli":
                            lines[index] = lines[index].replace(
                                "Always output structured JSON when `--json` flag is provided. ", ""
                            )
                        elif name == "machina-sports-intelligence":
                            del lines[index : index + 2]
                        else:
                            del lines[index]
                        if "".join(lines) == doc.read_text():
                            raise ValueError(f"Guidance changed in {name}")
                        doc.write_text("".join(lines))
                    start = time.monotonic()
                    try:
                        passed = check(name, repo, work)
                    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                        passed = False
                    row = {
                        "repo": name,
                        "commit": commit,
                        "trial": trial,
                        "guidance": enabled,
                        "passed": passed,
                        "seconds": round(time.monotonic() - start, 3),
                    }
                    with options.report.open("a") as report:
                        print(json.dumps(row), file=report)
                    if not passed:
                        raise SystemExit(f"Control failed: {row}")


if __name__ == "__main__":
    main()
