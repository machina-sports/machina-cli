"""browser_login binds one OS-assigned loopback port, advertises it, and closes it.

Offline: webbrowser.open is replaced and the only traffic is a synthetic
callback to 127.0.0.1 on the advertised port.
"""

import http.client
import socket
import threading
from urllib.parse import parse_qs, urlparse

import pytest

from machina_cli import browser_auth

SESSION_URL = "https://session.invalid"  # never contacted


@pytest.mark.parametrize(
    ("query", "status", "expected"),
    [
        ("token=fake-token", 200, "fake-token"),
        ("error=access_denied", 400, None),
        (None, None, None),  # browser never calls back -> timeout
    ],
    ids=["success", "denied", "no-callback"],
)
def test_browser_login_listener_lifecycle(monkeypatch, query, status, expected):
    binds, servers, auth_urls, statuses, threads = [], [], [], [], []

    real_bind = socket.socket.bind

    def recording_bind(self, address):
        if self.family in (socket.AF_INET, socket.AF_INET6):
            binds.append(tuple(address))
        return real_bind(self, address)

    class RecordingHTTPServer(browser_auth.HTTPServer):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            servers.append(self)

    def send_callback(port):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("GET", f"/callback?{query}")
            statuses.append(conn.getresponse().status)
        finally:
            conn.close()

    def fake_open(url, *args, **kwargs):
        auth_urls.append(url)
        if query is not None:
            callback = parse_qs(urlparse(url).query)["cli_callback"][0]
            t = threading.Thread(target=send_callback, args=(urlparse(callback).port,))
            threads.append(t)
            t.start()
        return True

    monkeypatch.setattr(socket.socket, "bind", recording_bind)
    monkeypatch.setattr(browser_auth, "HTTPServer", RecordingHTTPServer)
    monkeypatch.setattr(browser_auth.webbrowser, "open", fake_open)

    result = browser_auth.browser_login(SESSION_URL, timeout=1 if query is None else 5)

    for t in threads:
        t.join(5)
    assert result == expected
    assert statuses == ([status] if status else [])

    # One bind, port chosen by the OS.
    assert binds == [("127.0.0.1", 0)]
    (server,) = servers
    port = server.server_address[1]
    assert port != 0

    # Advertised callback is the existing localhost contract on the bound port.
    assert auth_urls == [
        f"{SESSION_URL}/clerk/sign-in?"
        + f"cli_callback=http%3A%2F%2Flocalhost%3A{port}%2Fcallback"
    ]

    # Listener explicitly closed (we still hold a reference, so not via GC).
    assert server.socket.fileno() == -1
