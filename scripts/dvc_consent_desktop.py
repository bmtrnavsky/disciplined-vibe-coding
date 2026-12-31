"""Approve waiting DVC consent requests from a localhost page, with no bot token.

    python scripts/dvc_consent_desktop.py [--timeout SECONDS]

A person starts this at a terminal. It binds 127.0.0.1 only, serves one
random path, rejects a foreign Host or cross-site Origin header, and accepts
decisions by POST only. It calls the same approval code as the phone card:
the destination is rechecked, a request is claimed once, and the grant is
written only after that. The printed URL is the fallback if the browser does
not open. No network leaves loopback.
"""

import argparse
import html
import secrets
import sys
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
import dvc_consent  # noqa: E402
import dvc_env  # noqa: E402

DEFAULT_TIMEOUT = 900


class DesktopHandler(BaseHTTPRequestHandler):
    """One nonce path, Host and Origin checked, POST decisions only."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send(self, status, body, content_type="text/html; charset=utf-8"):
        payload = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _page(self, body):
        return ("<!doctype html><html><head><meta charset='utf-8'>"
                "<title>DVC consent approvals</title></head><body>"
                f"{body}</body></html>")

    def _dispatch(self, method):
        port = self.server.server_address[1]
        expected_host = f"127.0.0.1:{port}"
        host = (self.headers.get("Host") or "").strip().lower()
        if host != expected_host:
            return self._send(403, "Forbidden: wrong Host header.",
                              "text/plain; charset=utf-8")
        origin = self.headers.get("Origin")
        if origin and origin.strip().rstrip("/").lower() != f"http://{expected_host}":
            return self._send(403, "Forbidden: cross-site Origin.",
                              "text/plain; charset=utf-8")
        nonce = self.server.nonce
        prefix = f"/{nonce}/"
        path = urllib.parse.urlsplit(self.path).path
        if not path.startswith(prefix):
            return self._send(404, "Not found.", "text/plain; charset=utf-8")
        rest = path[len(prefix):]
        if method == "GET":
            return self._get(rest, prefix)
        return self._post(rest, prefix)

    def _get(self, rest, prefix):
        if rest == "":
            return self._send(200, self._page(self._listing(prefix)))
        if rest in ("approve-all",) or rest.startswith("approve/") \
                or rest.startswith("deny/"):
            return self._send(405, "Decisions must be POSTed.",
                              "text/plain; charset=utf-8")
        return self._send(404, "Not found.", "text/plain; charset=utf-8")

    def _post(self, rest, prefix):
        if rest.startswith("approve/"):
            request_id = rest[len("approve/"):]
            if not dvc_consent.request_id_valid(request_id):
                return self._send(404, "Not found.", "text/plain; charset=utf-8")
            try:
                grant = dvc_consent.approve_request(
                    request_id, actor="local", via="desktop")
            except dvc_consent.RequestRefused as exc:
                return self._send(409, self._page(
                    f"<p>Not approved: {html.escape(str(exc))}</p>"))
            return self._send(200, self._page(
                f"<p>Approved {html.escape(grant['repo'])}</p>"))
        if rest.startswith("deny/"):
            request_id = rest[len("deny/"):]
            if not dvc_consent.request_id_valid(request_id):
                return self._send(404, "Not found.", "text/plain; charset=utf-8")
            try:
                used = dvc_consent.deny_request(
                    request_id, actor="local", via="desktop")
            except dvc_consent.RequestRefused as exc:
                return self._send(409, self._page(
                    f"<p>Not denied: {html.escape(str(exc))}</p>"))
            return self._send(200, self._page(
                f"<p>Denied {html.escape(used['repo'])}</p>"))
        if rest == "approve-all":
            return self._approve_all()
        return self._send(404, "Not found.", "text/plain; charset=utf-8")

    def _approve_all(self):
        requests = dvc_consent.open_requests()
        if not requests:
            return self._send(200, self._page(
                "<p>No requests waiting for approval.</p>"))
        grouped = {}
        refused = []
        for request in requests:
            where = dvc_consent._where_or_none(request["cfg"], request["workdir"])
            if where is None or dvc_consent.fingerprint(where) != request["fingerprint"]:
                dvc_consent.discard_stale(
                    request["id"], actor="local", via="desktop",
                    reason="the destination changed")
                refused.append("the destination changed; run request again")
                continue
            repo = dvc_consent.repo_path(request["workdir"])
            fp = dvc_consent.fingerprint(where)
            grouped.setdefault((repo, fp), []).append(request)
        approved = []
        for (repo, fingerprint), members in grouped.items():
            allow = dvc_consent.combine_allow(
                [item.get("allow", []) for item in members])
            result = dvc_consent.approve_group(
                {"repo": repo, "fingerprint": fingerprint, "allow": allow,
                 "request_ids": [item["id"] for item in members]},
                actor="local", via="desktop")
            if result.get("grant") is not None:
                approved.append(repo)
            for item in result.get("refused", []):
                refused.append(item.get("reason") or "refused")
        parts = [f"<p>Approved {len(approved)} repo(s).</p>"]
        if refused:
            parts.append("<p>Refused: " + html.escape("; ".join(refused)) + "</p>")
        return self._send(200, self._page("".join(parts)))

    def _listing(self, prefix):
        requests = dvc_consent.open_requests()
        if not requests:
            return "<h1>DVC consent approvals</h1><p>No requests waiting for approval.</p>"
        by_repo = {}
        for request in requests:
            by_repo.setdefault(request["repo"], []).append(request)
        parts = ["<h1>DVC consent approvals</h1>"]
        if len(requests) > 1:
            parts.append(
                f"<form method='post' action='{prefix}approve-all'>"
                "<button type='submit'>Approve all</button></form>")
        for repo, items in by_repo.items():
            parts.append(f"<h2>{html.escape(repo)}</h2>")
            for request in items:
                rid = html.escape(request["id"])
                terms = html.escape(request["terms"])
                parts.append(
                    f"<section><pre>{terms}</pre>"
                    f"<form method='post' action='{prefix}approve/{rid}'>"
                    "<button type='submit'>Approve</button></form>"
                    f"<form method='post' action='{prefix}deny/{rid}'>"
                    "<button type='submit'>Deny</button></form></section>")
        return "".join(parts)

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > 0:
            self.rfile.read(length)
        self._dispatch("POST")


def create_server(host="127.0.0.1"):
    """Return (server, url) with one random one-time path."""
    nonce = secrets.token_urlsafe(16)
    server = ThreadingHTTPServer((host, 0), DesktopHandler)
    server.daemon_threads = True
    server.nonce = nonce
    port = server.server_address[1]
    url = f"http://{host}:{port}/{nonce}/"
    return server, url


def _guard_refusal():
    program = dvc_env.agent_program()
    if program:
        return (f"approval is for a person. This was started by {program}; "
                "agents must not approve. Run this yourself in a terminal.")
    if not dvc_consent._at_a_terminal():
        return ("approval is for a person. Run this yourself in a terminal; "
                "an agent or script cannot.")
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Approve waiting DVC consent requests on this computer")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT,
                        help=f"close after this many seconds (default {DEFAULT_TIMEOUT})")
    args = parser.parse_args(argv)
    refusal = _guard_refusal()
    if refusal:
        print(f"BLOCKED: {refusal}", file=sys.stderr)
        return 2
    server, url = create_server()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    print(url, flush=True)
    try:
        webbrowser.open(url)
    except Exception:
        pass  # the printed URL is the fallback
    deadline = time.time() + max(0.0, args.timeout)
    try:
        while time.time() < deadline:
            if not dvc_consent.open_requests():
                break
            time.sleep(0.1)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
