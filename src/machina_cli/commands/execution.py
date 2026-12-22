"""Execution management commands."""

import typer
from rich.panel import Panel
from rich.syntax import Syntax

from machina_cli import agent_mode
from machina_cli.execution_outcome import agent_outcome, get_workflow_run, workflow_outcome
from machina_cli.project_client import ProjectClient
from machina_cli.theme import warn
from machina_cli.ui import (
    cell,
    console,
    emit_json,
    empty_state,
    extract_collection,
    literal,
    make_table,
    render_pagination,
    status_cell,
    validate_pagination,
)

app = typer.Typer(help="Execution management")


@app.command("get")
def get_execution(
    execution_id: str = typer.Argument(
        ..., help="agent_run_id (or workflow_run_id with --workflow)"
    ),
    project_id: str | None = typer.Option(None, "--project", "-p", help="Project ID"),
    compact: bool = typer.Option(
        False, "--compact", "-c", help="Compact output (no workflow details)"
    ),
    workflow: bool = typer.Option(
        False, "--workflow", help="The id is a workflow_run_id (from `workflow run --async`)"
    ),
    json_output: bool = typer.Option(False, "--json", "-j", help="Output as JSON"),
):
    """Get an execution by id, with its normalised outcome.

    Read-only — it never resubmits. `outcome` is one of accepted, running,
    completed, failed, partial, unknown (a server-supplied `outcome` wins).
    """
    client = ProjectClient(project_id)
    if workflow:
        return _get_workflow_run(client, execution_id, json_output)

    compact_param = "true" if compact else "false"
    result = client.get(f"execution/agent-run/{execution_id}?compact={compact_param}")

    data = result.get("data", result)

    if json_output:
        import json

        payload = {**data, "outcome": agent_outcome(data)} if isinstance(data, dict) else data
        agent_mode.write_json(payload)
        return

    if not data or not isinstance(data, dict):
        warn("No execution data found.")
        return

    status = data.get("status", "unknown")
    color = (
        "green"
        if status in ("agent-executed", "completed", "success")
        else "red"
        if "fail" in status
        else "yellow"
    )

    # Execution time formatting
    exec_time = data.get("execution_time")
    exec_time_str = (
        f"{exec_time:.1f}s" if isinstance(exec_time, (int, float)) else str(exec_time or "N/A")
    )

    # Tokens
    tokens = data.get("execution_tokens", {})
    tokens_str = ""
    if tokens and isinstance(tokens, dict):
        total = tokens.get("total_tokens", 0)
        if total:
            tokens_str = f"\n[bold]Tokens:[/bold] {total:,} total ({tokens.get('prompt_tokens', 0):,} prompt, {tokens.get('completion_tokens', 0):,} completion)"

    # Workflow count
    total_wf = data.get("total_workflows") or 0
    completed_wf = data.get("completed_workflows") or 0
    wf_str = f"{completed_wf}/{total_wf}" if total_wf else "N/A"

    header = (
        f"[bold]Name:[/bold] {literal(data.get('name', 'N/A'))}\n"
        f"[bold]Outcome:[/bold] {agent_outcome(data)}\n"
        f"[bold]Status:[/bold] [{color}]{literal(status)}[/{color}]\n"
        f"[bold]ID:[/bold] {data.get('_id', 'N/A')}\n"
        f"[bold]Time:[/bold] {exec_time_str}\n"
        f"[bold]Workflows:[/bold] {wf_str}\n"
        f"[bold]Started:[/bold] {str(data.get('started_time', ''))[:19]}\n"
        f"[bold]Finished:[/bold] {str(data.get('finished_time', ''))[:19]}"
        f"{tokens_str}"
    )
    console.print(Panel(header, title="Execution", border_style="#FF5C1F"))

    # Response / output
    response = data.get("response")
    if response and isinstance(response, dict):
        import json

        formatted = json.dumps(response, indent=2, default=str, ensure_ascii=False)
        if len(formatted) > 2000:
            formatted = formatted[:2000] + "\n... (use --json for full output)"
        console.print(Panel(Syntax(formatted, "json", theme="monokai"), title="Response"))

    # Workflow list (if not compact)
    workflows = data.get("workflows", [])
    if workflows and not compact:
        table = make_table(f"Workflows ({len(workflows)})", expand=True)
        table.add_column("#", width=3)
        table.add_column("Name", ratio=2, overflow="ellipsis")
        table.add_column("Status", no_wrap=True)
        table.add_column("Time", justify="right", no_wrap=True)
        table.add_column("ID", ratio=2, overflow="ellipsis")

        for idx, wf in enumerate(workflows):
            if not isinstance(wf, dict):
                continue
            wf_status = wf.get("status", "")
            wf_time = wf.get("execution_time")
            wf_time_str = f"{wf_time:.1f}s" if isinstance(wf_time, (int, float)) else ""
            table.add_row(
                cell(idx + 1, style="dim"),
                cell(wf.get("name", ""), style="bold"),
                status_cell(wf_status),
                cell(wf_time_str, style="dim"),
                cell(wf.get("_id", ""), style="dim"),
            )
        console.print(table)


def _get_workflow_run(client: ProjectClient, run_id: str, json_output: bool):
    import json

    run = get_workflow_run(client, run_id)
    outcome = workflow_outcome(run)
    if json_output:
        agent_mode.write_json({**run, "outcome": outcome})
        return
    if not run:
        warn("No execution data found.")
        return
    audit = run.get("audit") or {}
    console.print(
        Panel(
            f"[bold]Name:[/bold] {literal(run.get('name', 'N/A'))}\n"
            f"[bold]Outcome:[/bold] {outcome}\n"
            f"[bold]Status:[/bold] {run.get('status', 'unknown')}\n"
            f"[bold]ID:[/bold] {run.get('_id', run_id)}\n"
            f"[bold]Finished:[/bold] {str(audit.get('finished_time', ''))[:19]}"
            + (
                f"\n[bold]Reason:[/bold] [red]{literal(audit['reason'])}[/red]"
                if audit.get("reason")
                else ""
            ),
            title="Workflow execution",
            border_style="#FF5C1F",
        )
    )
    outputs = run.get("outputs")
    if outputs:
        formatted = json.dumps(outputs, indent=2, default=str, ensure_ascii=False)
        if len(formatted) > 2000:
            formatted = formatted[:2000] + "\n... (use --json for full output)"
        console.print(Panel(Syntax(formatted, "json", theme="monokai"), title="Outputs"))


@app.command("list")
def list_executions(
    project_id: str | None = typer.Option(None, "--project", "-p", help="Project ID"),
    page: int = typer.Option(1, "--page", help="Page number"),
    page_size: int = typer.Option(20, "--limit", "-l", help="Items per page"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Output as JSON"),
):
    """List recent agent executions."""
    validate_pagination(page, page_size)
    client = ProjectClient(project_id)
    result = client.post(
        "execution/agent-search",
        {
            "filters": {},
            "page": page,
            "page_size": page_size,
            "sorters": ["_id", -1],
        },
    )

    executions = extract_collection(result)

    if json_output:
        emit_json(executions)
        return

    if not executions:
        empty_state("executions")
        return

    table = make_table("Executions", expand=True)
    table.add_column("Name", ratio=2, overflow="ellipsis")
    table.add_column("Status", no_wrap=True)
    table.add_column("Time", justify="right", no_wrap=True)
    table.add_column("Workflows", justify="right", no_wrap=True)
    table.add_column("ID", ratio=2, overflow="ellipsis")

    for ex in executions:
        status = ex.get("status", "")
        exec_time = ex.get("execution_time")
        time_str = f"{exec_time:.1f}s" if isinstance(exec_time, (int, float)) else ""
        total_wf = ex.get("total_workflows")
        completed_wf = ex.get("completed_workflows")
        wf_str = f"{completed_wf}/{total_wf}" if total_wf else ""
        table.add_row(
            cell(ex.get("name", ""), style="bold"),
            status_cell(status),
            cell(time_str, style="dim"),
            cell(wf_str, style="dim"),
            cell(ex.get("_id", ""), style="dim"),
        )

    console.print(table)
    render_pagination(
        result, page=page, page_size=page_size, count=len(executions), noun="executions"
    )
