"""Authentication commands: login, logout, whoami."""

import typer
from rich.console import Console
from rich.panel import Panel

from machina_cli import agent_mode
from machina_cli.client import MachinaClient
from machina_cli.config import (
    clear_credentials,
    get_config,
    resolve_auth_token,
    store_credential,
)
from machina_cli.theme import err, fix, interactive, ok, require_terminal, warn

app = typer.Typer(help="Authentication commands")
console = Console()

DEFAULT_SESSION_URL = "https://session.machina.gg"


def _handle_mfa_challenge(client: "MachinaClient", data: dict) -> str | None:
    """Handle MFA challenge during username/password login."""
    challenge_token = data.get("mfa_challenge_token", "")
    methods = data.get("mfa_methods", [])

    warn("Two-factor authentication required.")
    require_terminal(
        "A two-factor code", "machina login --api-key <key>", "sign in without a terminal with"
    )
    console.print(f"Available methods: {', '.join(methods)}")

    # Determine method
    if len(methods) == 1:
        method = methods[0]
    else:
        method = typer.prompt("Method (totp/backup_code)", default="totp")

    if method == "totp":
        code = typer.prompt("Enter the 6-digit code from your authenticator app")
    else:
        code = typer.prompt("Enter your backup code")

    result = client.post(
        "mfa/verify",
        {
            "mfa_challenge_token": challenge_token,
            "code": code,
            "method": method,
        },
        skip_auth=True,
    )

    return result.get("data", {}).get("token")


def do_login(
    api_key: str | None = None,
    username: str | None = None,
    password: str | None = None,
    with_credentials: bool = False,
    browser: bool = False,
):
    """
    Core login logic with 3 modes:
    1. --api-key: store API key directly (for CI/CD and scripts)
    2. Default: browser-based Clerk auth (magic link / SSO)
    3. --with-credentials: username/password fallback (dev/internal)
    """
    # Mode 1: API key
    if api_key:
        store_credential("api_key", api_key)
        ok("API key stored.")

        # Best-effort identity. CRITICAL: allow_fallback=False so a 5xx never swaps in
        # the session token (which would report the wrong identity), and the key is
        # NEVER cleared on failure — verification is informational only. quiet=True so
        # we own the messaging instead of leaking raw error lines. A 5xx here is
        # commonly the server faulting on API-key auth, not a bad key.
        client = MachinaClient()
        label = ""
        try:
            data = (
                client.get("login/session", allow_fallback=False, quiet=True).get("data", {}) or {}
            )
            label = data.get("name") or data.get("email") or ""
        except SystemExit:
            try:
                orgs = (
                    client.post(
                        "user/organizations/search",
                        {"filters": {}, "page": 1, "page_size": 1, "sorters": ["name", 1]},
                        allow_fallback=False,
                        quiet=True,
                    ).get("data", [])
                    or []
                )
                if orgs:
                    label = orgs[0].get("organization_name") or orgs[0].get("name") or ""
            except SystemExit:
                label = ""

        if label:
            console.print(f"Authenticated as [bold]{label}[/bold]")
        else:
            warn(
                "Key stored, but the server did not confirm it.",
                detail="the auth endpoints may not accept API keys, or returned an error",
            )
            fix("the key is kept — try it with", "machina whoami")
        return

    # Mode 3: Username/password (explicit flag)
    if with_credentials:
        if not username:
            require_terminal("The username", "--username <name> --password <password>", "pass")
            username = typer.prompt("Username")
        if not password:
            require_terminal("The password", "--password <password>", "pass")
            password = typer.prompt("Password", hide_input=True)

        client = MachinaClient()
        result = client.post("login", {"username": username, "password": password}, skip_auth=True)

        data = result.get("data", {})

        # Handle MFA challenge
        if data.get("mfa_required"):
            token = _handle_mfa_challenge(client, data)
        else:
            token = data.get("token")

        if not token:
            err("Login failed: no token received.")
            raise typer.Exit(1)

        store_credential("session_token", token)
        ok("Login successful.")
        return

    # Mode 2: Browser-based Clerk auth (default). It waits for someone to finish
    # signing in, so without a terminal it only runs when asked for by name.
    if not browser and not interactive():
        err("Browser sign-in waits for a person, and there is no terminal here.")
        fix("pass", "--api-key <key>  (or --browser to open it and wait)")
        raise SystemExit(agent_mode.EXIT_USAGE)

    from machina_cli.browser_auth import browser_login

    session_url = get_config("session_url") or DEFAULT_SESSION_URL

    token = browser_login(session_url)
    if token:
        store_credential("session_token", token)
        ok("Login successful.")

        # Try to show who logged in
        client = MachinaClient()
        try:
            result = client.get("login/session")
            user_data = result.get("data", {})
            name = user_data.get("name", "")
            email = user_data.get("email", "")
            if name or email:
                console.print(f"Authenticated as [bold]{name or email}[/bold]")
        except SystemExit:
            pass
    else:
        raise typer.Exit(1)


@app.command()
def login(
    api_key: str | None = typer.Option(
        None, "--api-key", "-k", help="Authenticate with an API key"
    ),
    with_credentials: bool = typer.Option(
        False, "--with-credentials", help="Use username/password instead of browser"
    ),
    username: str | None = typer.Option(
        None, "--username", "-u", help="Username (requires --with-credentials)"
    ),
    password: str | None = typer.Option(
        None, "--password", "-p", help="Password (requires --with-credentials)"
    ),
    browser: bool = typer.Option(
        False, "--browser", help="Open the browser sign-in even without a terminal, and wait"
    ),
):
    """Log in and return to your shell.

    Default: opens browser for Clerk authentication (magic link / SSO).
    Use --api-key for CI/CD, or --with-credentials for username/password.

    Same implementation and same flags as `machina login`; that one opens the
    interactive session afterwards, this one does not. Prefer this in scripts.
    """
    do_login(
        api_key=api_key,
        username=username,
        password=password,
        with_credentials=with_credentials,
        browser=browser,
    )


@app.command()
def logout():
    """Clear stored credentials and optionally clear browser session."""
    clear_credentials()
    ok("Local credentials cleared.")

    # Open browser logout to clear session cookies (Clerk + machina session)
    session_url = get_config("session_url") or "https://session.machina.gg"
    import webbrowser

    console.print("[dim]Opening browser to clear session cookies...[/dim]")
    webbrowser.open(f"{session_url}/logout")
    ok("Logged out completely.")


@app.command("clear-session")
def clear_session():
    """Nuclear option: clear ALL local credentials, project tokens, and browser cookies.

    Use when staging login is stuck in a loop or cookies are stale.
    """
    # Clear all stored credentials
    clear_credentials()
    ok("All local credentials cleared.")

    # Open browser to clear session cookies on the SESSION app
    session_url = get_config("session_url") or "https://session.machina.gg"
    import webbrowser

    console.print("[dim]Opening browser to clear server-side cookies...[/dim]")
    webbrowser.open(f"{session_url}/logout")

    console.print()
    console.print(
        "[bold]Session fully cleared.[/bold] Run [bold #FF5C1F]machina login[/bold #FF5C1F] to re-authenticate."
    )


@app.command()
def whoami(
    json_output: bool = typer.Option(False, "--json", "-j", help="Output as JSON"),
):
    """Show current authenticated user info."""
    header_name, token = resolve_auth_token()

    if not token:
        if json_output:
            agent_mode.write_json({"authenticated": False, "error": "not authenticated"})
        else:
            warn("Not authenticated.")
            fix("sign in with", "machina login")
        raise typer.Exit(agent_mode.EXIT_AUTH)

    client = MachinaClient()
    try:
        result = client.get("login/session")
    except SystemExit:
        # MachinaClient raises SystemExit on HTTP/connection errors (detail on stderr);
        # in --json mode surface a parseable error on stdout instead of swallowing it.
        if json_output:
            agent_mode.write_json({"authenticated": False, "error": "session lookup failed"})
            raise typer.Exit(1) from None
        raise
    user_data = result.get("data", {})

    auth_method = "API Key" if header_name == "X-Api-Token" else "Session Token"

    if json_output:
        agent_mode.write_json(
            {
                "authenticated": True,
                "name": user_data.get("name"),
                "email": user_data.get("email"),
                "user_id": user_data.get("_id", user_data.get("id")),
                "auth_method": auth_method,
            }
        )
        return

    console.print(
        Panel.fit(
            f"[bold]Name:[/bold] {user_data.get('name', 'N/A')}\n"
            f"[bold]Email:[/bold] {user_data.get('email', 'N/A')}\n"
            f"[bold]User ID:[/bold] {user_data.get('_id', user_data.get('id', 'N/A'))}\n"
            f"[bold]Auth:[/bold] {auth_method}",
            title="Current User",
        )
    )
