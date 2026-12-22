"""HTTP client for Machina Core API."""

import httpx
from rich.console import Console

from machina_cli import agent_mode
from machina_cli.config import get_api_url, get_credential, resolve_auth_token
from machina_cli.theme import err, fix, warn

console = Console(stderr=True)

TIMEOUT = 30.0


def transport_failure(exc: httpx.TransportError) -> tuple[str, str | None]:
    """One line for a request that got no usable answer, plus what to check next."""
    host = exc.request.url.host if getattr(exc, "_request", None) else "the server"
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
        return f"Cannot reach {host}. Check your connection.", None
    detail = None
    if getattr(exc, "_request", None) and exc.request.method != "GET":
        detail = "the request may still have gone through, so check before retrying"
    if isinstance(exc, httpx.TimeoutException):
        return f"{host} did not answer in time.", detail
    return f"The connection to {host} was lost ({type(exc).__name__}).", detail


class MachinaClient:
    """HTTP client that handles authentication and error formatting."""

    def __init__(self, api_url: str | None = None):
        self.api_url = (api_url or get_api_url()).rstrip("/")

    def _headers(self) -> dict:
        header_name, token = resolve_auth_token()
        headers = {"Content-Type": "application/json"}
        if header_name and token:
            headers[header_name] = token
        else:
            err("Not authenticated.")
            fix("sign in with", "machina login")
            raise SystemExit(agent_mode.EXIT_AUTH)
        return headers

    def _handle_response(self, response: httpx.Response, quiet: bool = False) -> dict:
        data = {}
        readable = True
        try:
            data = response.json()
        except Exception:
            readable = not response.content

        # Extract error message from response body if available
        error_msg = ""
        if isinstance(data, dict):
            error = data.get("error", {})
            if isinstance(error, dict):
                error_msg = error.get("message", "")
            elif isinstance(error, str):
                error_msg = error

        def emit(message: str, *, remedy: tuple[str, str] | None = None):
            """Report one API failure, unless the caller asked for quiet."""
            if quiet:
                return
            err(message)
            if remedy:
                fix(*remedy)

        if response.status_code == 401:
            emit(
                error_msg or "Session expired.",
                remedy=("sign in again with", "machina login"),
            )
            raise SystemExit(1)
        if response.status_code == 403:
            emit(error_msg or "Permission denied.")
            raise SystemExit(1)
        if response.status_code == 404:
            emit(error_msg or "Resource not found.")
            raise SystemExit(1)
        if response.status_code >= 500:
            emit(error_msg or "Server error. Try again later.")
            raise SystemExit(1)

        if not 200 <= response.status_code < 300:
            emit(error_msg or f"Request rejected (HTTP {response.status_code}).")
            raise SystemExit(1)
        if not readable:
            emit(
                f"Unexpected answer from {self.api_url}: not JSON. Check the API address.",
            )
            raise SystemExit(1)

        if isinstance(data, dict) and data.get("status") in ("error", False):
            emit(error_msg or "Unknown error.")
            raise SystemExit(1)

        return data

    def _request(self, method: str, path: str, **kwargs) -> dict:
        """Execute a request, optionally falling back from API key to session token on 5xx."""
        url = f"{self.api_url}/{path.lstrip('/')}"
        skip_auth = kwargs.pop("skip_auth", False)
        allow_fallback = kwargs.pop("allow_fallback", True)
        quiet = kwargs.pop("quiet", False)
        headers = {"Content-Type": "application/json"} if skip_auth else self._headers()
        try:
            with httpx.Client(timeout=TIMEOUT) as client:
                response = getattr(client, method)(url, headers=headers, **kwargs)

                # A 5xx while sending an API key is ambiguous: the key may be invalid,
                # the endpoint may not accept API-key auth (it 500s instead of 401), or
                # the server may simply be faulting. Fall back to the session token for
                # THIS request only — never delete the stored key on a 5xx (that would
                # silently discard a possibly-valid key, e.g. during `login --api-key`).
                if allow_fallback and response.status_code >= 500 and headers.get("X-Api-Token"):
                    session = get_credential("session_token")
                    if session:
                        retry_headers = {k: v for k, v in headers.items() if k != "X-Api-Token"}
                        retry_headers["X-Session-Token"] = session
                        retry = getattr(client, method)(url, headers=retry_headers, **kwargs)
                        if retry.status_code < 500:
                            if not quiet:
                                warn(
                                    "API key not accepted by the server here.",
                                    detail="used your session token for this request",
                                )
                            response = retry

                return self._handle_response(response, quiet=quiet)
        except httpx.ConnectError:
            if not quiet:
                err(f"Cannot reach Machina API at {self.api_url}. Check your connection.")
            raise SystemExit(1)
        except httpx.RemoteProtocolError as exc:
            # e.g. Core answering `HTTP/1.1 0 DATA_REQUIRED` (a string error code used
            # as the status). The request reached the API and was refused, so say so
            # instead of dumping a traceback.
            if not quiet:
                err(
                    f"Machina API sent a malformed response, so the request was refused ({path}).",
                    detail=str(exc)[:120],
                )
            raise SystemExit(1)

    def get(
        self,
        path: str,
        params: dict | None = None,
        allow_fallback: bool = True,
        quiet: bool = False,
    ) -> dict:
        return self._request("get", path, params=params, allow_fallback=allow_fallback, quiet=quiet)

    def post(
        self,
        path: str,
        json_data: dict | None = None,
        skip_auth: bool = False,
        allow_fallback: bool = True,
        quiet: bool = False,
    ) -> dict:
        return self._request(
            "post",
            path,
            json=json_data or {},
            skip_auth=skip_auth,
            allow_fallback=allow_fallback,
            quiet=quiet,
        )

    def delete(self, path: str, allow_fallback: bool = True, quiet: bool = False) -> dict:
        return self._request("delete", path, allow_fallback=allow_fallback, quiet=quiet)
