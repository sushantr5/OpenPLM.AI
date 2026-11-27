# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
"""A stand-in for the `claude` CLI in tests: no model, a fixed script, the same protocol.

It reads the MCP configuration it is given, starts that MCP server (the bridge) exactly as Claude Code would, and plays
the plant B MBOM task through MCP tools/call, writing stream-json lines like `claude -p --output-format stream-json`.
First session: read, draft, check, submit, hand back "submitted". Resumed session: commit, hand back "committed".
FAKE_CLAUDE_SCRIPT=refused makes it try an intent outside its capability, then hand back "blocked".
"""
import json
import os
import subprocess
import sys

RULES = {pn: "@station:B-1" for pn in ("H-100", "P-100", "P-200", "F-8", "S-3", "S-7")}


def arg(name):
    a = sys.argv
    return a[a.index(name) + 1] if name in a else None


def main():
    cfg = json.load(open(arg("--mcp-config"), encoding="utf-8"))["mcpServers"]["sor"]
    env = dict(os.environ, **cfg.get("env", {}))
    srv = subprocess.Popen([cfg["command"]] + cfg["args"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env,
                           text=True, encoding="utf-8")
    n = [0]

    def rpc(method, params=None):
        n[0] += 1
        srv.stdin.write(json.dumps({"jsonrpc": "2.0", "id": n[0], "method": method, "params": params or {}}) + "\n")
        srv.stdin.flush()
        return json.loads(srv.stdout.readline())["result"]

    def call(tool, **args):
        out = rpc("tools/call", {"name": tool, "arguments": args})
        text = out["content"][0]["text"]
        try:
            return json.loads(text)
        except ValueError:
            return {"text": text}

    def say(text):
        print(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}), flush=True)

    rpc("initialize", {"protocolVersion": "2025-06-18"})
    names = [t["name"] for t in rpc("tools/list")["tools"]]
    assert "hand_back" in names and "apply_intent" in names, names
    state = os.path.join(os.getcwd(), "fake_state.json")
    if "--resume" in sys.argv:
        cs = json.load(open(state))["cs"]
        say("Signed: asking ERP, then committing.")
        call("request_external_confirmation", change_set=cs)
        call("commit_change_set", change_set=cs)
        call("hand_back", outcome="committed", summary=f"Committed {cs}.", change_set=cs)
    elif os.environ.get("FAKE_CLAUDE_SCRIPT") == "refused":
        call("my_task")
        cs = call("open_change_set", purpose="try", change="ECN-201")["change_set"]
        call("apply_intent", change_set=cs, intent="set_attributes",
             params={"entity": "H-100", "assertions": {"material": "Mg AZ91"}})
        call("hand_back", outcome="blocked", summary="That was refused; I stop.", questions=["Is H-100 in scope?"])
    else:
        call("my_task")
        call("describe_intents")
        say("Plant B is empty; deriving it from the engineering release.")
        cs = call("open_change_set", purpose="ECN-201 plant B", change="ECN-201")["change_set"]
        json.dump({"cs": cs}, open(state, "w"))
        call("apply_intent", change_set=cs, intent="derive_mbom",
             params={"root": "A-10", "plant": "B", "ebom_release": "A-10:engineering:B", "rules": RULES})
        call("apply_intent", change_set=cs, intent="release",
             params={"definition": "A-10", "view": "manufacturing@B", "accountable_to": "A-10:engineering:B"})
        call("dry_run", change_set=cs)
        call("submit_for_review", change_set=cs)
        call("hand_back", outcome="submitted", summary=f"{cs} is with the reviewers.", change_set=cs)
    srv.stdin.close()
    srv.wait(timeout=30)
    print(json.dumps({"type": "result", "subtype": "success"}), flush=True)


if __name__ == "__main__":
    main()
