// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (c) 2026 Sushant Raut and OpenPLM.AI contributors. See LICENSE and COMMERCIAL.md.
// API client. Every state-changing call carries the X-Workbench header (the server refuses it otherwise),
// and errors come back as ApiError with the engine's status code (Denied, Rejected, NotFound, ...).

export class ApiError extends Error {
  constructor(status, body) {
    super(body?.message || `HTTP ${status}`);
    this.status = status;
    this.code = body?.status || "Error";
    this.body = body || {};
  }
}

// "As of" mode is read-only (docs/16 §3.7): no page may write while the record is shown as it was.
let readOnly = null;
export function setReadOnly(asOf) { readOnly = asOf || null; }

async function request(method, path, body) {
  if (readOnly && method !== "GET" && !path.startsWith("/api/session"))
    throw new ApiError(409, { status: "ReadOnly", message: `You are viewing the record as of ${readOnly}: return to now to make changes` });
  const opts = { method, headers: { Accept: "application/json" }, credentials: "same-origin" };
  if (method !== "GET") {
    opts.headers["X-Workbench"] = "1";
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body ?? {});
  }
  const res = await fetch(path, opts);
  let data = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  if (res.status === 401 && !path.startsWith("/api/session")) {
    window.location.hash = "";                     // the session ended (server restart, account disabled)
    window.location.reload();
  }
  if (!res.ok) throw new ApiError(res.status, data);
  return data;
}

export const get = (path, params) => {
  const q = params
    ? "?" + new URLSearchParams(Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== "")).toString()
    : "";
  return request("GET", path + (q === "?" ? "" : q));
};
export const post = (path, body) => request("POST", path, body);
export const del = (path) => request("DELETE", path);
export const enc = encodeURIComponent;
