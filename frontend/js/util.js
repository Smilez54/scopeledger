// DOM + formatting helpers. The UI never uses innerHTML: every string reaches the page via
// textContent / setAttribute, so user-supplied text (titles, notes, org names) cannot inject markup.

const SVG_NS = "http://www.w3.org/2000/svg";

export function h(tag, props, ...children) {
    const el = document.createElement(tag);
    for (const [key, val] of Object.entries(props || {})) {
        if (val === null || val === undefined || val === false) continue;
        if (key === "class") el.className = val;
        else if (key === "style") Object.assign(el.style, val); // CSSOM, allowed by the CSP
        else if (key === "dataset") Object.assign(el.dataset, val);
        else if (key.startsWith("on") && typeof val === "function") el.addEventListener(key.slice(2).toLowerCase(), val);
        else if (val === true) el.setAttribute(key, "");
        else el.setAttribute(key, String(val));
    }
    append(el, children);
    return el;
}

export function append(el, children) {
    for (const c of children.flat(Infinity)) {
        if (c === null || c === undefined || c === false) continue;
        el.append(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return el;
}

export function clear(el) { while (el.firstChild) el.removeChild(el.firstChild); return el; }
export function mount(el, ...children) { clear(el); return append(el, children); }

const ICONS = {
    bell: "M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9M13.7 21a2 2 0 0 1-3.4 0",
    check: "M20 6 9 17l-5-5",
    x: "M18 6 6 18M6 6l12 12",
    download: "M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3",
    link: "M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.7 1.7M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.7-1.7",
    shield: "M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z",
    plus: "M12 5v14M5 12h14",
};
export function icon(name, size = 18) {
    const svg = document.createElementNS(SVG_NS, "svg");
    for (const [k, v] of Object.entries({ viewBox: "0 0 24 24", width: size, height: size, fill: "none", stroke: "currentColor",
        "stroke-width": 2, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" })) svg.setAttribute(k, v);
    const path = document.createElementNS(SVG_NS, "path");
    path.setAttribute("d", ICONS[name] || "");
    svg.append(path);
    return svg;
}

// ---------- formatting ----------
export const credits = (n) => (Math.round(Number(n) * 10) / 10).toLocaleString(undefined, { maximumFractionDigits: 1 });
export const usd = (n) => Number(n).toLocaleString(undefined, { style: "currency", currency: "USD", maximumFractionDigits: 0 });
export const usd2 = (n) => Number(n).toLocaleString(undefined, { style: "currency", currency: "USD" });
export const date = (iso) => (iso ? new Date(iso).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" }) : "—");
export const dateTime = (iso) => (iso ? new Date(iso).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "—");
export const short = (hash, n = 10) => (hash ? `${hash.slice(0, n)}…${hash.slice(-4)}` : "—");
export const titleCase = (s) => String(s).toLowerCase().replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());

export function relTime(iso) {
    const s = Math.round((Date.now() - new Date(iso).getTime()) / 1000);
    if (s < 60) return "just now";
    if (s < 3600) return `${Math.floor(s / 60)}m ago`;
    if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
    return `${Math.floor(s / 86400)}d ago`;
}

export function duration(totalSeconds) {
    let s = Math.abs(Math.round(totalSeconds));
    const d = Math.floor(s / 86400); s -= d * 86400;
    const hr = Math.floor(s / 3600); s -= hr * 3600;
    const m = Math.floor(s / 60); s -= m * 60;
    if (d > 0) return `${d}d ${hr}h`;
    if (hr > 0) return `${hr}h ${String(m).padStart(2, "0")}m`;
    return `${m}m ${String(s).padStart(2, "0")}s`;
}

export function parseHash() {
    const raw = location.hash.replace(/^#/, "") || "/";
    const [path, query = ""] = raw.split("?");
    return { path, query: Object.fromEntries(new URLSearchParams(query)), parts: path.split("/").filter(Boolean) };
}

export function fileToBase64(file) {
    return new Promise((resolve, reject) => {
        const r = new FileReader();
        r.onload = () => resolve(String(r.result).split(",")[1] || "");
        r.onerror = () => reject(new Error("Could not read file."));
        r.readAsDataURL(file);
    });
}
