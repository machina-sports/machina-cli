"""Configuration commands."""

import re

import typer
from rich.text import Text

from machina_cli import agent_mode
from machina_cli.config import DEFAULT_CONFIG, get_config, load_config, set_config
from machina_cli.theme import ACCENT, MUTED, err, fix
from machina_cli.ui import cell, console, make_table

app = typer.Typer(help="Configuration management")

# Keys whose values are secrets and must never be printed in bulk output.
_SECRET_KEY = re.compile(r"(api[_-]?key|token|secret|password)", re.IGNORECASE)


# What `config set` accepts: every setting, and the names `use` stores with the IDs.
_KEYS = (*DEFAULT_CONFIG, "default_organization_name", "default_project_name")


def _redact(config: dict) -> dict:
    """Mask secret-looking values so bulk config output never leaks credentials."""
    return {k: ("***redacted***" if v and _SECRET_KEY.search(k) else v) for k, v in config.items()}


@app.command("set")
def config_set(
    key: str = typer.Argument(..., help="Configuration key"),
    value: str = typer.Argument(..., help="Configuration value"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Output as JSON"),
):
    """Set a configuration value."""
    if key not in _KEYS:
        # The value is not repeated: it may be a key or token meant for `login`.
        err(f"Unknown setting '{key}'", detail=f"known: {', '.join(_KEYS)}")
        if _SECRET_KEY.search(key):
            fix("sign in with a key using", "machina login --api-key <key>")
        raise typer.Exit(agent_mode.EXIT_USAGE)
    set_config(key, value)
    if json_output:
        agent_mode.write_json({"key": key, "value": value})
        return
    console.print(Text.assemble(("  " + key, ACCENT), (" = ", MUTED), (str(value), "bold")))


@app.command("get")
def config_get(
    key: str = typer.Argument(..., help="Configuration key"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Output as JSON"),
    reveal: bool = typer.Option(False, "--reveal", help="Show secret values (masked by default)"),
):
    """Get a configuration value."""
    value = get_config(key)
    if value is None:
        if json_output:
            agent_mode.write_json({"key": key, "value": None, "error": "key not found"})
            raise typer.Exit(1)
        err(f"Key '{key}' not found.")
        raise typer.Exit(agent_mode.EXIT_ERROR)
    if value and not reveal and _SECRET_KEY.search(key):
        value = "***redacted***"
    if json_output:
        agent_mode.write_json({"key": key, "value": value})
        return
    console.print(f"[bold]{key}[/bold] = {value}")


@app.command("list")
def config_list(
    json_output: bool = typer.Option(False, "--json", "-j", help="Output as JSON"),
):
    """List all configuration values."""
    config = _redact(load_config())

    if json_output:
        agent_mode.write_json(config)
        return

    table = make_table("Configuration", expand=True)
    table.add_column("Key", ratio=2, overflow="ellipsis")
    table.add_column("Value", ratio=3, overflow="fold")

    for key, value in sorted(config.items()):
        table.add_row(
            cell(key, style="bold"),
            cell(value, empty="<empty>", style="" if value else "dim"),
        )

    console.print(table)
