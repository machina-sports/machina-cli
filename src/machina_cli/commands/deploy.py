"""Deployment management commands."""

import typer
from rich.console import Console
from rich.panel import Panel

from machina_cli import agent_mode
from machina_cli.client import MachinaClient
from machina_cli.config import get_config
from machina_cli.theme import err, fix, ok

app = typer.Typer(help="Deployment management")
console = Console()


@app.command("start")
def deploy_start(
    org_id: str | None = typer.Option(None, "--org", "-o", help="Organization ID"),
    version: str = typer.Option("beta", "--version", "-v", help="Client API version"),
):
    """Deploy the Client API for an organization."""
    client = MachinaClient()

    if not org_id:
        org_id = get_config("default_organization_id")
    if not org_id:
        err("No organization specified.")
        fix("pass --org, or set a default with", "machina org use <id>")
        raise typer.Exit(1)

    console.print(f"Deploying Client API for organization {org_id}...")

    result = client.post(
        f"organization/{org_id}/deploy-client-api",
        {
            "client_api_version": version,
        },
    )

    ok("Deployment started successfully.")
    data = result.get("data", {})
    if data:
        console.print(Panel.fit(str(data), title="Deployment Result"))


@app.command()
def status(
    org_id: str | None = typer.Option(None, "--org", "-o", help="Organization ID"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Output as JSON"),
):
    """Check deployment status."""
    client = MachinaClient()

    if not org_id:
        org_id = get_config("default_organization_id")
    if not org_id:
        if json_output:
            agent_mode.write_json({"error": "no organization specified"})
            raise typer.Exit(1)
        err("No organization specified.")
        fix("pass --org, or set a default with", "machina org use <id>")
        raise typer.Exit(1)

    try:
        result = client.get(f"organization/{org_id}/client-api-status")
    except SystemExit:
        # MachinaClient raises SystemExit on HTTP/connection errors (detail on stderr).
        if json_output:
            agent_mode.write_json({"error": "api request failed"})
            raise typer.Exit(1) from None
        raise
    data = result.get("data", {})

    if json_output:
        agent_mode.write_json({"organization": org_id, "status": data.get("status", "unknown")})
        return

    console.print(
        Panel.fit(
            f"[bold]Organization:[/bold] {org_id}\n"
            f"[bold]Status:[/bold] {data.get('status', 'unknown')}",
            title="Deployment Status",
        )
    )


@app.command()
def restart(
    org_id: str | None = typer.Option(None, "--org", "-o", help="Organization ID"),
):
    """Restart the Client API deployment."""
    client = MachinaClient()

    if not org_id:
        org_id = get_config("default_organization_id")
    if not org_id:
        err("No organization specified.")
        fix("pass --org, or set a default with", "machina org use <id>")
        raise typer.Exit(1)

    console.print(f"Restarting API for organization {org_id}...")

    client.post(f"organization/{org_id}/restart-api", {})

    ok("API restarted successfully.")
