"""Inputs typed as key=value on the command line or at a prompt."""

import typer

from machina_cli import agent_mode
from machina_cli.theme import err


def value_of(text: str) -> str | int | bool:
    """true/false and plain whole numbers are typed; everything else stays as written.

    "007" is an ID, not the number 7, so only a number that reads back the same counts.
    """
    if text.lower() in ("true", "false"):
        return text.lower() == "true"
    if text.isascii() and text.isdigit() and (text == "0" or text[0] != "0"):
        return int(text)
    return text


def parse(params: list[str] | None) -> dict:
    """key=value pairs as a dict. Anything else ends the command before it runs."""
    values = {}
    for param in params or []:
        key, equals, text = param.partition("=")
        if not equals or not key:
            err(f"Invalid parameter '{param}'", detail="expected key=value")
            raise typer.Exit(agent_mode.EXIT_USAGE)
        values[key] = value_of(text)
    return values
