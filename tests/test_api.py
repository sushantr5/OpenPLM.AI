"""Workbench API end to end: a real server on a free port over a demonstration record built through the engine.

Run from the repository root:  python -m unittest discover -s tests -p "test_*.py"
"""
import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from workbench import engine  # noqa: E402

engine.load()

from workbench.api import App  # noqa: E402
from workbench.demo import build  # noqa: E402
from workbench.server import serve  # noqa: E402

_TEMPLATE = None


def template():
    """Build the demonstration record once; each test class works on its own copy."""
    global _TEMPLATE
    if _TEMPLATE is None:
        d = tempfile.mkdtemp()
        _TEMPLATE = build(os.path.join(d, "template.db"))
    return _TEMPLATE


class Client:
    def __init__(self, port, host=None):
        self.port, self.host, self.cookie = port, host, None

    def call(self, method, path, body=None, header=True, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        headers = {"Accept": "application/json"}
        if host or self.host:
            headers["Host"] = host or self.host
        if self.cookie:
            headers["Cookie"] = self.cookie
        data = None
        if method != "GET":
            data = json.dumps(body or {})
            headers["Content-Type"] = "application/json"
            if header:
                headers["X-Workbench"] = "1"
        conn.request(method, path, body=data, headers=headers)
        res = conn.getresponse()
        raw = res.read()
        cookie = res.getheader("Set-Cookie")
        if cookie:
            self.cookie = cookie.split(";", 1)[0]
        conn.close()
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = raw.decode("utf-8", "replace")
        return res.status, payload, res

    def get(self, path):
        return self.call("GET", path)

    def post(self, path, body=None):
        return self.call("POST", path, body)

    def sign_in(self, principal):
        status, body, _ = self.post("/api/session", {"principal": principal})
        assert status == 200, body
        return body


class ApiTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from sor.kernel import Kernel
        cls.tmp = tempfile.mkdtemp()
        db = os.path.join(cls.tmp, "wb.db")
        shutil.copy(template(), db)
        cls.kernel = Kernel(db)
        cls.app = App(cls.kernel, driver_interval=3600)
        cls.httpd = serve(cls.app, "127.0.0.1", 0)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.kernel.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def client(self, principal=None):
        c = Client(self.port)
        if principal:
            c.sign_in(principal)
        return c


class SessionAndSafetyTest(ApiTestCase):
    def test_sign_in_session_and_request_safety(self):
        c = self.client()
        self.assertEqual(c.get("/api/session")[1], {"principal": None})
        self.assertEqual(c.get("/api/home")[0], 401)
        people = [p["principal"] for p in c.get("/api/session/principals")[1]["principals"]]
        self.assertIn("human:e.mueller", people)
        self.assertNotIn("agent:design-asst#1", people)
        self.assertEqual(c.call("POST", "/api/session", {"principal": "human:e.mueller"}, header=False)[0], 403)
        self.assertEqual(c.post("/api/session", {"principal": "agent:design-asst#1"})[0], 403)
        profile = c.sign_in("human:e.mueller")
        self.assertEqual((profile["principal"], profile["us_person"]), ("human:e.mueller", False))
        self.assertIn("agent:design-asst#1", profile["agents"])
        self.assertEqual(c.call("GET", "/api/home", host="evil.example:80")[0], 421)    # no DNS rebinding
        self.assertEqual(c.call("DELETE", "/api/session")[0], 200)
        self.assertEqual(c.get("/api/home")[0], 401)

    def test_a_refused_request_leaves_nothing_on_the_connection(self):
        import socket
        inner = (b"POST /api/session HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nX-Workbench: 1\r\nContent-Type: application/json\r\n"
                 b"Content-Length: 31\r\n\r\n{\"principal\": \"human:admin1\"}" % self.port)
        outer = (b"POST /api/session HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nContent-Type: text/plain\r\nContent-Length: %d\r\n\r\n"
                 % (self.port, len(inner))) + inner
        with socket.create_connection(("127.0.0.1", self.port), timeout=10) as s:
            s.sendall(outer)
            s.settimeout(2)
            data = b""
            try:
                while True:
                    chunk = s.recv(65536)
                    if not chunk:
                        break
                    data += chunk
            except socket.timeout:
                pass
        self.assertEqual(data.count(b"HTTP/1.1 "), 1)                      # one response: the 403
        self.assertIn(b"403", data.split(b"\r\n", 1)[0])
        self.assertNotIn(b"Set-Cookie", data)
        for bad in ("-1", "x"):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            conn.putrequest("POST", "/api/session")
            conn.putheader("X-Workbench", "1")
            conn.putheader("Content-Length", bad)
            conn.endheaders()
            self.assertEqual(conn.getresponse().status, 400)
            conn.close()

    def test_static_files_are_confined_and_carry_a_csp(self):
        c = self.client()
        status, body, res = c.get("/")
        self.assertEqual(status, 200)
        self.assertIn("default-src 'self'", res.getheader("Content-Security-Policy"))
        self.assertIn("<title>", body)
        self.assertEqual(c.get("/js/../../workbench/server.py")[0], 404)
        self.assertTrue(c.get("/js/app.js")[2].getheader("Content-Type").startswith("text/javascript"))


class ReadsTest(ApiTestCase):
    def test_home_search_and_items_are_mediated(self):
        eng, us = self.client("human:e.mueller"), self.client("human:r.chen")
        home = eng.get("/api/home")[1]
        self.assertEqual({d["purpose"] for d in home["drafts"]},
                         {"draft spacer P-310 for A-10", "ECN-201: P-200 wall thickness 6.5 mm"})
        self.assertEqual([c["number"] for c in home["changes"]], ["ECN-203", "ECN-202", "ECN-201"])
        self.assertEqual(eng.get("/api/search?q=S-7")[1]["rows"], [])
        self.assertEqual([r["part_number"] for r in us.get("/api/search?q=S-7")[1]["rows"]], ["S-7"])
        self.assertEqual(eng.get("/api/items/S-7")[0], 404)
        item = eng.get("/api/items/A-10")[1]
        self.assertEqual(item["views"], ["engineering", "manufacturing@A"])
        self.assertEqual([c["number"] for c in item["changes"]], ["ECN-201"])
        tree = eng.get("/api/items/A-10/structure?view=engineering&selection=RELEASED")[1]["tree"]
        self.assertNotIn("S-7", json.dumps(tree))
        self.assertIn("S-7", json.dumps(us.get("/api/items/A-10/structure?selection=RELEASED")[1]["tree"]))
        self.assertTrue(eng.get("/api/items/A-10/history")[1]["rows"])
        self.assertEqual({u["part_number"] for u in eng.get("/api/items/P-100/where-used")[1]["used_in"]}, {"A-10", "K-1"})
        from urllib.parse import quote
        cmp = eng.get("/api/compare?root=A-10&left=" + quote('{"selection":"RELEASED","csn":4}') +
                      "&right=" + quote('{"selection":"RELEASED"}'))
        self.assertEqual(cmp[0], 200, cmp[1])
        self.assertEqual({c["part_number"] for c in cmp[1]["added"]}, {"P-200"})   # last year vs today
        rel = eng.get("/api/releases/A-10:engineering:B")[1]
        self.assertEqual(rel["view"], "engineering")

    def test_changes_work_and_status(self):
        cm, kumar = self.client("human:c.meyer"), self.client("human:b.kumar")
        s = cm.get("/api/changes/ECN-201")[1]
        self.assertEqual((s["stage"], [p["stage"] for p in s["path"]][:5]),
                         ("implementation", ["draft", "analysis", "decision", "implementation", "verification"]))
        work = kumar.get("/api/work")[1]
        self.assertEqual([(w["change_number"], w["overdue"]) for w in work], [("ECN-201", True)])
        self.assertTrue(any(w["kind"] == "escalation" for w in cm.get("/api/work")[1]))


class WritesTest(ApiTestCase):
    def test_draft_dry_run_sign_and_commit(self):
        eng, da = self.client("human:e.mueller"), self.client("human:r.chen")
        cs = eng.post("/api/changesets", {"purpose": "new spacer P-777"})[1]["change_set"]
        status, out, _ = eng.post(f"/api/changesets/{cs}/intents", {"intent": "create_part", "params": {
            "type": "MechanicalPart", "part_number": "P-777", "program": "program:X",
            "assertions": {"name": "Spacer 3 mm", "mass": {"value": 0.01, "unit": "kg"}}}})
        self.assertEqual(status, 200, out)
        dr = eng.post(f"/api/changesets/{cs}/dry-run")[1]
        self.assertEqual((dr["state"], dr["risk_tier"]), ("Proposed", "T1"))
        self.assertEqual(eng.post(f"/api/changesets/{cs}/submit")[1]["state"], "UnderReview")
        self.assertIn(cs, [r["change_set"] for r in da.get("/api/inbox")[1]])
        review = da.get(f"/api/changesets/{cs}")[1]
        self.assertTrue(review["rendering_matches"])
        self.assertEqual(review["entities"][0]["label"], "P-777")
        bound = review["bound"]
        self.assertEqual(da.post(f"/api/changesets/{cs}/approve", {"expect": bound})[0], 400)   # explicit confirmation
        self.assertEqual(da.post(f"/api/changesets/{cs}/approve", {"confirm": True})[0], 400)   # names the version
        self.assertEqual(eng.post(f"/api/changesets/{cs}/approve", {"confirm": True, "expect": bound})[0], 403)
        stale = da.post(f"/api/changesets/{cs}/approve", {"confirm": True, "expect": dict(bound, diff_hash="0" * 64)})
        self.assertEqual((stale[0], stale[1]["status"]), (409, "Stale"))                        # not what was reviewed
        self.assertEqual(da.post(f"/api/changesets/{cs}/approve", {"confirm": True, "expect": bound})[1]["state"], "Approved")
        self.assertEqual(eng.post(f"/api/changesets/{cs}/commit")[1]["status"], "Committed")
        self.assertEqual(eng.get("/api/items/P-777")[0], 200)

    def test_refusals_come_back_as_engine_findings(self):
        eng = self.client("human:e.mueller")
        cs = eng.post("/api/changesets", {"purpose": "thicker housing"})[1]["change_set"]
        eng.post(f"/api/changesets/{cs}/intents", {"intent": "set_attributes",
                                                   "params": {"entity": "H-100", "assertions": {"thickness_mm": 9.0}}})
        dr = eng.post(f"/api/changesets/{cs}/dry-run")[1]
        self.assertEqual((dr["state"], [f["rule"] for f in dr["findings"]]), ("Draft", ["change.authorized"]))
        status, body, _ = eng.post(f"/api/changesets/{cs}/intents", {"intent": "set_attributes",
                                                                     "params": {"entity": "S-7", "assertions": {}}})
        self.assertEqual((status, body["status"]), (422, "Rejected"))                 # hidden reads as unknown
        self.assertIn("unknown part number S-7", body["message"])

    def test_admin_requests_need_two_admins(self):
        eng, a1, a2 = self.client("human:e.mueller"), self.client("human:admin1"), self.client("human:admin2")
        self.assertEqual(eng.get("/api/admin/overview")[0], 403)
        ov = a1.get("/api/admin/overview")[1]
        self.assertGreater(ov["counts"]["people"], 9)
        req = a1.post("/api/admin/requests", {"ops": [{"op": "add_person", "principal": "human:z.new",
                                                       "us_person": True}], "reason": "joiner"})[1]
        self.assertEqual(req["state"], "pending")
        self.assertEqual(a1.post(f"/api/admin/requests/{req['request']}/decide", {"decision": "approve"})[0], 403)
        self.assertEqual(a2.post(f"/api/admin/requests/{req['request']}/decide", {"decision": "approve"})[1]["state"],
                         "applied")
        self.assertIn("human:z.new", [p["principal"] for p in a1.get("/api/session/principals")[1]["principals"]])
        self.assertTrue(a2.get("/api/admin/verify")[1]["ok"])
        # Disabling applies at once: an open session ends at its next request, and sign-in is refused.
        kumar = self.client("human:b.kumar")
        self.assertEqual(kumar.get("/api/home")[0], 200)
        self.assertEqual(a1.post("/api/admin/requests", {"ops": [{"op": "disable", "principal": "human:b.kumar"}],
                                                         "reason": "leaver"})[1]["state"], "applied")
        self.assertEqual(kumar.get("/api/home")[0], 401)
        self.assertEqual(Client(self.port).post("/api/session", {"principal": "human:b.kumar"})[0], 403)



class AgentWorkflowApiTest(ApiTestCase):
    """Delegate plant B's ECN-201 work to an agent, watch it, sign its change set as plant B's authority."""

    def wait(self, c, run, states, tries=200):
        import time
        for _ in range(tries):
            out = c.get(f"/api/agents/runs/{run}")[1]
            if out["state"] in states:
                return out
            time.sleep(0.05)
        self.fail(f"run stayed {out['state']}")

    def test_delegate_watch_sign_and_close(self):
        planner, signer, other = self.client("human:b.kumar"), self.client("human:b.weber"), self.client("human:e.mueller")
        work = next(w for w in planner.get("/api/work")[1] if "manufacturing@B" in w["task"])
        self.assertEqual(other.get(f"/api/work/{work['id']}/delegation")[0], 403)          # not their team
        opts = planner.get(f"/api/work/{work['id']}/delegation")[1]
        self.assertEqual([a["agent"] for a in opts["agents"]], ["agent:mbom-planner#44"])
        self.assertEqual(opts["scope"], {"root": "A-10", "view": "manufacturing@B"})
        self.assertEqual(planner.post(f"/api/work/{work['id']}/delegate", {"agent": "agent:mbom-planner#44",
                                                                          "intents": []})[0], 400)
        status, run, _ = planner.post(f"/api/work/{work['id']}/delegate", {
            "agent": "agent:mbom-planner#44", "intents": opts["suggested"], "planner": "builtin"})
        self.assertEqual(status, 200, run)
        out = self.wait(planner, run["id"], {"waiting_review", "failed", "handed_back"})
        self.assertEqual(out["state"], "waiting_review", out["events"][-3:])
        self.assertEqual(out["visibility"], "full")
        self.assertEqual(other.get(f"/api/agents/runs/{run['id']}")[0], 404)               # not theirs to watch
        self.assertEqual(other.post(f"/api/agents/runs/{run['id']}/stop", {})[0], 404)
        cs = out["change_set"]
        review = signer.get(f"/api/changesets/{cs}")[1]
        note = review["agent_run"]
        self.assertEqual((note["agent"], note["run_visible"], note["boundaries"]), ("agent:mbom-planner#44", False, []))
        self.assertTrue(all(c["ok"] for c in note["checks"]))
        self.assertNotIn("summary", note["handback"])            # the agent's own words only for readers of the run
        status, signed, _ = signer.post(f"/api/changesets/{cs}/approve", {"confirm": True, "expect": review["bound"]})
        self.assertEqual((status, signed["state"]), (200, "Approved"))
        done = self.wait(planner, run["id"], {"done", "failed", "handed_back"})
        self.assertEqual(done["state"], "done", done["events"][-4:])
        rows = {w["id"]: w for w in planner.get("/api/work?closed=1")[1]}
        self.assertEqual((rows[work["id"]]["state"], rows[work["id"]]["run"]["id"]), ("done", run["id"]))
        admin = self.client("human:admin1").get(f"/api/agents/runs/{run['id']}")[1]
        self.assertEqual(admin["visibility"], "meta")
        self.assertFalse(any("text" in e or "result" in e for e in admin["events"]))


class AgentRegistrationTest(ApiTestCase):
    """The admin registers an agent (a grant: four eyes); the onboarding scenario leaves plant B for the admin."""

    def test_registering_an_agent_needs_a_second_admin(self):
        a1, a2 = self.client("human:admin1"), self.client("human:admin2")
        op = {"op": "add_agent", "principal": "agent:mbom-planner#45", "config": "agentcfg:mbom-planner@3.1",
              "sponsor": "human:b.kumar"}
        status, req, _ = a1.post("/api/admin/requests", {"ops": [op], "reason": "plant B planning agent"})
        self.assertEqual((status, req["state"]), (200, "pending"))
        self.assertNotIn("agent:mbom-planner#45", [a["principal"] for a in a1.get("/api/admin/directory")[1]["agents"]])
        self.assertEqual(a1.post(f"/api/admin/requests/{req['request']}/decide", {"decision": "approve"})[0], 403)
        self.assertEqual(a2.post(f"/api/admin/requests/{req['request']}/decide", {"decision": "approve"})[1]["state"],
                         "applied")
        agent = next(a for a in a1.get("/api/admin/directory")[1]["agents"] if a["principal"] == "agent:mbom-planner#45")
        self.assertEqual(agent["sponsor"], "human:b.kumar")
        self.assertIn("derive_mbom", agent["ceiling"])

    def test_the_onboarding_scenario_leaves_plant_b_to_the_admin(self):
        from sor.kernel import Kernel
        d = tempfile.mkdtemp()
        try:
            k = Kernel(build(os.path.join(d, "onboarding.db"), scenario="onboarding"))
            directory = k.directory()
            self.assertIsNone(directory.principal("agent:mbom-planner#44"))
            self.assertNotIn("PlantMfgAuthority@B", directory.roles_of("human:b.weber"))
            k.close()
        finally:
            shutil.rmtree(d, ignore_errors=True)

if __name__ == "__main__":
    unittest.main()
