# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""A small client for the workbench API, used by CAD connectors (standard library only, so it runs inside any CAD
tool's Python: FreeCAD, or a bridge process for NX, Creo, SOLIDWORKS...).

The connector acts as the signed-in person: the engine decides what that person may read, check out and change.
Sign-in is the workbench's development sign-in; a production deployment would use the identity provider's token.
"""
import http.client
import json
import urllib.parse


class ApiError(Exception):
    def __init__(self, status, payload):
        self.status, self.payload = status, payload
        msg = payload.get("message") if isinstance(payload, dict) else str(payload)
        super().__init__(f"{status} {payload.get('status', '') if isinstance(payload, dict) else ''}: {msg}")


class Client:
    def __init__(self, base="http://127.0.0.1:8765", timeout=60):
        u = urllib.parse.urlparse(base)
        self.base, self.host, self.port = base.rstrip("/"), u.hostname, u.port or 80
        self.timeout, self.cookie, self.principal = timeout, None, None

    def _call(self, method, path, body=None, raw=None, binary_answer=False):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        headers = {"Accept": "application/json", "X-Workbench": "1", "Host": f"{self.host}:{self.port}"}
        if self.cookie:
            headers["Cookie"] = self.cookie
        data = None
        if raw is not None:
            headers["Content-Type"], data = "application/octet-stream", raw
        elif body is not None or method != "GET":
            headers["Content-Type"], data = "application/json", json.dumps(body or {}).encode()
        conn.request(method, path, body=data, headers=headers)
        res = conn.getresponse()
        payload = res.read()
        cookie = res.getheader("Set-Cookie")
        if cookie:
            self.cookie = cookie.split(";")[0]
        conn.close()
        if binary_answer and res.status == 200:
            disp = res.getheader("Content-Disposition") or ""
            name = disp.split("filename=")[-1].strip('"') if "filename=" in disp else None
            return payload, name
        try:
            out = json.loads(payload) if payload else {}
        except ValueError:
            out = {"message": payload[:200].decode("utf-8", "replace")}
        if res.status >= 400:
            raise ApiError(res.status, out)
        return out

    # ------------------------------------------------------------------ session
    def people(self):
        return self._call("GET", "/api/session/principals")["principals"]

    def sign_in(self, principal):
        out = self._call("POST", "/api/session", {"principal": principal})
        self.principal = out["principal"]
        return out

    # ------------------------------------------------------------------ reads
    def get(self, path):
        return self._call("GET", path)

    def item(self, ref):
        return self._call("GET", f"/api/items/{urllib.parse.quote(ref)}")

    def exists(self, ref):
        try:
            self.item(ref)
            return True
        except ApiError as e:
            if e.status == 404:
                return False
            raise

    def download(self, rep):
        return self._call("GET", f"/api/files/{rep}/content", binary_answer=True)

    def work(self):
        return self._call("GET", "/api/work")

    # ------------------------------------------------------------------ writes
    def post(self, path, body=None):
        return self._call("POST", path, body)

    def upload(self, data, media_type="application/octet-stream"):
        return self._call("POST", "/api/blobs?media_type=" + urllib.parse.quote(media_type), raw=data)

    def lease(self, rep, ttl_s=8 * 3600):
        return self.post(f"/api/files/{rep}/lease", {"ttl_s": ttl_s})

    def unlease(self, rep):
        return self.post(f"/api/files/{rep}/lease/release")
