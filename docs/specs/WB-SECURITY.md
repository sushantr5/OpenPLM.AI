# Workbench security (WB-SEC)

The web workbench is a development tool with a development sign-in (no authentication). These requirements keep it
from becoming a way around the engine: it holds no authority of its own, and a browser on the same machine cannot be
turned against it. Written 2026-11-27 from `docs/WORKBENCH.md` ("How it is built") and `workbench/server.py`, as the
pilot of the requirement format in [README.md](README.md).

### WB-SEC-01 — The workbench listens on localhost by default
Status: verified · Priority: must · Source: docs/WORKBENCH.md
When the workbench is started without a host option, the workbench shall listen on 127.0.0.1 only.
Acceptance:
- `python -m workbench serve` with no `--host` binds 127.0.0.1.
- `serve()` called without a host binds 127.0.0.1.
Verified by: tests/test_workbench_security.py::test_serve_listens_on_localhost_unless_told_otherwise

### WB-SEC-02 — Requests for another host are refused
Status: verified · Priority: must · Source: docs/WORKBENCH.md (DNS rebinding)
When a request carries a Host header that is not the workbench's own address, the workbench shall refuse it with 421.
Acceptance:
- GET /api/home with `Host: evil.example:80` returns 421.
Verified by: tests/test_api.py::test_sign_in_session_and_request_safety

### WB-SEC-03 — The session cookie cannot be read by scripts or sent cross-site
Status: verified · Priority: must · Source: docs/WORKBENCH.md
When the workbench sets the session cookie, the workbench shall mark it HttpOnly and SameSite=Strict.
Acceptance:
- The Set-Cookie header of a sign-in contains `HttpOnly` and `SameSite=Strict`.
- The Set-Cookie header of a sign-out contains them too, with `Max-Age=0`.
Verified by: tests/test_workbench_security.py::test_the_session_cookie_is_http_only_and_same_site_strict

### WB-SEC-04 — State-changing calls need the workbench header
Status: verified · Priority: must · Source: docs/WORKBENCH.md
When a request other than GET reaches the API without the header `X-Workbench: 1`, the workbench shall refuse it with
403 and change nothing.
Acceptance:
- A POST to /api/session without the header returns 403.
- A refused request leaves exactly one response on the connection and sets no cookie.
Verified by: tests/test_api.py::test_sign_in_session_and_request_safety,
tests/test_api.py::test_a_refused_request_leaves_nothing_on_the_connection

### WB-SEC-05 — Static files come only from web/, under a CSP without inline script
Status: verified · Priority: must · Source: docs/WORKBENCH.md
When a static file is requested, the workbench shall serve it only from `web/` and with a Content-Security-Policy whose
default source is 'self'.
Acceptance:
- `/` carries a CSP containing `default-src 'self'`.
- A path that climbs out of `web/` (`/js/../../workbench/server.py`) returns 404.
Verified by: tests/test_api.py::test_static_files_are_confined_and_carry_a_csp

### WB-SEC-06 — Nobody signs in as an agent
Status: verified · Priority: must · Source: README.md ("Agents hold capabilities, not accounts")
If the development sign-in is asked for an agent principal, the workbench shall refuse it with 403.
Acceptance:
- The sign-in list offers people only; POST /api/session for `agent:design-asst#1` returns 403.
Verified by: tests/test_api.py::test_sign_in_session_and_request_safety

### WB-SEC-07 — Hidden items read as not found, everywhere
Status: verified · Priority: must · Source: README.md ("Reads are mediated"); INV-12
When a person may not read an item, the workbench shall answer for it as if it did not exist: 404 for the item and its
files, absent from search results, structures and compare.
Acceptance:
- A non-US engineer gets 404 for the ITAR item S-7, no S-7 in search or in the A-10 structure; a US person sees it.
- A change-set file becomes 404 for its own author once its item is labelled ITAR.
Verified by: tests/test_api.py::test_home_search_and_items_are_mediated,
tests/test_api.py::test_a_change_set_file_is_hidden_once_its_item_is

### WB-SEC-08 — Engine data is shown as text, never as HTML
Status: verified · Priority: must · Source: docs/WORKBENCH.md
When the web UI shows a value that came from the engine, the web UI shall insert it as text, so markup in the record is
displayed and never executed.
Acceptance:
- The element builder (`web/js/dom.js`) turns a string such as `<img src=x onerror=...>` into a text node, never an
  element, and sets attribute values as strings.
- No module in `web/` uses an HTML or code sink (`innerHTML`, `outerHTML`, `insertAdjacentHTML`, `DOMParser`,
  `document.write`, `eval`, `new Function`, `srcdoc`).
- Not covered by a test: an end-to-end check in a real browser (no browser in the test suite yet).
Verified by: tests/js/dom_safety.test.mjs::[WB-SEC-08] text from the engine stays text in the element builder,
tests/js/dom_safety.test.mjs::[WB-SEC-08] no module in web/ parses strings as HTML or code
