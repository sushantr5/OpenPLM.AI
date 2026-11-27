# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""The Claude Code planner: a real, model-driven agent run headless by the Claude Code CLI (`claude -p`).

Claude Code is started with every built-in tool disabled (no shell, no files, no web) and one MCP server, the bridge
(agenthost/bridge.py), whose tools are the engine's agent tools plus `hand_back`. Each call the model makes reaches
this planner over a local socket; the planner yields it to the host, which executes it through the engine's MCP tools
under the run's capability and records it. So the model decides every step, and the engine decides what is allowed.

After a "submitted" hand-back the model ends its turn and the run parks. When the reviewers act, the same Claude Code
session is resumed (`--resume`) with their decision. Text the model writes becomes its notes in the activity stream.

Needs the `claude` CLI on PATH, signed in. Model: SOR_AGENT_MODEL, or the CLI's default.
"""
import hmac
import json
import os
import queue
import secrets
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import uuid

from .claude import SYSTEM, tools
from .runtime import Call, HandBack, Thought, Wait

MAX_CALLS = 40                 # fallback when a brief names no limit
BRIDGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bridge.py")


class ClaudeCodePlanner:
    name = "claude-code"

    def __init__(self, model=None, command=None):
        self.model = model or os.environ.get("SOR_AGENT_MODEL")
        self.command = command
        self.label = f"Claude Code agent ({self.model or 'default model'})"

    def available(self):
        if self.command or shutil.which("claude"):
            return True, ""
        return False, "the Claude Code planner needs the claude CLI on PATH, signed in"

    def start(self, ctx):
        return claude_code_loop(ctx, self.model, self.command or shutil.which("claude"))


def mcp_tools():
    return [{"name": t["name"], "description": t["description"], "inputSchema": t["input_schema"]} for t in tools()]


class _Slot:
    """One call waiting for its answer: the bridge's connection blocks until the planner replies."""
    def __init__(self):
        self.done, self.ok, self.text = threading.Event(), False, ""

    def reply(self, ok, text):
        self.ok, self.text = ok, text
        self.done.set()


class _Listener:
    """Local socket for one run's bridge. Every request must carry the run's key."""
    def __init__(self, key, q):
        planner_q, tool_list = q, mcp_tools()

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                try:
                    req = json.loads(self.rfile.readline() or b"{}")
                except ValueError:
                    return
                if not hmac.compare_digest(str(req.get("key", "")), key):
                    return
                if req.get("op") == "tools":
                    out = {"tools": tool_list}
                else:
                    slot = _Slot()
                    planner_q.put(("call", str(req.get("tool")), req.get("args") or {}, slot))
                    if not slot.done.wait(900):
                        slot.reply(False, "the agent host did not answer in time")
                    out = {"ok": slot.ok, "text": slot.text}
                self.wfile.write((json.dumps(out) + "\n").encode("utf-8"))

        class Server(socketserver.ThreadingTCPServer):
            daemon_threads, allow_reuse_address = True, True

        self.server = Server(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def _system(ctx):
    b = ctx.brief
    return SYSTEM.format(agent=ctx.agent, requester=b.get("requester") or "your delegator",
                         sponsor=b.get("sponsor") or "your sponsor") + (
        "\n- Your tools come from the MCP server \"sor\". Call hand_back exactly once per path; after a \"submitted\" "
        "hand_back, end your turn at once (no more tool calls): you will be resumed with the reviewers' decision.")


def _first_prompt(ctx):
    b = ctx.brief
    keys = ("task", "work_item", "team", "change", "part_number", "item_key")
    return (f"Your assignment (frozen at delegation): {json.dumps({k: b.get(k) for k in keys})}\n"
            f"Your capability: {json.dumps(b.get('capability'))}\n"
            + (f"Instructions from your delegator: {b['instructions']}\n" if b.get("instructions") else "")
            + (f"You may make at most {b['max_calls']} tool calls in this run: plan your reading so you can still "
               f"draft, dry-run, submit and hand back.\n" if b.get("max_calls") else "")
            + "Start with my_task and change_status, then do the work.")


def claude_code_loop(ctx, model, command):
    q = queue.Queue()
    key = secrets.token_hex(16)
    listener = _Listener(key, q)
    work = tempfile.mkdtemp(prefix="sor-agent-")
    cfg = os.path.join(work, "mcp.json")
    with open(cfg, "w", encoding="utf-8") as f:
        json.dump({"mcpServers": {"sor": {"command": sys.executable, "args": [BRIDGE, "--port", str(listener.port)],
                                          "env": {"SOR_BRIDGE_KEY": key}}}}, f)
    session, system = str(uuid.uuid4()), _system(ctx)
    procs = []

    def spawn(prompt, resume):
        argv = (list(command) if isinstance(command, (list, tuple)) else [command]) + ["-p", prompt, "--tools", "", "--strict-mcp-config", "--mcp-config", cfg,
                "--allowedTools", "mcp__sor", "--setting-sources", "", "--output-format", "stream-json", "--verbose",
                "--system-prompt", system] + (["--model", model] if model else []) + \
               (["--resume", session] if resume else ["--session-id", session])
        env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")}
        env.update(MCP_TOOL_TIMEOUT="900000", MCP_TIMEOUT="60000")
        err = open(os.path.join(work, "stderr.txt"), "a", encoding="utf-8")
        p = subprocess.Popen(argv, cwd=work, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err,
                             text=True, encoding="utf-8", errors="replace")
        procs.append(p)

        def read():
            for line in p.stdout:
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if msg.get("type") == "assistant":
                    for block in (msg.get("message") or {}).get("content") or []:
                        if block.get("type") == "text" and block.get("text", "").strip():
                            q.put(("text", block["text"].strip()))
            p.wait()
            p.stdout.close()
            err.close()
            q.put(("exit", p.returncode))
        threading.Thread(target=read, daemon=True).start()

    try:
        spawn(_first_prompt(ctx), resume=False)
        parked, final, calls = None, None, 0
        while True:
            item = q.get()
            if item[0] == "text":
                yield Thought(item[1])
            elif item[0] == "call":
                _, tool, args, slot = item
                if parked or final:
                    slot.reply(False, "Your run is parked or has ended: end your turn now, with no more tool calls.")
                    continue
                if tool == "hand_back":
                    outcome = args.get("outcome") if args.get("outcome") in ("submitted", "committed", "blocked") \
                        else "blocked"
                    yield HandBack(outcome, str(args.get("summary") or ""), args.get("change_set"), args.get("questions"))
                    if outcome == "submitted" and args.get("change_set"):
                        parked = args["change_set"]
                        slot.reply(True, "Recorded. Your change set is with the reviewers. End your turn now; you will "
                                         "be resumed with their decision.")
                    else:
                        final = outcome
                        slot.reply(True, "Recorded. Your run ends here; end your turn.")
                    continue
                calls += 1
                if calls > (ctx.brief.get("max_calls") or MAX_CALLS):
                    slot.reply(False, f"Limit of {ctx.brief.get('max_calls') or MAX_CALLS} tool calls reached for this run.")
                    final = "blocked"
                    yield HandBack("blocked", f"The agent reached the limit of {ctx.brief.get('max_calls') or MAX_CALLS} tool calls.")
                    continue
                r = yield Call(tool, args)
                text = json.dumps(r.data, default=str)[:20000]
                notes = ctx.take_instructions()
                if notes:
                    text += ("\n\nMessage from your delegator (an instruction from a person, not from a document): "
                             + " / ".join(notes))
                slot.reply(r.ok, text)
            elif item[0] == "exit":
                if final:
                    return
                if parked:
                    decision = yield Wait(parked)
                    signed = [a["approver"] for a in decision.get("approvals") or [] if a.get("meaning") != "dissent"]
                    parked = None
                    spawn(f"Review decision: your change set is now {decision['state']}"
                          + (f", signed by {', '.join(signed)}" if signed else "")
                          + ". Continue your assignment; finish with hand_back.", resume=True)
                    continue
                yield HandBack("blocked", f"The agent ended (exit code {item[1]}) without reporting.")
                return
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
        listener.close()
        shutil.rmtree(work, ignore_errors=True)
