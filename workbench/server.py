# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""HTTP plumbing for the workbench: static files, JSON routing, development sessions and request safety.

The server is a thin edge in front of the engine. It holds no authority: every API call runs as the signed-in
principal, and the engine decides what that principal may read or write.

Safety for a local development server:
- binds to 127.0.0.1 by default and checks the Host header (no DNS rebinding);
- the session cookie is HttpOnly and SameSite=Strict; state-changing calls need the X-Workbench header, which a
  cross-site form cannot send;
- static files are served only from web/, with a Content-Security-Policy that allows no inline script.
"""
import json
import mimetypes
import os
import re
import secrets
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
COOKIE = "wb_session"
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
STATUS = {"NotFound": 404, "Denied": 403, "InvalidRequest": 400, "Rejected": 422, "Conflicted": 409,
          "Stale": 409, "PreconditionFailed": 422, "Unauthenticated": 401}


class HttpError(Exception):
    def __init__(self, status, code, message, **details):
        super().__init__(message)
        self.status, self.code, self.message, self.details = status, code, message, details


class Router:
    def __init__(self):
        self.routes = []

    def add(self, method, pattern, fn, public=False):
        self.routes.append((method, re.compile("^" + pattern + "$"), fn, public))

    def match(self, method, path):
        allowed = False
        for m, rx, fn, public in self.routes:
            hit = rx.match(path)
            if hit:
                if m == method:
                    return fn, {k: unquote(v) for k, v in hit.groupdict().items()}, public
                allowed = True
        if allowed:
            raise HttpError(405, "MethodNotAllowed", f"{method} not allowed on {path}")
        raise HttpError(404, "NotFound", f"no route {path}")


class Sessions:
    def __init__(self):
        self._by_token, self._lock = {}, threading.Lock()

    def create(self, principal):
        token = secrets.token_urlsafe(24)
        with self._lock:
            self._by_token[token] = principal
        return token

    def get(self, token):
        with self._lock:
            return self._by_token.get(token)

    def drop(self, token):
        with self._lock:
            self._by_token.pop(token, None)


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        server_version = "OpenPLM.AI/0.1"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):            # quiet by default; --verbose turns logging on
            if app.verbose:
                super().log_message(fmt, *args)

        def _host_ok(self):
            host = (self.headers.get("Host") or "").lower()
            return host in app.allowed_hosts

        def _token(self):
            for part in (self.headers.get("Cookie") or "").split(";"):
                name, _, value = part.strip().partition("=")
                if name == COOKIE:
                    return value
            return None

        def _send(self, status, body, ctype, extra=None):
            data = body if isinstance(body, bytes) else body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def _json(self, status, payload, extra=None):
            headers = {"Cache-Control": "no-store"}
            headers.update(extra or {})
            self._send(status, json.dumps(payload, default=str), "application/json; charset=utf-8", headers)

        def _static(self, path):
            rel = "index.html" if path in ("", "/") or not os.path.splitext(path)[1] else path.lstrip("/")
            full = os.path.realpath(os.path.join(WEB, rel))
            if not full.startswith(os.path.realpath(WEB) + os.sep) or not os.path.isfile(full):
                return self._json(404, {"status": "NotFound", "message": "not found"})
            ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
            if full.endswith(".js"):
                ctype = "text/javascript"
            with open(full, "rb") as f:
                data = f.read()
            self._send(200, data, ctype + ("; charset=utf-8" if ctype.startswith("text/") else ""),
                       {"Content-Security-Policy": CSP, "Cache-Control": "no-cache"})

        def _read_body(self):
            """Read the whole body before anything can refuse the request, so a refused request never leaves bytes on
            the connection to be parsed as a second request. A body we will not read closes the connection."""
            if self.headers.get("Transfer-Encoding"):
                self.close_connection = True
                raise HttpError(400, "InvalidRequest", "chunked bodies are not accepted")
            raw = self.headers.get("Content-Length")
            if raw is None:
                return b""
            if not raw.isdigit():
                self.close_connection = True
                raise HttpError(400, "InvalidRequest", "bad Content-Length")
            limit = 64_000_000 if urlparse(self.path).path == "/api/blobs" else 1_000_000   # CAD files are uploaded raw
            if int(raw) > limit:
                self.close_connection = True
                raise HttpError(413, "TooLarge", "request body too large")
            return self.rfile.read(int(raw))

        def _dispatch(self, method):
            try:
                raw_body = self._read_body()
            except HttpError as e:
                return self._json(e.status, {"status": e.code, "message": e.message})
            if not self._host_ok():
                return self._json(421, {"status": "MisdirectedRequest", "message": "unexpected Host header"})
            url = urlparse(self.path)
            if not url.path.startswith("/api/"):
                if method != "GET":
                    return self._json(405, {"status": "MethodNotAllowed", "message": "static files are GET only"})
                return self._static(url.path)
            try:
                if method != "GET" and self.headers.get("X-Workbench") != "1":
                    raise HttpError(403, "Denied", "missing X-Workbench header")
                fn, params, public = app.router.match(method, url.path)
                token = self._token()
                principal = app.sessions.get(token) if token else None
                if principal is not None and app.disabled(principal):
                    app.sessions.drop(token)                  # disabled since sign-in: the session ends now
                    principal = None
                if not public and principal is None:
                    raise HttpError(401, "Unauthenticated", "sign in first")
                binary = (self.headers.get("Content-Type") or "").startswith("application/octet-stream")
                body = {} if binary or not raw_body else json.loads(raw_body)
                query = {k: v[-1] for k, v in parse_qs(url.query).items()}
                req = Request(app, principal, token, params, query, body)
                req.raw = raw_body if binary else None
                result = fn(req)
                if isinstance(result, Binary):
                    safe = "".join(c for c in result.filename if c.isalnum() or c in "._-") or "file"
                    inline = result.ctype in Binary.INLINE and result.ctype != "image/svg+xml"
                    self._send(200, result.data, result.ctype if inline else "application/octet-stream", {
                        "Cache-Control": "no-store", "Content-Security-Policy": "default-src 'none'; sandbox",
                        "Content-Disposition": f'{"inline" if inline else "attachment"}; filename="{safe}"'})
                    return
                self._json(200, result, req.headers)
            except HttpError as e:
                self._json(e.status, {"status": e.code, "message": e.message, **e.details})
            except json.JSONDecodeError:
                self._json(400, {"status": "InvalidRequest", "message": "body is not JSON"})
            except app.SoRError as e:
                self._json(STATUS.get(e.code, 400), e.to_dict())
            except Exception as e:                                        # never leak a stack trace to the page
                app.log_error(e)
                self._json(500, {"status": "InternalError", "message": f"internal error: {type(e).__name__}"})

        def do_GET(self):
            self._dispatch("GET")

        def do_HEAD(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def do_DELETE(self):
            self._dispatch("DELETE")

    return Handler


class Binary:
    """A file answer (the engine decided the reader may have it). Images show inline; anything else downloads."""
    INLINE = {"image/png", "image/jpeg", "image/svg+xml"}

    def __init__(self, data, ctype, filename):
        self.data, self.ctype, self.filename = data, ctype, filename


class Request:
    def __init__(self, app, principal, token, params, query, body):
        self.app, self.principal, self.token = app, principal, token
        self.params, self.query, self.body = params, query, body
        self.headers = {}
        self.raw = None                               # the bytes of an application/octet-stream upload

    def arg(self, name, kind=str, default=None):
        value = self.query.get(name)
        if value in (None, ""):
            return default
        try:
            return kind(value)
        except ValueError:
            raise HttpError(400, "InvalidRequest", f"{name} must be {kind.__name__}")

    def field(self, name, default=None, required=False):
        if not isinstance(self.body, dict):
            raise HttpError(400, "InvalidRequest", "body must be a JSON object")
        if required and name not in self.body:
            raise HttpError(400, "InvalidRequest", f"{name} is required")
        return self.body.get(name, default)


def serve(app, host="127.0.0.1", port=8765):
    httpd = ThreadingHTTPServer((host, port), make_handler(app))
    httpd.daemon_threads = True
    port = httpd.server_address[1]                    # the real port when 0 asked for a free one
    app.allowed_hosts = {f"{host}:{port}", f"localhost:{port}", f"127.0.0.1:{port}"}
    return httpd
