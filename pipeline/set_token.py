"""Store the Paperless API token in the OS keyring (Windows Credential Manager, macOS Keychain,
Linux Secret Service: encrypted by the OS for the current user; headless Linux has none, use the
PAPERLESS_TOKEN environment variable there).

Usage: python -m pipeline.set_token             (prompts, input hidden)
       python -m pipeline.set_token --from-env  (moves PAPERLESS_TOKEN out of .env, deletes that line)

`SetupForm` backs the MCP `setup` tool: a one-shot page on 127.0.0.1 that asks for the local and
remote Paperless address (written to .env) and the token, so the token never passes through the
agent or its transcript.
"""
import getpass
import html
import os
import re
import secrets
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import keyring
import requests
from dotenv import set_key

from pipeline.config import KEYRING_SERVICE, KEYRING_USER, _reachable

ENV = Path(".env")
LINE = re.compile(r"^PAPERLESS_TOKEN=(.*)\r?\n?", re.M)


def has_encrypted_keyring() -> bool:
    """Windows Credential Manager, macOS Keychain, Linux Secret Service (a desktop session with
    GNOME Keyring/KWallet). Headless Linux has none: keyring then falls back to its fail/plaintext
    backends (priority < 1), and the token belongs in the PAPERLESS_TOKEN environment variable."""
    return getattr(keyring.get_keyring(), "priority", 0) >= 1


def store(token: str) -> None:
    if not has_encrypted_keyring():
        raise RuntimeError(f"no encrypted OS keyring available (backend {type(keyring.get_keyring()).__name__})")
    keyring.set_password(KEYRING_SERVICE, KEYRING_USER, token)
    if keyring.get_password(KEYRING_SERVICE, KEYRING_USER) != token:
        raise RuntimeError("keyring write did not read back")


def check(url: str, token: str) -> str | None:
    """None if Paperless at `url` accepts `token`, else the reason."""
    try:
        r = requests.get(f"{url}/api/documents/", params={"page_size": 1}, timeout=(10, 30),
                         headers={"Authorization": f"Token {token}", "Accept": "application/json"})
    except requests.RequestException as e:
        return f"Paperless at {url} not reachable: {type(e).__name__}"
    return None if r.ok else f"Paperless at {url} answered HTTP {r.status_code}"


PAGE = """<!doctype html><meta charset=utf-8><title>Paperless setup</title>
<body style="font-family:sans-serif;max-width:34em;margin:3em auto">
<h2>Paperless pipeline setup</h2><p>{msg}</p>{form}</body>"""
FORM = """<form method=post>
<p><label>Local address (used when its port answers)<br>
<input name=local value="{local}" placeholder="http://localhost:8000" style="width:100%"></label></p>
<p><label>Remote address (fallback, e.g. over VPN or the internet)<br>
<input name=remote value="{remote}" placeholder="https://paperless.example.org" style="width:100%"></label></p>
<p><label>API token (Paperless: My Profile &rarr; API Auth Token){keep}<br>
<input name=token type=password autocomplete=off style="width:100%"></label></p>
<p><button>Check and save</button></p></form>"""


def _clean_url(value: str) -> str:
    value = value.strip().rstrip("/")
    u = urlparse(value)
    if value and (u.scheme not in ("http", "https") or not u.hostname):
        raise ValueError(f"not an http(s) address: {value!r}")
    return value


def save(local: str, remote: str, token: str) -> None:
    """Validate and persist the setup: addresses to .env, token (if given) to the keyring.
    Raises ValueError/RuntimeError with a message for the user, saving nothing."""
    local, remote = _clean_url(local), _clean_url(remote)
    if not (local or remote):
        raise ValueError("give at least one address")
    url = local if local and _reachable(local) else remote or local
    token = token.strip() or keyring.get_password(KEYRING_SERVICE, KEYRING_USER) or ""
    if not token:
        raise ValueError("no token stored yet, paste one")
    problem = check(url, token)
    if problem:
        raise RuntimeError(problem)
    store(token)
    ENV.touch()
    for key, value in (("PAPERLESS_URL_LOCAL", local), ("PAPERLESS_URL_REMOTE", remote)):
        set_key(ENV, key, value, quote_mode="never")
        os.environ[key] = value  # this process (the MCP server) too, not only later ones


class SetupForm:
    """One-shot setup page on 127.0.0.1. `url` has a random secret path, so other local
    processes can't post values of their choosing. `wait()` returns once a setup was saved."""

    def __init__(self):
        secret = secrets.token_urlsafe(16)
        done = self.done = threading.Event()
        has_token = bool(keyring.get_password(KEYRING_SERVICE, KEYRING_USER))

        class Handler(BaseHTTPRequestHandler):
            def _page(self, msg: str, form: bool = True, status: int = 200):
                fields = {"local": os.environ.get("PAPERLESS_URL_LOCAL", ""),
                          "remote": os.environ.get("PAPERLESS_URL_REMOTE", ""),
                          "keep": " - leave empty to keep the stored one" if has_token else ""}
                body = PAGE.format(msg=msg, form=FORM.format(**{k: html.escape(v) for k, v in fields.items()})
                                   if form else "")
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(body.encode())

            def do_GET(self):
                if self.path != f"/{secret}":
                    return self._page("Not found.", form=False, status=404)
                self._page("Addresses go to .env, the token straight into the OS keyring.")

            def do_POST(self):
                if self.path != f"/{secret}" or done.is_set():
                    return self._page("Not found.", form=False, status=404)
                data = parse_qs(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode())
                try:
                    save(*(data.get(k, [""])[0] for k in ("local", "remote", "token")))
                except (ValueError, RuntimeError) as e:
                    return self._page(f"Nothing saved: {html.escape(str(e))}. Try again.")
                done.set()
                self._page("Checked against Paperless and saved. You can close this tab.", form=False)

            def log_message(self, *args):  # stdout/stderr of an MCP server: keep quiet
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/{secret}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def wait(self, timeout: float) -> bool:
        try:
            return self.done.wait(timeout)
        finally:
            self.server.shutdown()
            self.server.server_close()


if __name__ == "__main__":
    if "--from-env" in sys.argv:
        text = ENV.read_text(encoding="utf-8")
        m = LINE.search(text)
        token = m.group(1).strip() if m else ""
        if not token:
            sys.exit("no PAPERLESS_TOKEN value in .env")
        store(token)
        ENV.write_text(LINE.sub("", text, count=1), encoding="utf-8")
    else:
        store(getpass.getpass("Paperless API token: ").strip())
    print("token stored in the OS keyring")
