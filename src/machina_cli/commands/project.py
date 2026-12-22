"""Project management commands."""

import typer

from machina_cli import agent_mode
from machina_cli.client import MachinaClient
from machina_cli.config import get_config, set_config
from machina_cli.theme import err, ok, warn
from machina_cli.ui import (
    ACCENT,
    cell,
    console,
    emit_json,
    empty_state,
    extract_collection,
    kv,
    make_table,
    render_pagination,
    rule,
    status_cell,
    validate_pagination,
)

app = typer.Typer(help="Project management")


@app.command("list")
def list_projects(
    page: int = typer.Option(1, "--page", help="Page number"),
    page_size: int = typer.Option(20, "--limit", "-l", help="Items per page"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Output as JSON"),
):
    """List your projects."""
    validate_pagination(page, page_size)
    client = MachinaClient()
    result = client.post(
        "user/projects/search",
        {
            "filters": {},
            "page": page,
            "page_size": page_size,
            "sorters": ["name", 1],
        },
    )

    projects = extract_collection(result)
    default_project = get_config("default_project_id")

    if json_output:
        emit_json(projects)
        return

    if not projects:
        empty_state("projects")
        return

    table = make_table("Projects", expand=True)
    table.add_column("Name", ratio=2, overflow="ellipsis")
    table.add_column("Slug", ratio=2, overflow="ellipsis")
    table.add_column("Organization", ratio=2, overflow="ellipsis")
    table.add_column("Status", no_wrap=True)
    table.add_column("ID", ratio=2, overflow="ellipsis")
    table.add_column("Default", justify="center")

    for proj in projects:
        proj_id = proj.get("project_id", proj.get("_id", ""))
        is_default = "✦" if proj_id == default_project else ""
        table.add_row(
            cell(proj.get("project_name", proj.get("name", "")), style="bold"),
            cell(proj.get("project_slug", proj.get("slug", "")), style="dim"),
            cell(proj.get("organization_id", ""), style="dim"),
            status_cell(proj.get("status", "")),
            cell(proj_id, style="dim"),
            cell(is_default, style=f"bold {ACCENT}", empty=""),
        )

    console.print(table)
    render_pagination(result, page=page, page_size=page_size, count=len(projects), noun="projects")


@app.command()
def create(
    name: str = typer.Argument(..., help="Project name"),
    org_id: str | None = typer.Option(
        None, "--org", "-o", help="Organization ID (uses default if omitted)"
    ),
    slug: str | None = typer.Option(
        None, "--slug", "-s", help="Project slug (auto-generated if omitted)"
    ),
    json_output: bool = typer.Option(False, "--json", "-j", help="Output as JSON"),
):
    """Create a new project."""
    client = MachinaClient()

    if not org_id:
        org_id = get_config("default_organization_id")
    if not org_id:
        err("No organization specified. Use --org or set default with `machina org use`.")
        raise typer.Exit(agent_mode.EXIT_USAGE)

    if not slug:
        # The route needs the org (slugs are unique per organization) and reads
        # `project_name`; a `name` body is rejected with an unparseable status line.
        slug_result = client.post(
            "project/generate-slug", {"organization_id": org_id, "project_name": name}
        )
        slug = slug_result.get("data", {}).get("slug", name.lower().replace(" ", "-"))

    result = client.post(
        "project",
        {
            "name": name,
            "slug": slug,
            "organization_id": org_id,
            "status": "active",
        },
    )

    proj_id = result.get("data", {}).get("id", "")
    made_default = bool(proj_id) and not get_config("default_project_id")
    if made_default:
        set_config("default_project_id", proj_id)
        set_config("default_project_name", name)
    if json_output:
        agent_mode.write_json(
            {
                "id": proj_id,
                "name": name,
                "slug": slug,
                "organization_id": org_id,
                "set_as_default": made_default,
            }
        )
        return
    ok("Project created", detail=f"{name} (ID: {proj_id})")

    if made_default:
        console.print("Set as default project.")


@app.command()
def use(
    project_id: str = typer.Argument(..., help="Project ID to set as default"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Output as JSON"),
):
    """Set default project."""
    previous = get_config("default_project_id")
    set_config("default_project_id", project_id)
    # Drop the old name first: left behind, it makes the prompt show the previous
    # project while commands run on this one.
    set_config("default_project_name", "")

    # A direct `client_api_url` (Factory sandbox, CI/CD) belongs to the project
    # that was default when it was configured. Keeping it after a switch would
    # send the new project's requests -- and credentials -- to the old host.
    if previous != project_id and get_config("client_api_url"):
        set_config("client_api_url", "")
        warn(
            "Cleared client_api_url.",
            detail="it pointed at the previous project's client-api",
        )

    # Try to resolve project name for display and shell prompt
    name = ""
    unknown = False
    try:
        client = MachinaClient()
        result = client.post(
            "user/projects/search",
            {
                "filters": {},
                "page": 1,
                "page_size": 100,
                "sorters": ["name", 1],
            },
        )
        rows = extract_collection(result)
        for proj in rows:
            if proj.get("project_id") == project_id:
                name = proj.get("project_name", "")
                if name:
                    set_config("default_project_name", name)
                break
        else:
            unknown = len(rows) < 100  # a full page may simply not reach it
    except Exception:
        pass

    if unknown:
        warn(
            f"Project {project_id} is not in your project list.",
            detail="check the ID with `machina project list`",
        )

    if json_output:
        agent_mode.write_json({"default_project_id": project_id, "name": name or None})
        return
    console.print(f"Default project set to [bold]{name or project_id}[/bold]")


@app.command()
def status(
    org_id: str | None = typer.Option(None, "--org", "-o", help="Organization ID"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Output as JSON"),
):
    """Show project deployment status."""
    client = MachinaClient()

    if not org_id:
        org_id = get_config("default_organization_id")
    if not org_id:
        err("No organization specified. Use --org or set default with `machina org use`.")
        raise typer.Exit(agent_mode.EXIT_USAGE)

    result = client.get(f"organization/{org_id}/api-status")
    data = result.get("data", {})

    if json_output:
        emit_json(data)
        return

    console.print(rule("Deployment status"))
    console.print()
    console.print(
        kv([("status", status_cell(data.get("status", "unknown"))), ("organization", org_id)])
    )
