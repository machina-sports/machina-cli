"""Report a trusted operator's local gate under its own GitHub status context."""

import argparse
import json
import os
import re
import subprocess
from pathlib import Path

from scripts.verify_workspace import REPOS, verify


def api(url, *args):
    return json.loads(
        subprocess.check_output(["gh", "api", "--hostname", "github.com", url, *args])
    )


def git(path, *args):
    return subprocess.check_output(["git", *args], cwd=path, text=True).strip()


def check(path, sha, pr):
    if pr["state"] != "open" or pr["draft"] or pr["head"]["sha"] != sha:
        raise ValueError("Expected an open, ready PR at the reviewed commit")
    if (pr["head"]["repo"] or {}).get("full_name") != "machina-sports/" + path.name:
        raise ValueError("Only trusted same-repository branches are supported")
    if git(path, "rev-parse", "HEAD") != sha or git(path, "status", "--porcelain"):
        raise ValueError("Use a clean checkout of the reviewed commit")
    base = pr["base"]["sha"]
    if git(path, "merge-base", base, sha) != base:
        raise ValueError("Update the branch to include the current base first")
    return base


def run(path, number, sha, env_root):
    if path.name not in REPOS or number < 1 or not re.fullmatch("[a-f0-9]{40}", sha):
        raise ValueError("Expected a known repository, PR number and full reviewed SHA")
    repo = f"repos/machina-sports/{path.name}"
    url = f"{repo}/pulls/{number}"

    def report(state):
        api(
            f"{repo}/statuses/{sha}",
            "-f",
            f"state={state}",
            "-f",
            "context=machina/local-verify-sdlc",
            "-f",
            f"description=Local scripts/verify-sdlc {state} for #{number} against {base[:12]}",
        )

    base = check(path, sha, api(url))
    report("pending")
    state = "error"
    try:
        row = verify(path, env_root)
        print(json.dumps(dict(row, base=base, pr=number)))
        if check(path, sha, api(url)) != base or row.get("commit") != sha or row.get("dirty"):
            raise ValueError("Verification inputs changed")
        state = "success" if row["passed"] else "failure"
    except ValueError as exc:
        print(exc)
    finally:
        report(state)
    return state == "success"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("pr", type=int)
    parser.add_argument("reviewed_sha")
    parser.add_argument("--env-root", type=Path)
    args = parser.parse_args()
    if any(
        os.getenv(k)
        for k in ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN")
    ):
        parser.error("Use gh keychain login without exporting tokens to child processes")
    raise SystemExit(
        0 if run(args.checkout.resolve(), args.pr, args.reviewed_sha, args.env_root) else 1
    )
