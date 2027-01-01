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
import os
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


MAX_FORM_BYTES = 65536
MAX_SNAPSHOTS = 16


def _stored_request_id(submitted):
    """Return the waiting request ID that equals ``submitted``, or refuse.

    The returned ID is read from DVC's own folder, so text sent by a browser is
    only compared, never used to build a file path.
    """
    for path in dvc_consent.pending_dir().glob("*.json"):
        if path.stem == submitted:
            return path.stem
    raise dvc_consent.RequestRefused(dvc_consent.ALREADY_ANSWERED_TEXT)


def _snapshot_entry(request):
    """Capture the exact identity and terms of one displayed request."""
    return {
        "id": request["id"],
        "repo": request["repo"],
        "fingerprint": request["fingerprint"],
        "allow": dvc_consent.normalize_allow(request.get("allow", [])),
        "terms": request["terms"],
    }


def _store_snapshot(server, snapshot):
    """Save one rendered page snapshot under a random token on the server."""
    if server is None or not hasattr(server, "snapshots"):
        return ""
    token = secrets.token_urlsafe(12)
    lock = getattr(server, "snapshot_lock", None)
    if lock is None:
        lock = threading.Lock()
        server.snapshot_lock = lock
    with lock:
        server.snapshots[token] = snapshot
        while len(server.snapshots) > MAX_SNAPSHOTS:
            oldest = next(iter(server.snapshots))
            del server.snapshots[oldest]
    return token


def _pop_snapshot(server, token):
    """Fetch and consume a rendered page snapshot token, or return None."""
    if not token or server is None or not hasattr(server, "snapshots"):
        return None
    lock = getattr(server, "snapshot_lock", None)
    if lock is None:
        return server.snapshots.pop(token, None)
    with lock:
        return server.snapshots.pop(token, None)


def _matches_snapshot(request, entry):
    """True when the pending request still matches what the page showed."""
    return (
        request["id"] == entry["id"]
        and request["fingerprint"] == entry["fingerprint"]
        and dvc_consent.normalize_allow(request.get("allow", [])) == entry["allow"]
        and request["terms"] == entry["terms"]
        and os.path.normcase(dvc_consent.repo_path(request["workdir"]))
        == os.path.normcase(entry["repo"])
    )


class DesktopHandler(BaseHTTPRequestHandler):
    """One nonce path, Host and Origin checked, POST decisions only."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send(self, status, body, content_type="text/html; charset=utf-8"):
        """Send an HTTP response with no-store and DENY framing headers; ignore disconnects."""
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
        """Wrap an HTML body fragment in the local consent page shell."""
        return ("<!doctype html><html><head><meta charset='utf-8'>"
                "<title>DVC consent approvals</title></head><body>"
                f"{body}</body></html>")

    def _dispatch(self, method):
        """Route GET/POST requests under the nonce prefix; refuse bad Host, Origin, or path."""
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
        """Serve the approval listing page; refuse GET on decision paths with 405."""
        if rest == "":
            return self._send(200, self._page(self._listing(prefix)))
        if rest in ("approve-all",) or rest.startswith("approve/") \
                or rest.startswith("deny/"):
            return self._send(405, "Decisions must be POSTed.",
                              "text/plain; charset=utf-8")
        return self._send(404, "Not found.", "text/plain; charset=utf-8")

    def _post(self, rest, prefix):
        """Handle one POST approve, deny, or snapshot-bound approve-all request."""
        if rest.startswith("approve/"):
            submitted = rest[len("approve/"):]
            if not dvc_consent.request_id_valid(submitted):
                return self._send(404, "Not found.", "text/plain; charset=utf-8")
            try:
                request_id = _stored_request_id(submitted)
                grant = dvc_consent.approve_request(
                    request_id, actor="local", via="desktop")
            except dvc_consent.LookupUnavailable as exc:
                return self._send(503, self._page(
                    f"<p>Not approved: {html.escape(str(exc))}</p>"))
            except dvc_consent.RequestRefused as exc:
                return self._send(409, self._page(
                    f"<p>Not approved: {html.escape(str(exc))}</p>"))
            return self._send(200, self._page(
                f"<p>Approved {html.escape(grant['repo'])}</p>"))
        if rest.startswith("deny/"):
            submitted = rest[len("deny/"):]
            if not dvc_consent.request_id_valid(submitted):
                return self._send(404, "Not found.", "text/plain; charset=utf-8")
            try:
                request_id = _stored_request_id(submitted)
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

    def _take_approve_all_snapshot(self):
        """Return the displayed snapshot for this approve-all request, or None."""
        form = getattr(self, "_form", None) or {}
        if "snapshot" in form:
            token = (form.get("snapshot") or [""])[0]
            return _pop_snapshot(getattr(self, "server", None), token)
        displayed = getattr(self, "_displayed_snapshot", None)
        if displayed is not None:
            self._displayed_snapshot = None
            return displayed
        return None

    def _collect_snapshot_groups(self, snapshot):
        """Group still-matching snapshot entries by real repo and fingerprint."""
        grouped = {}
        refused = []
        for entry in snapshot:
            request_id = entry["id"]
            pending_path = dvc_consent.pending_dir() / f"{request_id}.json"
            used_path = dvc_consent.used_dir() / f"{request_id}.json"
            if used_path.exists() or not pending_path.is_file():
                refused.append("a displayed request was already answered")
                continue
            request = dvc_consent._read_request(pending_path)
            if request is None or not _matches_snapshot(request, entry):
                refused.append("displayed terms changed; refresh and try again")
                continue
            try:
                where = dvc_consent._read_destination(request["cfg"], request["workdir"])
            except dvc_consent.LookupUnavailable:
                refused.append(dvc_consent.HERMES_UNAVAILABLE_TEXT)
                continue
            if dvc_consent.fingerprint(where) != entry["fingerprint"]:
                dvc_consent.discard_stale(
                    request_id, actor="local", via="desktop",
                    reason=dvc_consent.DESTINATION_CHANGED_REASON)
                refused.append(dvc_consent.DESTINATION_CHANGED_TEXT)
                continue
            repo = dvc_consent.repo_path(request["workdir"])
            current_fingerprint = dvc_consent.fingerprint(where)
            grouped.setdefault((repo, current_fingerprint), []).append(entry)
        return grouped, refused

    def _approve_all(self):
        """Approve only the requests and exact terms shown in the page snapshot."""
        snapshot = self._take_approve_all_snapshot()
        if snapshot is None:
            return self._send(409, self._page(
                "<p>Page snapshot missing or expired. Refresh the page and try again.</p>"))
        if not snapshot:
            return self._send(200, self._page(
                "<p>No requests waiting for approval.</p>"))
        grouped, refused = self._collect_snapshot_groups(snapshot)
        approved = []
        for (repo, fingerprint), entries in grouped.items():
            allow = dvc_consent.combine_allow(
                [item.get("allow", []) for item in entries])
            result = dvc_consent.approve_group(
                {"repo": repo, "fingerprint": fingerprint, "allow": allow,
                 "request_ids": [item["id"] for item in entries]},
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
        """Render waiting requests and bind Approve all to this exact snapshot."""
        requests = dvc_consent.open_requests()
        if not requests:
            self._displayed_snapshot = []
            return "<h1>DVC consent approvals</h1><p>No requests waiting for approval.</p>"
        snapshot = [_snapshot_entry(request) for request in requests]
        self._displayed_snapshot = snapshot
        token = _store_snapshot(getattr(self, "server", None), snapshot)
        by_repo = {}
        for request in requests:
            by_repo.setdefault(request["repo"], []).append(request)
        parts = ["<h1>DVC consent approvals</h1>"]
        if len(requests) > 1:
            hidden = (f"<input type='hidden' name='snapshot' value='{html.escape(token)}'>"
                      if token else "")
            parts.append(
                f"<form method='post' action='{prefix}approve-all'>"
                f"{hidden}<button type='submit'>Approve all</button></form>")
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
        """Parse bounded form data so approve-all sees its snapshot token."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        raw_body = self.rfile.read(min(max(length, 0), MAX_FORM_BYTES)) if length > 0 else b""
        content_type = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if content_type == "application/x-www-form-urlencoded" and raw_body:
            self._form = urllib.parse.parse_qs(
                raw_body.decode("utf-8", "replace"), keep_blank_values=True)
        else:
            self._form = {}
        self._dispatch("POST")


def create_server(host="127.0.0.1"):
    """Return (server, url) with one random one-time path."""
    nonce = secrets.token_urlsafe(16)
    server = ThreadingHTTPServer((host, 0), DesktopHandler)
    server.daemon_threads = True
    server.nonce = nonce
    server.snapshots = {}
    server.snapshot_lock = threading.Lock()
    port = server.server_address[1]
    url = f"http://{host}:{port}/{nonce}/"
    return server, url


def _guard_refusal():
    """Return a refusal message for agent-started or non-terminal runs, or None."""
    program = dvc_env.agent_program()
    if program:
        return (f"approval is for a person. This was started by {program}; "
                "agents must not approve. Run this yourself in a terminal.")
    if not dvc_consent._at_a_terminal():
        return ("approval is for a person. Run this yourself in a terminal; "
                "an agent or script cannot.")
    return None


def main(argv=None):
    """Run the loopback desktop approval server until requests clear or timeout expires."""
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
