"""Factory commands — trigger Machina Factory coding-agent jobs.

Factory takes a prompt, builds an app in a sandbox, and opens a PR. These
commands drive the customer surface (`customers.machina.gg/c/api/*`) using your
studio session — exactly like the web UI. Authenticate with `machina login`.

Examples:
    machina factory run "build a tactical match widget" --repo machina-sports/sports-skills
    machina factory run "workflow that posts goal alerts" --mode workflow --watch
    machina factory status <job-id>
    machina factory logs <job-id> --follow
    machina factory list
"""

import time

import typer
from rich.panel import Panel

from machina_cli import agent_mode, execution_outcome
from machina_cli.factory_client import FactoryClient
from machina_cli.theme import err, warn
from machina_cli.ui import cell, console, datetime_cell, make_table, status_cell

app = typer.Typer(help="Trigger Factory coding-agent jobs")

# Job lifecycle states (machina-factory-customers jobStatusEnum).
ACTIVE_STATUSES = {
    "queued",
    "paused",
    "provisioning",
    "running",
    "verifying",
    "committing",
    "deploying",
}
TERMINAL_STATUSES = {"completed", "failed", "cancelled"}

VALID_MODES = ["skill", "connector", "workflow", "agent", "template"]


def _status_color(status: str) -> str:
    if status == "completed":
        return "green"
    if status in ("failed", "cancelled"):
        return "red"
    if status in ACTIVE_STATUSES:
        return "yellow"
    return "dim"


def _parse_repo(repo: str | None) -> dict | None:
    """`owner/name` → {owner, repo}. Errors clearly on a malformed value."""
    if not repo:
        return None
    if "/" not in repo:
        err(f"Invalid --repo '{repo}'. Use owner/name (e.g. machina-sports/sports-skills).")
        raise SystemExit(1)
    owner, name = repo.split("/", 1)
    return {"owner": owner.strip(), "repo": name.strip()}


@app.command("run")
def run(
    prompt: str = typer.Argument(..., help="What to build (natural language)"),
    repo: str | None = typer.Option(None, "--repo", "-r", help="Target repo as owner/name"),
    mode: str | None = typer.Option(
        None, "--mode", "-m", help=f"Category chip: {', '.join(VALID_MODES)}"
    ),
    project_id: str | None = typer.Option(None, "--project", "-p", help="Studio project ID"),
    watch_progress: bool = typer.Option(
        False, "--watch", "-w", help="Follow progress until the build finishes"
    ),
    json_output: bool = typer.Option(False, "--json", "-j", help="Output as JSON"),
):
    """Kick off a new Factory build from a prompt."""
    if mode and mode not in VALID_MODES:
        err(f"Invalid --mode '{mode}'. Choose one of", detail=f"{', '.join(VALID_MODES)}.")
        raise SystemExit(1)

    client = FactoryClient(project_id)

    body = {"prompt": prompt}
    if mode:
        body["mode"] = mode
    target = _parse_repo(repo)
    if target:
        body["target"] = target
    # Headless (api-key) mode: hand the server the client-api URL so it can
    # build pod credentials from the key. Ignored by the session path.
    if client.mode == "apikey" and client.client_api_url:
        body["clientApiUrl"] = client.client_api_url

    console.print()
    console.print(f"  [bold]Factory build:[/bold] [#FF5C1F]{prompt}[/#FF5C1F]")
    if target:
        console.print(f"  [dim]repo:[/dim] {target['owner']}/{target['repo']}")
    if mode:
        console.print(f"  [dim]mode:[/dim] {mode}")
    console.print()

    with console.status("  Submitting build..."):
        result = client.post("/c/api/projects", body)

    job_id = result.get("projectId") or result.get("jobId") or result.get("id", "")

    if json_output:
        if watch_progress and job_id:
            status, code = _watch(client, job_id)
            agent_mode.write_json({**result, "status": status})
            raise typer.Exit(code)
        agent_mode.write_json(result)
        return

    console.print(
        Panel(
            f"[bold]Job ID:[/bold] {job_id}\n"
            f"[bold]Track:[/bold] machina factory status {job_id}\n"
            f"[bold]Logs:[/bold]  machina factory logs {job_id} --follow",
            title="Build Started",
            border_style="#FF5C1F",
        )
    )

    if watch_progress and job_id:
        raise typer.Exit(_watch(client, job_id)[1])


@app.command("status")
def status(
    job_id: str = typer.Argument(..., help="Job ID"),
    project_id: str | None = typer.Option(None, "--project", "-p", help="Studio project ID"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Output as JSON"),
):
    """Show a job's status and its build chain (continuations, deploys)."""
    client = FactoryClient(project_id)
    chain = client.get(f"/c/api/jobs/{job_id}/chain")

    if json_output:
        agent_mode.write_json(chain)
        return

    _render_chain(chain)


@app.command("watch")
def watch(
    job_id: str = typer.Argument(..., help="Job ID"),
    project_id: str | None = typer.Option(None, "--project", "-p", help="Studio project ID"),
):
    """Poll a job until it reaches a terminal status.

    Exit codes: 0 completed, 1 failed or cancelled, 3 still running or unknown.
    """
    client = FactoryClient(project_id)
    raise typer.Exit(_watch(client, job_id)[1])


@app.command("logs")
def logs(
    job_id: str = typer.Argument(..., help="Job ID"),
    follow: bool = typer.Option(False, "--follow", "-f", help="Stream live progress (SSE)"),
    project_id: str | None = typer.Option(None, "--project", "-p", help="Studio project ID"),
):
    """Stream the live build timeline for a job."""
    client = FactoryClient(project_id)
    if not follow:
        # One-shot: show current chain status; the live timeline needs --follow.
        _render_chain(client.get(f"/c/api/jobs/{job_id}/chain"))
        console.print("\n  [dim]Use --follow to stream the live timeline.[/dim]")
        return

    icons = {"code": "✎", "shell": "$", "db": "▤", "image": "▦", "alert": "!"}
    for ev in client.stream(f"/c/api/stream/{job_id}"):
        kind = ev.get("kind")
        if kind == "agent":
            tone = "red" if ev.get("tone") == "error" else "white"
            console.print(f"  [{tone}]{ev.get('text', '').strip()}[/{tone}]")
        elif kind == "action":
            icon = icons.get(ev.get("icon", ""), "•")
            tone = "red" if ev.get("tone") == "error" else "cyan"
            console.print(f"  [{tone}]{icon}[/{tone}] [dim]{ev.get('label', '')}[/dim]")
        elif kind == "user":
            console.print(f"  [#FF5C1F]»[/#FF5C1F] {ev.get('text', '').strip()}")
        elif kind == "turn-divider":
            console.print(f"  [dim]── {ev.get('label', 'continuation')} ──[/dim]")
        elif kind == "status":
            preview = ev.get("preview", "")
            if preview == "error":
                err("Build reported an error.")
        elif kind == "done":
            console.print("  [dim]— stream closed —[/dim]")
            break


@app.command("follow-up")
def follow_up(
    job_id: str = typer.Argument(..., help="Parent job ID"),
    prompt: str = typer.Argument(..., help="What to change next"),
    project_id: str | None = typer.Option(None, "--project", "-p", help="Studio project ID"),
    watch_progress: bool = typer.Option(
        False, "--watch", "-w", help="Follow progress until finished"
    ),
):
    """Iterate on a finished build with a follow-up instruction."""
    client = FactoryClient(project_id)
    with console.status("  Submitting follow-up..."):
        result = client.post(f"/c/api/projects/{job_id}/follow-up", {"prompt": prompt})

    new_id = result.get("projectId") or result.get("jobId") or result.get("id", job_id)
    console.print(
        Panel(
            f"[bold]Continuation job:[/bold] {new_id}",
            title="Follow-up Started",
            border_style="#FF5C1F",
        )
    )
    if watch_progress and new_id:
        raise typer.Exit(_watch(client, new_id)[1])


@app.command("cancel")
def cancel(
    job_id: str = typer.Argument(..., help="Job ID"),
    project_id: str | None = typer.Option(None, "--project", "-p", help="Studio project ID"),
):
    """Cancel a running build."""
    client = FactoryClient(project_id)
    result = client.post(f"/c/api/projects/{job_id}/cancel")
    status_val = result.get("status", "cancelled")
    warn(f"Job {job_id} → {status_val}")


@app.command("open-pr")
def open_pr(
    job_id: str = typer.Argument(..., help="Job ID"),
    project_id: str | None = typer.Option(None, "--project", "-p", help="Studio project ID"),
):
    """Open (or reveal) the pull request for a completed build."""
    client = FactoryClient(project_id)
    result = client.post(f"/c/api/jobs/{job_id}/open-pr")
    pr_url = result.get("prUrl", "")
    pr_number = result.get("prNumber", "")
    if pr_url:
        already = " [dim](already open)[/dim]" if result.get("alreadyOpen") else ""
        console.print(
            Panel(
                f"[bold]PR #{pr_number}:[/bold] {pr_url}{already}",
                title="Pull Request",
                border_style="#FF5C1F",
            )
        )
    else:
        warn(f"No PR available yet for {job_id}.")


@app.command("list")
def list_jobs(
    project_id: str | None = typer.Option(None, "--project", "-p", help="Studio project ID"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Output as JSON"),
):
    """List your active and recent Factory builds."""
    client = FactoryClient(project_id)
    active = client.get("/c/api/projects/active").get("active", [])
    recent = client.get("/c/api/projects/recent").get("projects", [])

    if json_output:
        agent_mode.write_json({"active": active, "recent": recent})
        return

    if not active and not recent:
        warn("No Factory builds yet.")
        return

    if active:
        table = make_table("Active builds", expand=True)
        table.add_column("Repo", ratio=2, overflow="ellipsis")
        table.add_column("Task", ratio=3, overflow="fold")
        table.add_column("Status", no_wrap=True)
        table.add_column("ID", ratio=2, overflow="ellipsis")
        for j in active:
            st = j.get("status", "")
            table.add_row(
                cell(j.get("repo", ""), style="bold"),
                cell(j.get("task", "")),
                status_cell(st),
                cell(j.get("id", ""), style="dim"),
            )
        console.print(table)

    if recent:
        table = make_table("Recent builds", expand=True)
        table.add_column("Repo", ratio=2, overflow="ellipsis")
        table.add_column("Task", ratio=3, overflow="fold")
        table.add_column("Completed", no_wrap=True)
        table.add_column("ID", ratio=2, overflow="ellipsis")
        for j in recent:
            table.add_row(
                cell(j.get("repo", ""), style="bold"),
                cell(j.get("task", "")),
                datetime_cell(j.get("completedAt")),
                cell(j.get("id", ""), style="dim"),
            )
        console.print(table)


@app.command("whoami")
def whoami(
    project_id: str | None = typer.Option(None, "--project", "-p", help="Studio project ID"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Output as JSON"),
):
    """Show the studio identity Factory sees for you."""
    client = FactoryClient(project_id)
    me = client.get("/c/api/me")

    if json_output:
        agent_mode.write_json(me)
        return

    # Recognized if Factory returned a uid (session) or an org (api-key).
    if not me.get("uid") and not me.get("organization"):
        console.print(
            "Factory does not recognize you.",
            detail="run `machina login`, or set a valid project API key",
        )
        return

    console.print(
        Panel.fit(
            f"[bold]Auth mode:[/bold] {me.get('authKind') or client.mode}\n"
            f"[bold]User ID:[/bold] {me.get('uid') or 'N/A (api-key)'}\n"
            f"[bold]Organization:[/bold] {me.get('organization', 'N/A')}\n"
            f"[bold]Project:[/bold] {me.get('projectNamespace', 'N/A')} ({me.get('projectId', 'N/A')})",
            title="Factory Identity",
            border_style="#FF5C1F",
        )
    )


# -- helpers ------------------------------------------------------------------


def _render_chain(chain: dict):
    """Render a chain payload (root/current/ancestors/descendants) as a table."""
    root = chain.get("root", {})
    current = chain.get("current", {})
    descendants = chain.get("descendants", [])

    nodes = []
    seen = set()
    for node in [root, *chain.get("ancestors", []), current, *descendants]:
        nid = node.get("id")
        if nid and nid not in seen:
            seen.add(nid)
            nodes.append(node)

    table = make_table(f"Job chain · root {root.get('id', '')}", expand=True)
    table.add_column("ID", ratio=2, overflow="ellipsis")
    table.add_column("Origin", ratio=2, overflow="ellipsis")
    table.add_column("Task", ratio=3, overflow="fold")
    table.add_column("Status", no_wrap=True)
    for node in nodes:
        st = node.get("status", "")
        marker = " ●" if node.get("id") == current.get("id") else ""
        table.add_row(
            cell((node.get("id", "") or "")[:18] + marker, style="dim"),
            cell(node.get("origin", "")),
            cell((node.get("task", "") or "")[:60]),
            status_cell(st),
        )
    console.print(table)


def _is_chain_active(chain: dict) -> bool:
    nodes = [chain.get("root", {}), chain.get("current", {}), *chain.get("descendants", [])]
    return any(n.get("status") in ACTIVE_STATUSES for n in nodes)


def _watch(client: FactoryClient, job_id: str, timeout: int = 1800) -> tuple[str, int]:
    """Poll the job chain every few seconds until nothing is active.

    Returns the build's status and the exit code for it: 0 completed, 1 failed or
    cancelled, 3 when it is still running or its status is unknown.
    """
    console.print()
    last_line = ""
    elapsed = 0
    interval = 3
    with console.status("  Watching build...") as live:
        while elapsed < timeout:
            try:
                chain = client.get(f"/c/api/jobs/{job_id}/chain")
            except SystemExit:
                break
            current = chain.get("current", {})
            st = current.get("status", "")
            line = f"  {current.get('task', '')[:50]} → [{_status_color(st)}]{st}[/{_status_color(st)}]"
            if line != last_line:
                live.update(line)
                last_line = line
            if not _is_chain_active(chain):
                break
            time.sleep(interval)
            elapsed += interval

    console.print()
    final = client.get(f"/c/api/jobs/{job_id}/chain")
    _render_chain(final)

    # Surface the PR for a completed build (open-pr is idempotent).
    current = final.get("current", {})
    if current.get("status") == "completed":
        try:
            pr = client.post(f"/c/api/jobs/{job_id}/open-pr")
            if pr.get("prUrl"):
                console.print(
                    f"\n  [bold green]PR #{pr.get('prNumber', '')}:[/bold green] {pr['prUrl']}"
                )
        except SystemExit:
            pass
        return "completed", 0
    if current.get("status") in TERMINAL_STATUSES:
        return current["status"], 1
    if elapsed >= timeout:
        warn("Timed out watching. The build may still be running.")
    return current.get("status") or "unknown", execution_outcome.EXIT_UNKNOWN
