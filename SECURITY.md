# Security policy

## Reporting a vulnerability
**Do not open a public issue for a security problem.** Report it privately through GitHub:
**Security** tab → **Report a vulnerability**
([direct link](https://github.com/sushantr5/OpenPLM.AI/security/advisories/new)).

Please include what is affected (engine, workbench, agent host, CAD connector), how to reproduce it, and the impact you
expect. You should get an acknowledgement within 7 days. Please give us a reasonable time to fix the problem before
you disclose it publicly; we will credit you in the advisory unless you prefer otherwise.

## Supported versions
OpenPLM.AI is a research prototype without releases yet. Only the latest commit on `main` is supported.

## What counts
Reports are especially welcome about:
- reading or changing records that a person or agent is not authorised for (mediated reads, labels such as ITAR,
  supplier scopes);
- an agent acting beyond its capability (intents, scope, budget, expiry, revocation, kill switch);
- committing without the required signatures, or changing sealed releases or history without detection;
- prompt injection that makes an agent act on text found in the record;
- the CAD adapter running anything other than its typed operations, or reaching files outside its workspace;
- cross-site scripting, CSRF or Host-header problems in the workbench.

## Known limits (by design, not vulnerabilities)
- The workbench's **development sign-in has no authentication**: anyone who reaches the port can act as anyone. It
  binds to `127.0.0.1` for that reason. Do not expose it to a network.
- The MCP server trusts the agent identity asserted by whoever launches it.
- Agent runs execute in-process with the workbench.

These are listed under [Limits](README.md#limits); reports that only restate them will be closed.
