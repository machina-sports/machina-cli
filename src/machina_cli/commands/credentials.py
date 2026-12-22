"""API key and credentials management commands."""

import typer

from machina_cli import agent_mode
from machina_cli.client import MachinaClient
from machina_cli.config import get_config
from machina_cli.theme import err, fix, ok
from machina_cli.ui import (
    cell,
    console,
    empty_state,
    extract_collection,
    literal,
    make_table,
    render_pagination,
    validate_pagination,
)

app = typer.Typer(help="API key management")


@app.command()
def generate(
    name: str = typer.Option("client-api", "--name", "-n", help="Name for the API key"),
    org_id: str | None = typer.Option(None, "--org", "-o", help="Organization ID"),
    project_id: str | None = typer.Option(None, "--project", "-p", help="Project ID"),
    level: str = typer.Option("SERVICE_ACCESS", "--level", "-l", help="Permission level"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Output as JSON"),
):
    """Generate a new API key."""
    client = MachinaClient()

    if not org_id:
        org_id = get_config("default_organization_id")
    if not project_id:
        project_id = get_config("default_project_id")

    if not org_id or not project_id:
        err("Organization and project are required. Set defaults or use --org/--project.")
        raise typer.Exit(agent_mode.EXIT_USAGE)

    result = client.post(
        "system/api/generate-key",
        {
            "organization_id": org_id,
            "project_id": project_id,
            "name": name,
            "level": level,
        },
    )

    api_key = result.get("data", {}).get("api_key", "")
    if json_output:
        agent_mode.write_json(
            {
                "api_key": api_key,
                "name": name,
                "level": level,
                "organization_id": org_id,
                "project_id": project_id,
            }
        )
        return
    console.print()
    ok("API key generated.")
    console.print()
    console.print(f"  [bold]{api_key}[/bold]\n", soft_wrap=True)  # one line, so it can be copied
    console.print("[dim]Save this key securely — it won't be shown again.[/dim]")


def _mask_key(value: str) -> str:
    """Mask an API key for display. Never returns a non-empty value unmasked."""
    if len(value) > 20:
        return f"{value[:12]}...{value[-6:]}"
    return "***" if value else value


@app.command("list")
def list_keys(
    project_id: str | None = typer.Option(None, "--project", "-p", help="Project ID"),
    org_id: str | None = typer.Option(
        None,
        "--org",
        "-o",
        help="Organization ID. Needed when you are not a sysadmin: Core only lets you "
        "search the keys of an organization you belong to",
    ),
    show_keys: bool = typer.Option(
        False, "--show-keys", "-s", help="Show full API keys (not masked)"
    ),
    copy: str | None = typer.Option(
        None, "--copy", "-c", help="Copy a key by name (e.g. client-api) to clipboard"
    ),
    page: int = typer.Option(1, "--page", help="Page number"),
    page_size: int = typer.Option(50, "--limit", "-l", help="Items per page"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Output as JSON"),
):
    """List API keys for a project."""
    validate_pagination(page, page_size)
    client = MachinaClient()

    if not project_id:
        project_id = get_config("default_project_id")
    if not project_id:
        if json_output:
            agent_mode.write_json({"error": "project id required"})
            raise typer.Exit(1)
        err("No project selected.")
        fix("pass --project, or set a default with", "machina project use <id>")
        raise typer.Exit(1)

    try:
        result = client.post(
            "system/api/search-key",
            {
                "filters": (
                    {"organization_id": org_id, "project_id": project_id}
                    if org_id
                    else {"project_id": project_id}
                ),
                "sorters": ["name", 1],
                "page": page,
                "page_size": page_size,
            },
        )
    except SystemExit:
        # MachinaClient raises SystemExit on HTTP/connection errors (detail on stderr).
        if json_output:
            agent_mode.write_json({"error": "api request failed"})
            raise typer.Exit(1) from None
        raise

    keys = extract_collection(result)

    if json_output:
        # Masked by default; full keys only with --show-keys (matches table output).
        agent_mode.write_json(
            [
                {
                    "name": k.get("name", ""),
                    "id": k.get("_id", ""),
                    "key": k.get("key", "") if show_keys else _mask_key(k.get("key", "")),
                    "masked": not show_keys,
                }
                for k in keys
            ]
        )
        return

    if not keys:
        empty_state("API keys")
        return

    # --copy mode: find key by name and copy to clipboard
    if copy:
        target = next((k for k in keys if k.get("name") == copy), None)
        if not target:
            err(f"No key named '{copy}' found.")
            raise typer.Exit(1)
        key_value = target.get("key", "")
        try:
            import subprocess

            subprocess.run(["pbcopy"], input=key_value.encode(), check=True)
            ok(f"Copied '{copy}' key to clipboard.")
        except Exception:
            # Fallback: just print the key for manual copy
            console.print(f"\n  {key_value}\n", soft_wrap=True)
            console.print(
                f"[dim]Tip: pipe to clipboard with[/dim] machina credentials list --copy {copy} | pbcopy"
            )
        return

    if show_keys:
        # A table would cut the keys to the column width.
        for key in keys:
            console.print(
                f"[bold]{literal(key.get('name', ''))}[/bold]  [dim]{key.get('_id', '')}[/dim]\n"
                f"  {key.get('key', '')}",
                soft_wrap=True,
            )
        render_pagination(result, page=page, page_size=page_size, count=len(keys), noun="API keys")
        return

    table = make_table("API keys", expand=True)
    table.add_column("Name", ratio=2, overflow="ellipsis")
    table.add_column("Key", ratio=3, overflow="ellipsis")
    table.add_column("ID", ratio=2, overflow="ellipsis")

    for key in keys:
        table.add_row(
            cell(key.get("name", ""), style="bold"),
            cell(_mask_key(key.get("key", "")), style="dim"),
            cell(key.get("_id", ""), style="dim"),
        )

    console.print(table)
    render_pagination(result, page=page, page_size=page_size, count=len(keys), noun="API keys")

    console.print()
    console.print(
        "  [dim]Use[/dim] --show-keys [dim]to reveal full keys, or[/dim] --copy client-api [dim]to copy to clipboard[/dim]"
    )


@app.command()
def revoke(
    key_id: str = typer.Argument(..., help="API key ID to revoke"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Output as JSON"),
):
    """Revoke an API key."""
    client = MachinaClient()

    client.post("system/api/revoke-key", {"api_key_id": key_id})

    if json_output:
        agent_mode.write_json({"api_key_id": key_id, "revoked": True})
        return
    ok(f"API key {key_id} revoked.")
