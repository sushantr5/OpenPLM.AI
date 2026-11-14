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
