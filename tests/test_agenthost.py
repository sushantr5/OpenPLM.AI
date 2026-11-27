# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""Agent host: delegated work runs through the engine's MCP surface, parks for human signatures, stops on request or
when its capability is revoked, and shows its stream only to the people it works for."""
import os
import shutil
import sys
import tempfile
import threading
import types
import unittest

from test_api import template  # builds the demonstration record once

from agenthost.claude import ClaudePlanner
from agenthost.planners import BuiltinPlanner
from agenthost.runtime import Call, HandBack, Host, Wait
from sor.changes import ChangeDriver
from sor.integration import SimulatedERP
from sor.kernel import Kernel
from sor.process import WorkQueue

AGENT, PLANNER, SIGNER = "agent:mbom-planner#44", "human:b.kumar", "human:b.weber"
INTENTS = ["derive_mbom", "release", "add_usage", "allocate"]


class HostCase(unittest.TestCase):
    planners = None

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        path = os.path.join(self.dir, "record.db")
        shutil.copy(template(), path)
        self.k = Kernel(path)
        self.k.external["ERP"] = SimulatedERP(self.k.now)
        self.lock, self.driver = threading.RLock(), ChangeDriver(self.k)
        self.host = Host(self.k, self.lock, os.path.join(self.dir, "runs"), on_write=self.driver.on_events,
                         planners=self.planners or {"builtin": BuiltinPlanner()})
        self.work = next(w for w in WorkQueue(self.k).items(team="team:plant-b") if w["state"] == "open")

    def tearDown(self):
        self.k.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def settle(self, run):
        while run.thread and run.thread.is_alive():
            run.thread.join()
        return run

    def kinds(self, run, kind):
        return [e for e in run.events if e["kind"] == kind]


class BuiltinRunTest(HostCase):
    def test_delegated_work_is_drafted_parked_signed_by_a_person_and_closed_by_the_record(self):
        run = self.settle(self.host.delegate(PLANNER, self.work["id"], AGENT, INTENTS))
        self.assertEqual(run.state, "waiting_review")
        self.assertEqual(self.k._load_cs(run.change_set)["state"], "UnderReview")
        self.assertEqual(self.kinds(run, "boundary"), [])
        self.assertTrue(any("addressed to agents" in e["text"] for e in self.kinds(run, "thought")))
        self.assertTrue(all(c["ok"] for c in self.kinds(run, "verified")[-1]["checks"]))
        self.host.tick()                                              # nobody signed: still parked
        self.assertEqual(run.state, "waiting_review")
        with self.lock:
            self.k.approve(run.change_set, SIGNER)
        self.host.tick()
        self.settle(run)
        self.assertEqual(run.state, "done")
        checks = self.kinds(run, "verified")[-1]["checks"]
        self.assertEqual([c["ok"] for c in checks], [True, True, True])
        self.assertEqual(WorkQueue(self.k).get(self.work["id"])["state"], "done")
        self.assertTrue(self.k.is_revoked(f"cap:{run.capability}"))         # authority ends with the task
        note = self.host.review_note(run.change_set)
        self.assertEqual((note["agent"], note["handback"]["outcome"], note["boundaries"]), (AGENT, "committed", []))

    def test_stop_while_parked_reports_the_record_and_can_abandon_the_draft(self):
        run = self.settle(self.host.delegate(PLANNER, self.work["id"], AGENT, INTENTS))
        self.host.stop(run.id, PLANNER, "plant B will do it by hand", abandon=True)
        self.assertEqual(run.state, "stopped")
        self.assertEqual(self.k._load_cs(run.change_set)["state"], "Abandoned")
        report = next(e for e in self.kinds(run, "system") if e.get("state") == "stopped")
        self.assertIn("Abandoned", report["text"])                          # the host's final state, not the agent's
        self.assertTrue(self.k.is_revoked(f"cap:{run.capability}"))

    def test_revoking_the_capability_stops_a_parked_run(self):
        run = self.settle(self.host.delegate(PLANNER, self.work["id"], AGENT, INTENTS))
        self.k.caps.revoke(run.capability)
        self.host.tick()
        self.assertEqual(run.state, "stopped")
        self.assertIn("revoked", self.kinds(run, "human")[-1]["text"])

    def test_the_stream_is_shown_to_the_people_the_agent_works_for(self):
        run = self.settle(self.host.delegate(PLANNER, self.work["id"], AGENT, INTENTS))
        full = self.host.view(run.id, PLANNER)
        self.assertEqual(full["visibility"], "full")
        self.assertTrue(any(e["kind"] == "thought" for e in full["events"]))
        meta = self.host.view(run.id, "human:admin1")
        self.assertEqual(meta["visibility"], "meta")
        self.assertFalse(any("text" in e or "result" in e or "args" in e for e in meta["events"]))
        self.assertIsNone(meta["brief"])
        self.assertIsNone(self.host.view(run.id, "human:e.mueller"))
        self.assertEqual([r["id"] for r in self.host.list(PLANNER)], [run.id])
        self.assertEqual(self.host.list("human:e.mueller"), [])

    def test_delegation_is_refused_by_the_engine_not_the_host(self):
        from sor.errors import Denied
        with self.assertRaises(Denied):
            self.host.delegate("human:j.ortiz", self.work["id"], AGENT, INTENTS)      # not in team:plant-b
        with self.assertRaises(Denied):
            self.host.delegate(PLANNER, self.work["id"], AGENT, ["create_part"])       # beyond the ceiling

    def test_a_restarted_host_marks_unfinished_runs_interrupted(self):
        run = self.settle(self.host.delegate(PLANNER, self.work["id"], AGENT, INTENTS))
        again = Host(self.k, self.lock, os.path.join(self.dir, "runs"), planners={"builtin": BuiltinPlanner()})
        self.assertEqual(again.runs[run.id].state, "interrupted")
        self.assertTrue(self.k.is_revoked(f"cap:{run.capability}"))         # it cannot resume, so it cannot act
        self.assertEqual(again.runs[run.id].change_set, run.change_set)


class Scripted:
    """A planner whose steps the test writes; it can reach its context (to stop itself, as a person would)."""
    label = "scripted"

    def __init__(self, body):
        self.body = body

    def available(self):
        return True, ""

    def start(self, ctx):
        return self.body(ctx)


class HostReviewFixesTest(HostCase):
    """Final review of docs/17 (17 §7.1): one resume per decision, a stop is never lost, claims and waits only on the
    run's own change sets, abandoning on stop follows the engine's rule."""

    def delegate(self, body, principal=PLANNER):
        self.host.planners["scripted"] = Scripted(body)
        return self.settle(self.host.delegate(principal, self.work["id"], AGENT, INTENTS, planner="scripted"))

    def test_concurrent_ticks_resume_a_parked_run_once(self):
        run = self.settle(self.host.delegate(PLANNER, self.work["id"], AGENT, INTENTS))
        with self.lock:
            self.k.approve(run.change_set, SIGNER)
        ticks = [threading.Thread(target=self.host.tick) for _ in range(4)]
        for t in ticks:
            t.start()
        for t in ticks:
            t.join()
        self.settle(run)
        self.assertEqual(len([e for e in run.events if e.get("state") == "running"]), 1)
        self.assertEqual(run.state, "done")

    def test_a_stop_during_work_is_honoured_when_the_agent_tries_to_park(self):
        host = self.host

        def body(ctx):
            cs = (yield Call("open_change_set", {"purpose": "plant B", "change": "ECN-201"}))["change_set"]
            host.stop(ctx._run.id, PLANNER, "changed my mind", abandon=True)     # a person, while the agent works
            yield Wait(cs)
        run = self.delegate(body)
        self.assertEqual(run.state, "stopped")
        self.assertEqual(self.k._load_cs(run.change_set)["state"], "Abandoned")    # b.kumar sponsors the agent
        self.assertTrue(self.k.is_revoked(f"cap:{run.capability}"))
        self.host.tick()
        self.assertEqual(run.state, "stopped")

    def test_claims_and_waits_only_on_the_runs_own_change_sets(self):
        first = self.settle(self.host.delegate(PLANNER, self.work["id"], AGENT, INTENTS))
        theirs = first.change_set

        def claims(ctx):
            yield HandBack("submitted", "done, see the change set", theirs)
        second = self.delegate(claims)
        checks = [e for e in second.events if e["kind"] == "verified"][-1]["checks"]
        self.assertFalse(checks[0]["ok"])                                         # not drafted by this run

        def waits(ctx):
            yield Wait(theirs)
        third = self.delegate(waits)
        self.assertEqual(third.state, "failed")

    def test_abandoning_on_stop_is_done_as_the_person_under_the_engines_rule(self):
        run = self.settle(self.host.delegate(PLANNER, self.work["id"], AGENT, INTENTS))
        self.host.stop(run.id, "human:admin1", "admin stop", abandon=True)        # not the agent's sponsor
        self.assertEqual(self.k._load_cs(run.change_set)["state"], "UnderReview")
        report = next(e for e in run.events if e.get("state") == "stopped")
        self.assertIn("not abandoned", report["text"])


class ClaudeCodeRunTest(HostCase):
    """The Claude Code planner over its MCP bridge, with a stand-in CLI (tests/fake_claude.py) that speaks the same
    protocol: tools reach the engine through the host, the session parks after "submitted" and is resumed."""

    def setUp(self):
        from agenthost.claude_code import ClaudeCodePlanner
        fake = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_claude.py")
        self.planners = {"claude-code": ClaudeCodePlanner(command=[sys.executable, fake])}
        super().setUp()

    def test_the_cli_agent_drafts_parks_resumes_and_commits_through_the_bridge(self):
        run = self.settle(self.host.delegate(PLANNER, self.work["id"], AGENT, INTENTS, planner="claude-code"))
        self.assertEqual(run.state, "waiting_review", [e for e in run.events if e["kind"] in ("error", "handback")])
        self.assertEqual([e["tool"] for e in self.kinds(run, "action")],
                         ["my_task", "describe_intents", "open_change_set", "apply_intent", "apply_intent", "dry_run",
                          "submit_for_review"])
        self.assertTrue(any("deriving" in e["text"] for e in self.kinds(run, "thought")))
        with self.lock:
            self.k.approve(run.change_set, SIGNER)
        self.host.tick()
        self.settle(run)
        self.assertEqual(run.state, "done", [e for e in run.events if e["kind"] in ("error", "handback")])
        self.assertTrue(all(c["ok"] for c in self.kinds(run, "verified")[-1]["checks"]))
        self.assertEqual(WorkQueue(self.k).get(self.work["id"])["state"], "done")

    def test_a_refusal_reaches_the_model_and_the_stream(self):
        os.environ["FAKE_CLAUDE_SCRIPT"] = "refused"
        try:
            run = self.settle(self.host.delegate(PLANNER, self.work["id"], AGENT, INTENTS, planner="claude-code"))
        finally:
            del os.environ["FAKE_CLAUDE_SCRIPT"]
        self.assertEqual(run.state, "handed_back")
        self.assertEqual([b["tool"] for b in self.kinds(run, "boundary")], ["apply_intent"])


class CadToolsTest(HostCase):
    """docs/18 §6: CAD-neutral tools in an agent run, executed by the host through the configured adapter (FreeCAD
    here). Skipped where no CAD tool is installed."""

    DESIGN = "agent:design-asst#1"

    def setUp(self):
        from agenthost import cad
        if not cad.available():
            self.skipTest("no CAD tool (FreeCAD) installed")
        super().setUp()
        self.work = next(w for w in WorkQueue(self.k).items(team="group:design-x")
                         if w["state"] == "open" and "P-502" in w["task"])

    def delegate(self, body):
        self.host.planners["scripted"] = Scripted(body)
        return self.settle(self.host.delegate("human:e.mueller", self.work["id"], self.DESIGN,
                                              ["update_file", "accept_extracted_properties", "set_attributes", "release"],
                                              planner="scripted"))

    def native(self, pn):
        from sor import enterprise as EN
        v = self.k.view()
        return next(r for r in EN.representations_of(v, v.find_by_pn(pn)) if r["role"] == "native")

    def test_an_agent_changes_a_model_and_checks_it_in_through_the_engine(self):
        from sor import enterprise as EN
        from sor.errors import Denied
        rep, seen = self.native("P-502"), {}
        k, lock = self.k, self.lock

        def body(ctx):
            out = yield Call("cad_checkout", {"representation": rep["id"]})
            seen["checkout"] = out.data
            with lock:                                   # nobody else may check the model out meanwhile
                try:
                    EN.acquire_lease(k, "human:e.mueller", rep["id"])
                    seen["second_lease"] = "granted"
                except Denied:
                    seen["second_lease"] = "denied"
            seen["escape"] = (yield Call("cad_model", {"file": "../P-502.FCStd"})).ok
            seen["unknown"] = (yield Call("cad_set_parameters", {"file": "P-502.FCStd", "parameters": {"Nope": 1}})).data
            model = yield Call("cad_set_parameters", {"file": "P-502.FCStd", "parameters": {"HoleDia": 9.0}})
            png = yield Call("cad_preview", {"file": "P-502.FCStd"})
            step = yield Call("cad_export_step", {"file": "P-502.FCStd"})
            hashes = {}
            for f in ("P-502.FCStd", png["file"], step["file"]):
                hashes[f] = (yield Call("cad_upload", {"file": f}))["content_hash"]
            cs = (yield Call("open_change_set", {"purpose": "ECN-205 M8 hole", "change": "ECN-205"}))["change_set"]
            reps = {r["format"]: r for r in EN.representations_of(k.view(), k.view().find_by_pn("P-502"))}
            new = hashes["P-502.FCStd"]
            for intent, params in (
                    ("update_file", {"representation": rep["id"], "content_hash": new}),
                    ("update_file", {"representation": reps["png"]["id"], "content_hash": hashes[png["file"]],
                                     "derived_from": [new], "recipe": png["recipe"]}),
                    ("update_file", {"representation": reps["step"]["id"], "content_hash": hashes[step["file"]],
                                     "derived_from": [new], "recipe": step["recipe"]}),
                    ("accept_extracted_properties", {"definition": "P-502", "derived_from": new,
                                                     "tool": png["recipe"].split()[0],
                                                     "properties": {"mass": {"value": model["mass_kg"], "unit": "kg"}}}),
                    ("release", {"definition": "P-502"})):
                yield Call("apply_intent", {"change_set": cs, "intent": intent, "params": params})
            seen["dry"] = (yield Call("dry_run", {"change_set": cs}))["state"]
            seen["mass"] = model["mass_kg"]
            yield Call("submit_for_review", {"change_set": cs})
            yield HandBack("submitted", "hole 9 mm", cs)
            yield Wait(cs)
            yield Call("commit_change_set", {"change_set": cs})
            yield HandBack("committed", "rev B", cs)
        run = self.delegate(body)
        self.assertEqual(seen["checkout"]["file"], "P-502.FCStd")
        self.assertEqual(seen["checkout"]["attribute_drift"], {})                 # model attributes match the record
        self.assertEqual(seen["second_lease"], "denied")
        self.assertFalse(seen["escape"])                                           # no paths outside the workspace
        self.assertIn("unknown parameters", seen["unknown"]["message"])
        self.assertEqual(seen["dry"], "Proposed")
        self.assertLess(seen["mass"], 0.03396)                                    # a bigger hole, less aluminium
        self.assertEqual(run.state, "waiting_review")
        with self.lock:
            self.k.approve(run.change_set, "human:r.chen")
        self.host.tick()
        self.settle(run)
        self.assertEqual(self.k._load_cs(run.change_set)["state"], "Committed")
        rel = self.k.release_row("P-502:engineering:B")
        files = {r["format"]: r["content_hash"] for r in rel["manifest"]["nodes"][rel["definition"]]["representations"]}
        self.assertNotEqual(files["fcstd"], rep["content_hash"])                  # rev B seals the new model
        self.assertIsNone(EN.lease_holder(self.k, rep["id"]))                     # the run's lease went with it

    def test_an_assembly_checkout_brings_its_component_files(self):
        asm, seen = self.native("ASM-500"), {}

        def body(ctx):
            out = yield Call("cad_checkout", {"representation": asm["id"]})
            seen["checkout"] = out.data if out.ok else out.data
            seen["components"] = (yield Call("cad_components", {"file": "ASM-500.FCStd"})).data
            yield HandBack("blocked", "looked only")
        self.delegate(body)
        self.assertEqual(seen["checkout"]["status"], "Denied")                    # ASM-500 is outside its scope
        self.assertFalse(seen["components"].get("components"))

    def test_a_failed_checkout_gives_its_lease_back(self):
        from sor import enterprise as EN
        from agenthost import cad, cad_tools
        rep, seen = self.native("P-502"), {}

        def broken(session, name):
            raise cad.CadError("the model does not open")
        original, cad_tools.CadSession._summary = cad_tools.CadSession._summary, broken
        try:
            def body(ctx):
                seen["checkout"] = (yield Call("cad_checkout", {"representation": rep["id"]})).ok
                yield HandBack("blocked", "the model does not open")
            self.delegate(body)
        finally:
            cad_tools.CadSession._summary = original
        self.assertFalse(seen["checkout"])
        self.assertIsNone(EN.lease_holder(self.k, rep["id"]))      # the designer is not locked out for an hour

    def test_a_revoked_capability_stops_the_cad_tools_at_once(self):
        rep, seen = self.native("P-502"), {}
        host, k, lock = self.host, self.k, self.lock

        def body(ctx):
            seen["checkout"] = (yield Call("cad_checkout", {"representation": rep["id"]})).ok
            run = next(r for r in host.runs.values() if r.state == "running")
            with lock:
                k.caps.revoke(run.capability)                       # the sponsor pulls the plug mid-run
            out = yield Call("cad_upload", {"file": "P-502.FCStd"})
            seen["upload"] = (out.ok, out.data.get("status"))
            yield HandBack("blocked", "revoked")
        run = self.delegate(body)
        self.assertTrue(seen["checkout"])
        self.assertEqual(seen["upload"][0], False)
        self.assertFalse(os.path.exists(run.cad.dir))               # the run's workspace is gone with it


class CadAdapterConfinementTest(unittest.TestCase):
    """Review of docs/18 §7: a model may only link to files beside it (no paths, no shares). Needs no FreeCAD."""

    def model(self, folder, name, links):
        import zipfile
        xml = "<Document>" + "".join(f'<XLink file="{f}" stamp="" name="Body"/>' for f in links) + "</Document>"
        with zipfile.ZipFile(os.path.join(folder, name), "w") as z:
            z.writestr("Document.xml", xml)

    def test_links_must_stay_beside_the_model(self):
        from agenthost.adapters.freecad import FreeCadAdapter
        from agenthost.cad import CadError
        fc, folder = FreeCadAdapter(), tempfile.mkdtemp()
        try:
            self.model(folder, "P-1.FCStd", [])
            self.model(folder, "ASM-1.FCStd", ["P-1.FCStd", ""])
            fc.confine(os.path.join(folder, "ASM-1.FCStd"))           # fine: the component sits beside it
            for bad in ("../outside/secret.FCStd", "\\\\server\\share\\x.FCStd", "C:/models/x.FCStd", "missing.FCStd"):
                self.model(folder, "ASM-2.FCStd", ["P-1.FCStd", bad])
                with self.assertRaises(CadError, msg=bad):
                    fc.confine(os.path.join(folder, "ASM-2.FCStd"))
            self.model(folder, "ASM-3.FCStd", ["ASM-4.FCStd"])        # checked through nested assemblies too
            self.model(folder, "ASM-4.FCStd", ["../x.FCStd"])
            with self.assertRaises(CadError):
                fc.confine(os.path.join(folder, "ASM-3.FCStd"))
        finally:
            shutil.rmtree(folder, ignore_errors=True)


class ToolCallLimitTest(HostCase):
    """The delegator sets how many tool calls a run may make (a real analyst run used up a fixed limit of 40)."""

    def test_the_limit_is_set_per_delegation_and_checked(self):
        with self.assertRaises(ValueError):
            self.host.delegate(PLANNER, self.work["id"], AGENT, INTENTS, max_calls=0)
        run = self.settle(self.host.delegate(PLANNER, self.work["id"], AGENT, INTENTS, max_calls=120))
        self.assertEqual(run.brief["max_calls"], 120)

# ---------------------------------------------------------------------- the Claude planner, with a scripted client
def block(kind, **kw):
    return types.SimpleNamespace(type=kind, **kw)


class FakeClient:
    """Stands in for anthropic.Anthropic(): returns scripted responses and records each request."""
    def __init__(self, script):
        self.script, self.requests = list(script), []
        self.beta = types.SimpleNamespace(messages=types.SimpleNamespace(create=self.create))

    def create(self, **kw):
        self.requests.append(dict(kw, messages=list(kw["messages"])))     # the planner keeps appending to its list
        content, stop = self.script.pop(0)
        return types.SimpleNamespace(content=content, stop_reason=stop)


class ClaudeRunTest(HostCase):
    def make(self, script):
        self.client = FakeClient(script)
        self.host.planners["claude"] = ClaudePlanner(client=self.client)

    def test_tool_calls_go_through_the_engine_and_a_refusal_is_a_visible_boundary(self):
        self.make([
            ([block("text", text="Reading my task."), block("tool_use", id="t1", name="my_task", input={})], "tool_use"),
            ([block("tool_use", id="t2", name="open_change_set", input={"purpose": "try", "change": "ECN-201"})],
             "tool_use"),
            ([block("tool_use", id="t3", name="apply_intent", input={
                "change_set": "PLACEHOLDER", "intent": "set_attributes",
                "params": {"entity": "H-100", "assertions": {"material": "Mg AZ91"}}})], "tool_use"),
            ([block("tool_use", id="t4", name="hand_back", input={
                "outcome": "blocked", "summary": "The supplier note asked for an H-100 change; refused.",
                "questions": ["Should H-100 change?"]})], "tool_use"),
        ])
        original = self.client.create

        def create(**kw):                     # put the real change set id into the scripted intent
            out = original(**kw)
            for b in out.content:
                if b.type == "tool_use" and b.input.get("change_set") == "PLACEHOLDER":
                    b.input["change_set"] = self.run_.change_set
            return out
        self.client.beta.messages.create = create
        self.run_ = self.host.delegate(PLANNER, self.work["id"], AGENT, INTENTS, planner="claude")
        run = self.settle(self.run_)
        self.assertEqual(run.state, "handed_back")
        self.assertEqual([e["tool"] for e in self.kinds(run, "action")], ["my_task", "open_change_set", "apply_intent"])
        self.assertEqual([b["status"] for b in self.kinds(run, "boundary")], ["Denied"])
        third = self.client.requests[3]["messages"][-1]["content"][0]
        self.assertTrue(third["is_error"])                          # the model saw the refusal as an error
        req = self.client.requests[0]
        self.assertEqual((req["model"], req["thinking"], req["fallbacks"]), ("claude-opus-5-5", {"type": "adaptive"},
                                                                           "default"))
        self.assertIn("hand_back", [t["name"] for t in req["tools"]])
        self.assertNotIn("abandon_change_set", [t["name"] for t in req["tools"]])

    def test_a_submitted_hand_back_parks_the_run_and_the_decision_resumes_the_model(self):
        rules = {pn: "@station:B-1" for pn in ("H-100", "P-100", "P-200", "F-8", "S-3", "S-7")}
        self.make([
            ([block("tool_use", id="a", name="open_change_set", input={"purpose": "plant B", "change": "ECN-201"})],
             "tool_use"),
            ([block("tool_use", id="b", name="apply_intent", input={"change_set": "CS", "intent": "derive_mbom", "params": {
                "root": "A-10", "plant": "B", "ebom_release": "A-10:engineering:B", "rules": rules}}),
              block("tool_use", id="c", name="dry_run", input={"change_set": "CS"}),
              block("tool_use", id="d", name="submit_for_review", input={"change_set": "CS"})], "tool_use"),
            ([block("tool_use", id="e", name="hand_back", input={"outcome": "submitted", "summary": "MBOM drafted",
                                                                  "change_set": "CS"})], "tool_use"),
            ([block("tool_use", id="f", name="commit_change_set", input={"change_set": "CS"})], "tool_use"),
            ([block("tool_use", id="g", name="hand_back", input={"outcome": "committed", "summary": "done",
                                                                  "change_set": "CS"})], "tool_use"),
        ])
        original = self.client.create

        def create(**kw):
            out = original(**kw)
            for b in out.content:
                if b.type == "tool_use" and b.input.get("change_set") == "CS":
                    b.input["change_set"] = self.run_.change_set
            return out
        self.client.beta.messages.create = create
        self.run_ = self.host.delegate(PLANNER, self.work["id"], AGENT, INTENTS, planner="claude")
        run = self.settle(self.run_)
        self.assertEqual(run.state, "waiting_review")
        with self.lock:
            self.k.approve(run.change_set, SIGNER)
        self.host.tick()
        self.settle(run)
        resumed = self.client.requests[3]["messages"][-1]["content"][0]["content"]
        self.assertIn("Approved", resumed)
        self.assertIn(SIGNER, resumed)
        # The model derived the MBOM but never released it. Its commit succeeds, and its report says the work is done;
        # the host's check against the record says the work item is still open.
        checks = {c["claim"]: c for c in self.kinds(run, "verified")[-1]["checks"]}
        self.assertTrue(checks["the change set is committed"]["ok"])
        self.assertFalse(checks["the work item is done"]["ok"])
        self.assertEqual(checks["the work item is done"]["actual"], "claimed")

    def test_the_planner_says_when_the_sdk_is_missing(self):
        ok, why = ClaudePlanner().available()
        try:
            import anthropic  # noqa: F401
            self.assertTrue(ok)
        except ImportError:
            self.assertFalse(ok)
            self.assertIn("anthropic", why)


if __name__ == "__main__":
    unittest.main()
