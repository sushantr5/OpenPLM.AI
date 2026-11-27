# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Workbench security requirements that had no test (docs/specs/WB-SECURITY.md).

Run from the repository root:  python -m unittest discover -s tests -p "test_*.py"
"""
import inspect
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_api import ApiTestCase, template  # noqa: E402  (also loads the engine)

import workbench.server  # noqa: E402
from workbench import __main__ as cli  # noqa: E402


class _Bound(Exception):
    """Raised by the stand-in serve() so the command stops before it would listen."""


class LocalhostDefaultTest(unittest.TestCase):
    def test_serve_listens_on_localhost_unless_told_otherwise(self):
        """[WB-SEC-01] `python -m workbench serve` without --host, and serve() without a host, use 127.0.0.1."""
        self.assertEqual(inspect.signature(workbench.server.serve).parameters["host"].default, "127.0.0.1")
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        db = os.path.join(tmp, "wb.db")
        shutil.copy(template(), db)                     # an existing record: the command builds nothing
        seen = {}

        def fake_serve(app, host, port):
            seen["host"], seen["port"] = host, port
            app.stop()
            raise _Bound()

        with mock.patch.object(workbench.server, "serve", fake_serve):
            with self.assertRaises(_Bound):
                cli.main(["serve", "--db", db, "--port", "0"])
        self.assertEqual(seen["host"], "127.0.0.1")


class SessionCookieTest(ApiTestCase):
    def test_the_session_cookie_is_http_only_and_same_site_strict(self):
        """[WB-SEC-03] Sign-in and sign-out set the session cookie with HttpOnly and SameSite=Strict."""
        c = self.client()
        status, _, res = c.post("/api/session", {"principal": "human:e.mueller"})
        self.assertEqual(status, 200)
        flags = [p.strip().lower() for p in res.getheader("Set-Cookie").split(";")]
        self.assertTrue(flags[0].startswith(workbench.server.COOKIE.lower() + "="))
        self.assertIn("httponly", flags)
        self.assertIn("samesite=strict", flags)
        status, _, res = c.call("DELETE", "/api/session")
        self.assertEqual(status, 200)
        flags = [p.strip().lower() for p in res.getheader("Set-Cookie").split(";")]
        self.assertIn("httponly", flags)
        self.assertIn("samesite=strict", flags)
        self.assertIn("max-age=0", flags)


if __name__ == "__main__":
    unittest.main()
