"""The machine-readable contract behind ``--json``.

An agent driving the CLI has no terminal to read and no human to answer a
prompt. When ``--json`` (or ``-j``, or ``MACHINA_OUTPUT=json``) is present, a
command run follows four rules:

1. **Stdout carries JSON only.** Commands with a structured result print it as
   one JSON document (streams print one document per line). Everything meant
   for a person -- status lines, tables, spinners, hints -- goes to stderr.
2. **Every command answers in JSON.** A command that has no structured result
   prints ``{"ok": true, "command": ..., "messages": [...]}``; any failure that
   did not already print a JSON document prints an error envelope:
   ``{"ok": false, "command": ..., "exit_code": N, "error": {"type", "message",
   "detail", "fix"}}``.
3. **The exit code says what happened** (see ``EXIT_*`` below and README).
4. **Nothing waits for input.** Commands that would prompt fail with
   ``EXIT_USAGE`` and name the flag to pass instead (see ``ui.require_terminal``).

Every command accepts ``--json``: for the few that have no ``--json`` option of
their own, the flag is consumed here and the envelope above is the result.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any, TextIO

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_AUTH = 77  # sysexits EX_NOPERM; 2 and 3 already mean partial/unknown for runs
EXIT_INTERRUPTED = 130

_ERROR_TYPES = {
    EXIT_USAGE: "usage",
    EXIT_AUTH: "auth_required",
    EXIT_INTERRUPTED: "interrupted",
}

_JSON_FLAGS = ("--json", "-j")

_state: dict[str, Any] = {}


def _reset() -> None:
    _state.clear()
    _state.update(json=False, stdout=None, emitted=False, events=[], error=None)


_reset()


def json_requested(argv: list[str], environ: dict[str, str] | None = None) -> bool:
    env = os.environ if environ is None else environ
    if env.get("MACHINA_OUTPUT", "").strip().lower() == "json":
        return True
    return any(arg in _JSON_FLAGS for arg in argv)


def active() -> bool:
    """True while a command runs under the ``--json`` contract."""
    return bool(_state["json"])


def write_json(value: Any) -> None:
    """Print one JSON document to the real stdout."""
    out: TextIO = _state["stdout"] or sys.stdout
    out.write(json.dumps(value, ensure_ascii=False, default=str) + "\n")
    out.flush()
    _state["emitted"] = True


def record(level: str, message: str, detail: str | None = None) -> None:
    """Keep what the command told the person, for the JSON envelope."""
    if not _state["json"]:
        return
    event = {"level": level, "message": message}
    if detail:
        event["detail"] = detail
    _state["events"].append(event)
    if level == "err":
        _state["error"] = {"message": message, "detail": detail, "fix": None}


def record_fix(message: str, command: str) -> None:
    """Attach the suggested next command to the last error or warning."""
    if not _state["json"]:
        return
    target = _state["error"]
    if target is None and _state["events"]:
        target = _state["events"][-1]
    if target is not None:
        target["fix"] = command


def _resolve(root, argv: list[str]):
    """The command an argv points at, and the path of names that reached it."""
    node, path = root, []
    for token in argv:
        commands = getattr(node, "commands", None)
        if not commands or token not in commands:
            break
        node = commands[token]
        path.append(token)
    return node, path


def _accepts_json(command) -> bool:
    for param in getattr(command, "params", []):
        if getattr(param, "param_type_name", "") == "option" and "--json" in param.opts:
            return True
    return False


def _strip_json_flags(argv: list[str]) -> list[str]:
    return [arg for arg in argv if arg not in _JSON_FLAGS]


def _error_from_exception(exc: BaseException) -> dict[str, Any]:
    import httpx

    if isinstance(exc, httpx.TransportError):
        from machina_cli.client import transport_failure

        message, detail = transport_failure(exc)
        return {"message": message, "detail": detail, "fix": None}
    formatter = getattr(exc, "format_message", None)
    message = formatter() if callable(formatter) else str(exc) or type(exc).__name__
    return {"message": message, "detail": None, "fix": None}


def run(root, argv: list[str]) -> int:
    """Run one CLI invocation under the ``--json`` contract; return its exit code."""
    _reset()
    command, path = _resolve(root, argv)
    if not path:
        _state["json"] = True
        _state["error"] = {
            "message": "no command given",
            "detail": None,
            "fix": "machina --help",
        }
        try:
            return _finish([], EXIT_USAGE)
        finally:
            _reset()

    # `machina sports …` runs the sports-skills CLI, which prints JSON on its own.
    if path[0] == "sports":
        return _invoke(root, argv)

    if not _accepts_json(command):
        argv = _strip_json_flags(argv)
    elif "--json" not in argv and "-j" not in argv:
        argv = [*argv, "--json"]  # MACHINA_OUTPUT=json

    real_stdout = sys.stdout
    _state.update(json=True, stdout=real_stdout)
    sys.stdout = sys.stderr  # anything not written through write_json is for a person
    try:
        code = _invoke(root, argv)
        return _finish(path, code)
    finally:
        sys.stdout = real_stdout
        _reset()  # the contract ends with this run (tests and the REPL run several)


def _invoke(root, argv: list[str]) -> int:
    try:
        result = root.main(args=argv, prog_name="machina", standalone_mode=False)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else EXIT_ERROR)
    except KeyboardInterrupt:
        code = EXIT_INTERRUPTED
    except Exception as exc:
        exit_code = getattr(exc, "exit_code", None)
        name = type(exc).__name__
        if name == "Abort":
            code = EXIT_INTERRUPTED
        elif isinstance(exit_code, int) and hasattr(exc, "format_message"):
            code = exit_code  # click usage / parameter errors (2)
        else:
            code = EXIT_ERROR
        if _state["json"] and _state["error"] is None:
            _state["error"] = _error_from_exception(exc)
            if code == EXIT_ERROR and not hasattr(exc, "format_message") and name != "Abort":
                _state["error"]["detail"] = _state["error"]["detail"] or name
    else:
        code = result if isinstance(result, int) else EXIT_OK
    return code


def _finish(path: list[str], code: int) -> int:
    if _state["emitted"]:
        return code
    command = " ".join(path) or None
    if code == EXIT_OK:
        messages = [e for e in _state["events"] if e["level"] != "err"]
        write_json({"ok": True, "command": command, "messages": messages})
        return code
    error = dict(_state["error"] or {"message": "command failed", "detail": None, "fix": None})
    error.setdefault("fix", None)
    error["type"] = _ERROR_TYPES.get(code, "error")
    write_json({"ok": False, "command": command, "exit_code": code, "error": error})
    return code
