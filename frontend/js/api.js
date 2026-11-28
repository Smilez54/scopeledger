// Thin fetch wrapper. Auth is an HttpOnly cookie, so no token ever touches JavaScript or storage.
// Unsafe methods send X-Requested-With, which the server requires as CSRF defence in depth.

export class ApiError extends Error {
    constructor(message, status, code, details) {
        super(message);
        this.status = status; this.code = code; this.details = details || {};
    }
}

let onUnauthorized = () => {};
export function setUnauthorizedHandler(fn) { onUnauthorized = fn; }

const PUBLIC_PATHS = ["/auth/login", "/auth/forgot-password", "/auth/reset-password", "/invites/"];

async function request(method, path, body, raw = false) {
    const headers = { "X-Requested-With": "ScopeLedger" };
    const opts = { method, headers, credentials: "same-origin" };
    if (body !== undefined) { headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
    let res;
    try { res = await fetch("/api" + path, opts); }
    catch { throw new ApiError("Cannot reach the server. Check your connection.", 0, "NETWORK"); }
    if (raw && res.ok) return res;
    let data = null;
    try { data = await res.json(); } catch { /* empty body */ }
    if (!res.ok) {
        if (res.status === 401 && !PUBLIC_PATHS.some((p) => path.startsWith(p))) onUnauthorized();
        const err = (data && data.error) || {};
        throw new ApiError(err.message || `Request failed (${res.status}).`, res.status, err.code, err.details);
    }
    return data;
}

export const api = {
    get: (p) => request("GET", p),
    post: (p, b = {}) => request("POST", p, b),
    patch: (p, b) => request("PATCH", p, b),
    del: (p) => request("DELETE", p),
    async download(path, filename) {
        const res = await request("GET", path, undefined, true);
        const url = URL.createObjectURL(await res.blob());
        const a = document.createElement("a");
        a.href = url; a.download = filename;
        document.body.append(a); a.click(); a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 2000);
    },
};
