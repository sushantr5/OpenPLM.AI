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

async function request(method, path, body) {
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
