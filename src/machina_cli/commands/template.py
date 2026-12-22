"""Template commands.

Two things share this name, and only one of them is deprecated.

The *module* is load-bearing: ``machina skills list|install|push`` call
``list_templates`` / ``install_template`` / ``push_template`` directly, so these
functions stay.

The *command group* ``machina template`` is the older, rawer path to the same
three operations -- it skips the constructor-skill bootstrap that ``skills
install`` does first. It keeps working so existing scripts don't break, but it
warns and is kept out of the printed catalog. ``machina skills`` is the surface.
"""

from pathlib import Path

import typer
from rich.console import Console
from rich.tree import Tree

from machina_cli import agent_mode
from machina_cli.project_client import ProjectClient
from machina_cli.theme import err, fix, warn

console = Console()


def _deprecation_notice() -> None:
    """Warn once per `machina template …` invocation, then run the command.

    This is the group's callback rather than a line inside each function, so it
    fires only for the CLI path. ``skills`` calls the same functions directly as
    Python and must stay quiet.
    """
    warn("`machina template` is deprecated.", detail="same operations, one bootstrap short")
    fix("use", "machina skills")


app = typer.Typer(
    help="Template management (deprecated — use `machina skills`)",
    callback=_deprecation_notice,
)

DEFAULT_REPO = "https://github.com/machina-sports/machina-templates.git/"
DEFAULT_BRANCH = "main"


def download_files(
    path: str, repo: str, branch: str, gh_token: str | None = None, recursive: bool = False
) -> Path:
    """Copy a folder of the repo into ./<name>.

    Nothing is written until every file has arrived, so a failed download never
    leaves an empty or half-filled folder behind.
    """
    import urllib.parse

    import httpx

    # Extract owner/repo from GitHub URL
    repo_cleaned = repo.replace(".git", "").replace(".git/", "").rstrip("/")
    if "github.com/" in repo_cleaned:
        owner_repo = repo_cleaned.split("github.com/")[1]
    else:
        owner_repo = "machina-sports/machina-templates"

    auth = {"Authorization": f"Bearer {gh_token}"} if gh_token else {}
    files: dict[Path, bytes] = {}

    def collect(remote: str, relative: Path, http: httpx.Client):
        url = f"https://api.github.com/repos/{owner_repo}/contents/{urllib.parse.quote(remote)}"
        listing = http.get(
            f"{url}?ref={branch}", headers={"Accept": "application/vnd.github.v3+json", **auth}
        )
        listing.raise_for_status()
        entries = listing.json()
        for entry in entries if isinstance(entries, list) else []:
            name = entry.get("name")
            if not name:
                continue
            if entry.get("type") == "file" and entry.get("download_url"):
                content = http.get(entry["download_url"], headers=auth)
                content.raise_for_status()
                files[relative / name] = content.content
            elif entry.get("type") == "dir" and recursive:
                collect(f"{remote}/{name}", relative / name, http)

    with httpx.Client(timeout=30.0) as http:
        collect(path, Path(), http)
    if not files:
        raise ValueError(f"no files at {path} in {owner_repo}")

    target = Path.cwd() / Path(path).name
    for relative, content in files.items():
        (target / relative).parent.mkdir(parents=True, exist_ok=True)
        (target / relative).write_bytes(content)
    return target


@app.command("list")
def list_templates(
    project_id: str | None = typer.Option(None, "--project", "-p", help="Project ID"),
    repo: str = typer.Option(DEFAULT_REPO, "--repo", "-r", help="Git repository URL"),
    branch: str = typer.Option(DEFAULT_BRANCH, "--branch", "-b", help="Git branch"),
    private: bool = typer.Option(False, "--private", help="Private repository"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Output as JSON"),
):
    """List available templates from the template repository."""
    client = ProjectClient(project_id)
    result = client.post(
        "templates/directories/git",
        {
            "repo_url": repo,
            "branch": branch,
            "private_repository": private,
        },
    )

    data = result.get("data", result)

    if json_output:
        agent_mode.write_json(data)
        return

    directories = data.get("directories", []) if isinstance(data, dict) else data

    if not directories:
        warn("No templates found.")
        return

    # Build a tree from the directory paths
    # Filter: only entries with "path" (directories), skip entries with only "datasets"
    paths = []
    template_datasets = {}
    for item in directories:
        if isinstance(item, dict):
            path = item.get("path", "")
            datasets = item.get("datasets")
            if path:
                paths.append(path)
            if datasets:
                # Count files per type in this template
                for ds in datasets:
                    ds_type = ds.get("type", "unknown")
                    ds_path = ds.get("path", "")
                    # Get the template name (first segment of path)
                    parts = ds_path.split("/")
                    if parts:
                        template_datasets.setdefault(ds_type, 0)
                        template_datasets[ds_type] = template_datasets[ds_type] + 1

    # Group top-level template names
    top_level = set()
    for p in paths:
        parts = p.split("/")
        if len(parts) >= 2 or len(parts) == 1 and parts[0]:
            top_level.add(parts[0])

    # Build tree grouped by top-level
    tree = Tree(
        f"[bold]Templates[/bold] [dim]({repo.split('/')[-2] if '/' in repo else repo})[/dim]"
    )

    # Group paths under their top-level parent
    children: dict[str, list[str]] = {}
    for p in sorted(paths):
        parts = p.split("/")
        if len(parts) >= 2:
            parent = parts[0]
            child = "/".join(parts[1:])
            children.setdefault(parent, []).append(child)
        elif parts[0]:
            children.setdefault(parts[0], [])

    for parent in sorted(children.keys()):
        subs = children[parent]
        # Get unique second-level names (actual template names)
        template_names = set()
        for sub in subs:
            first = sub.split("/")[0]
            if first:
                template_names.add(first)

        if template_names:
            branch_node = tree.add(
                f"[bold]{parent}[/bold] [dim]({len(template_names)} templates)[/dim]"
            )
            for name in sorted(template_names):
                branch_node.add(f"[#FF5C1F]{name}[/#FF5C1F]")
        else:
            tree.add(f"[bold]{parent}[/bold]")

    console.print(tree)
    console.print(f"\n  [dim]{len(paths)} directories, {len(top_level)} categories[/dim]")


@app.command("install")
def install_template(
    template_path: str = typer.Argument(
        ..., help="Path to the template (e.g. agent-templates/bundesliga-podcast)"
    ),
    project_id: str | None = typer.Option(None, "--project", "-p", help="Project ID"),
    repo: str = typer.Option(DEFAULT_REPO, "--repo", "-r", help="Git repository URL"),
    branch: str = typer.Option(DEFAULT_BRANCH, "--branch", "-b", help="Git branch"),
    private: bool = typer.Option(
        False,
        "--private",
        help="Mark the source repo as private (sends --gh-token / GH_TOKEN to the install endpoint).",
    ),
    gh_token: str | None = typer.Option(
        None,
        "--gh-token",
        envvar="GH_TOKEN",
        help="GitHub token for cloning a private repo. Falls back to GH_TOKEN / GITHUB_TOKEN env vars.",
    ),
    json_output: bool = typer.Option(
        False, "--json", "-j", help="Output raw JSON for agent ingestion"
    ),
):
    """Install a template: Provisions cloud resources via API and downloads local agent context."""
    import os

    # Auto-detect private repo when a GH token is around but --private wasn't
    # passed; resolves the GITHUB_TOKEN fallback transparently.
    if not gh_token:
        gh_token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if private and not gh_token:
        console.print(
            "--private was set but no GitHub token is available. "
            "Pass --gh-token, or export GH_TOKEN / GITHUB_TOKEN.",
        )
        raise typer.Exit(1)
    install(template_path, project_id, repo, branch, private, gh_token, json_output)


def install(
    template_path: str,
    project_id: str | None,
    repo: str,
    branch: str,
    private: bool = False,
    gh_token: str | None = None,
    json_output: bool = False,
):
    """The install itself, shared with `machina skills install`."""
    import httpx

    client = ProjectClient(project_id)
    template_name = Path(template_path).name

    if not json_output:
        console.print(
            f"[bold green]Provisioning Machina Cloud resources for '{template_name}'...[/bold green]"
        )

    install_entry: dict = {
        "repo_url": repo,
        "repo_branch": branch,
        "template": template_path,
        "private_repository": private,
    }
    if gh_token:
        install_entry["gh_token"] = gh_token
    payload = [install_entry]

    result = client.post("templates/git", payload)

    if isinstance(result, dict) and result.get("status") == "error":
        error_msg = result.get("error", {})
        if isinstance(error_msg, dict):
            error_msg = error_msg.get("message", "Unknown error")
        if json_output:
            agent_mode.write_json({"status": "error", "message": error_msg})
        else:
            err("Cloud provisioning failed", detail=f"{error_msg}")
            warn("Verify `machina login` tokens are valid and the template path exists.")
        raise typer.Exit(1)

    if not json_output:
        console.print(
            f"[bold green]Downloading local agent context for '{template_name}'...[/bold green]"
        )

    try:
        download_files(template_path, repo, branch, gh_token)
    except (httpx.HTTPError, ValueError, OSError) as error:
        reason = (
            f"GitHub answered {error.response.status_code}"
            if isinstance(error, httpx.HTTPStatusError)
            else str(error)
        )
        message = (
            f"'{template_name}' is installed in the project, but its local files are missing "
            f"({reason})"
        )
        if json_output:
            agent_mode.write_json(
                {
                    "status": "partial",
                    "message": message,
                    "cloud_provisioned": True,
                    "local_path": None,
                }
            )
        else:
            err(message)
            console.print("  Run the same command again to get them.")
        raise typer.Exit(1) from None

    # Agent-First Handoff Output
    if json_output:
        agent_mode.write_json(
            {
                "status": "success",
                "cloud_provisioned": True,
                "local_path": f"./{template_name}",
                "agent_instruction": f"Cloud infrastructure provisioned. Read ./{template_name}/SKILL.md to continue.",
            }
        )
    else:
        console.print("\n<machina_install_result>")
        console.print("  <status>success</status>")
        console.print("  <cloud_provisioned>true</cloud_provisioned>")
        console.print(f"  <local_path>./{template_name}</local_path>")
        console.print("  <agent_instruction>")
        console.print(
            "    1. Cloud infrastructure (connectors/datasets/mappings) successfully provisioned on the Machina Pod."
        )
        console.print(
            f"    2. ACTION REQUIRED: Read `./{template_name}/SKILL.md` (or README.md) immediately to understand how to interact with these resources."
        )
        console.print("  </agent_instruction>")
        console.print("</machina_install_result>")


def zip_template(folder: Path, zip_file: str) -> None:
    """Zip the template, leaving out what only belongs on this computer.

    `.git` is the history and `.env*` holds local settings; the example files
    people commit on purpose stay.
    """
    import os
    import zipfile

    def local_only(name: str) -> bool:
        if name == ".git":
            return True
        is_env = name == ".env" or name.startswith(".env.")
        return is_env and not name.endswith((".example", ".sample", ".template"))

    with zipfile.ZipFile(zip_file, "w", zipfile.ZIP_DEFLATED) as archive:
        for root, folders, names in os.walk(folder):
            folders[:] = sorted(name for name in folders if not local_only(name))
            for name in sorted(folders + [name for name in names if not local_only(name)]):
                path = Path(root) / name
                archive.write(path, path.relative_to(folder))


@app.command("push")
def push_template(
    target_dir: str = typer.Argument(
        ..., help="Path to local folder containing your custom template (e.g. ./my-agent)"
    ),
    project_id: str | None = typer.Option(None, "--project", "-p", help="Project ID"),
    json_output: bool = typer.Option(
        False, "--json", "-j", help="Output raw JSON for agent ingestion"
    ),
):
    """Push a custom template from local workspace to the Machina Pod."""
    import tempfile

    client = ProjectClient(project_id)
    target_path = Path(target_dir).resolve()

    if not target_path.exists() or not target_path.is_dir():
        if json_output:
            agent_mode.write_json(
                {"status": "error", "message": f"Directory not found: {target_dir}"}
            )
        else:
            err(f"Directory not found: {target_dir}")
        raise typer.Exit(1)

    # PRE-FLIGHT LINTER: Validate _install.yml
    install_yaml_path = target_path / "_install.yml"
    if install_yaml_path.exists():
        if not json_output:
            console.print(
                "[bold yellow]Running pre-flight YAML linter on _install.yml...[/bold yellow]"
            )
        import yaml

        try:
            with open(install_yaml_path, "r") as yf:
                manifest = yaml.safe_load(yf)

            if not isinstance(manifest, dict):
                raise ValueError("_install.yml must be a valid YAML dictionary.")  # noqa: TRY004 — ValueError is this command's documented contract

            if "setup" not in manifest:
                raise ValueError("Missing required root key: 'setup'")

            setup_block = manifest.get("setup", {})
            required_setup_keys = ["title", "description", "value", "version"]
            for key in required_setup_keys:
                if key not in setup_block:
                    raise ValueError(f"Missing required key in setup block: '{key}'")

            if "datasets" not in manifest:
                raise ValueError("Missing required root key: 'datasets'")

        except Exception as e:
            error_msg = f"Malformed _install.yml: {e!s}"
            if json_output:
                agent_mode.write_json(
                    {
                        "status": "error",
                        "message": error_msg,
                        "agent_instruction": "Fix the _install.yml syntax using the mkn-constructor schema and retry push.",
                    }
                )
            else:
                console.print(f"[bold red]Pre-Flight Linter Failed![/bold red] {error_msg}")
                console.print(
                    "\n[yellow]Agent Action:[/yellow] Review your YAML syntax. Ensure 'setup' and 'datasets' are present. Refer to mkn-constructor schemas."
                )
            raise typer.Exit(1)
    else:
        if not json_output:
            warn(
                "Warning", detail="No _install.yml found in the template folder. Continuing push..."
            )

    if not json_output:
        console.print(f"[bold green]Zipping {target_path.name} for deployment...[/bold green]")

    with tempfile.TemporaryDirectory() as tmpdirname:
        zip_file = str(Path(tmpdirname) / f"{target_path.name}.zip")
        zip_template(target_path, zip_file)

        if not json_output:
            console.print("[bold green]Deploying to Machina Cloud Pod...[/bold green]")

        result = client.post_file("templates/upload", zip_file)

    if isinstance(result, dict) and result.get("status") == "error":
        error_msg = result.get("error", {})
        if isinstance(error_msg, dict):
            error_msg = error_msg.get("message", "Unknown error")
        if json_output:
            agent_mode.write_json({"status": "error", "message": error_msg})
        else:
            err("Deployment failed", detail=f"{error_msg}")
        raise typer.Exit(1)

    if json_output:
        agent_mode.write_json(
            {
                "status": "success",
                "message": f"Successfully deployed custom template {target_path.name} to the cloud.",
            }
        )
    else:
        console.print(
            f"\n[bold blue]Successfully deployed '{target_path.name}' to the Machina Cloud Pod![/bold blue]"
        )
        console.print("Your custom workflows and datasets are now live.")
