import { h, mount, append, clear, credits, duration, titleCase } from "./util.js";

// ---------- toasts ----------
export function toast(message, kind = "ok") {
    const host = document.getElementById("toasts");
    const el = h("div", { class: `toast ${kind === "error" ? "error" : ""}` }, message);
    host.append(el);
    setTimeout(() => el.remove(), kind === "error" ? 6000 : 3200);
}
export const fail = (err) => toast(err && err.message ? err.message : String(err), "error");

// ---------- overlays ----------
export function openOverlay(content, { side = "left", wide = false, onClose } = {}) {
    const overlay = h("div", { class: `overlay ${side === "right" ? "right" : ""}`, role: "dialog", "aria-modal": "true" });
    const panel = h("div", { class: side === "right" ? "drawer" : `modal ${wide ? "wide" : ""}` }, content);
    overlay.append(panel);
    const close = () => {
        document.removeEventListener("keydown", onKey);
        overlay.remove();
        if (onClose) onClose();
    };
    const onKey = (e) => { if (e.key === "Escape" && overlay === [...document.querySelectorAll(".overlay")].pop()) close(); };
    overlay.addEventListener("mousedown", (e) => { if (e.target === overlay) close(); });
    document.addEventListener("keydown", onKey);
    document.body.append(overlay);
    const focusable = panel.querySelector("input, textarea, select, button");
    if (focusable && side !== "right") focusable.focus();
    return { close, panel, overlay };
}

export function modalHead(title, close, subtitle) {
    return h("div", { class: "modal-head" },
        h("div", {}, h("h2", {}, title), subtitle ? h("p", { class: "muted" }, subtitle) : null),
        h("button", { class: "btn ghost icon", "aria-label": "Close", onclick: close }, "✕"));
}

/** Generic form dialog. fields: {name,label,type,options,required,hint,value,rows,min,step} */
export function formModal({ title, subtitle, fields, submitLabel = "Save", danger = false, wide = false, onSubmit }) {
    const errorEl = h("div", { class: "error-text", role: "alert" });
    const inputs = {};
    const nodes = fields.map((f) => {
        let input;
        if (f.type === "select") {
            input = h("select", { name: f.name }, f.options.map((o) => h("option", { value: o.value ?? o }, o.label ?? titleCase(o))));
        } else if (f.type === "textarea") {
            input = h("textarea", { name: f.name, rows: f.rows || 4, maxlength: f.maxlength });
        } else {
            input = h("input", { name: f.name, type: f.type || "text", min: f.min, max: f.max, step: f.step, maxlength: f.maxlength,
                autocomplete: f.type === "password" ? "new-password" : "off" });
        }
        if (f.required) input.required = true;
        if (f.value !== undefined) input.value = f.value;
        inputs[f.name] = input;
        return h("label", { class: "field" }, h("span", {}, f.label), input, f.hint ? h("div", { class: "hint" }, f.hint) : null);
    });
    const submit = h("button", { class: `btn ${danger ? "danger" : "primary"}`, type: "submit" }, submitLabel);
    const cancel = h("button", { class: "btn", type: "button" }, "Cancel");
    const form = h("form", { novalidate: false }, nodes, errorEl, h("div", { class: "row", style: { justifyContent: "flex-end" } }, cancel, submit));
    const { close } = openOverlay([modalHead(title, () => close(), subtitle), form], { wide });
    cancel.addEventListener("click", close);
    form.addEventListener("submit", async (e) => {
        e.preventDefault();
        const values = Object.fromEntries(fields.map((f) => [f.name, inputs[f.name].value]));
        submit.disabled = true; errorEl.textContent = "";
        try { await onSubmit(values, close); }
        catch (err) { errorEl.textContent = err.message || String(err); submit.disabled = false; }
    });
    return { close, inputs };
}

export function confirmModal({ title, message, confirmLabel = "Confirm", danger = false, onConfirm }) {
    const errorEl = h("div", { class: "error-text" });
    const ok = h("button", { class: `btn ${danger ? "danger" : "primary"}` }, confirmLabel);
    const cancel = h("button", { class: "btn" }, "Cancel");
    const { close } = openOverlay([modalHead(title, () => close()), h("p", { class: "muted" }, message), errorEl,
        h("div", { class: "row", style: { justifyContent: "flex-end", marginTop: "20px" } }, cancel, ok)]);
    cancel.addEventListener("click", close);
    ok.addEventListener("click", async () => {
        ok.disabled = true;
        try { await onConfirm(close); } catch (err) { errorEl.textContent = err.message; ok.disabled = false; }
    });
}

// ---------- live SLA countdowns ----------
const clocks = new Set();
function paint(span) {
    const { due, state } = span._clock;
    if (state === "MET") { span.textContent = "Met"; return false; }
    if (state === "MET_LATE") { span.textContent = "Met late"; return false; }
    const secs = (new Date(due).getTime() - Date.now()) / 1000;
    if (secs <= 0) { span.textContent = `Overdue ${duration(secs)}`; span.className = "countdown BREACHED"; }
    else { span.textContent = `${duration(secs)} left`; span.className = `countdown ${state === "AT_RISK" ? "AT_RISK" : ""}`; }
    return true;
}
export function countdown(dueIso, state) {
    const span = h("span", { class: `countdown ${state}`, title: `Due ${new Date(dueIso).toLocaleString()}` });
    span._clock = { due: dueIso, state };
    if (paint(span)) clocks.add(span);
    return span;
}
setInterval(() => {
    for (const span of clocks) {
        if (!span.isConnected) { clocks.delete(span); continue; }
        paint(span);
    }
}, 1000);

// ---------- components ----------
export function burnBar({ spent, committed = 0, capacity, thin = false, legend = true }) {
    const cap = Math.max(capacity, 0.0001);
    const spentPct = Math.min(100, (spent / cap) * 100);
    const commitPct = Math.min(100 - spentPct, (committed / cap) * 100);
    const over = spent + committed > capacity;
    const segSpent = h("div", { class: `burn-seg ${spent > capacity ? "over" : "spent"}` });
    const segCommit = h("div", { class: `burn-seg ${over ? "over" : "committed"}` });
    requestAnimationFrame(() => requestAnimationFrame(() => { segSpent.style.width = spentPct + "%"; segCommit.style.width = commitPct + "%"; }));
    return h("div", { class: `burn ${thin ? "thin" : ""}` },
        h("div", { class: "burn-track", role: "img", "aria-label": `${credits(spent)} of ${credits(capacity)} credits used` }, segSpent, segCommit),
        legend ? h("div", { class: "burn-legend" },
            h("span", {}, h("i", { class: "dot spent" }), `${credits(spent)} burned`),
            committed > 0 ? h("span", {}, h("i", { class: "dot committed" }), `${credits(committed)} in flight`) : null,
            h("span", {}, `${credits(capacity)} total`)) : null);
}

const STATUS_LABEL = { BACKLOG: "Backlog", IN_PROGRESS: "In progress", IN_REVIEW: "In review", REVISION_REQUESTED: "Revision requested", APPROVED: "Approved" };
export const statusLabel = (s) => STATUS_LABEL[s] || titleCase(s);
export const statusChip = (s) => h("span", { class: `chip ${s === "APPROVED" ? "invert" : "solid"}` }, statusLabel(s));
export const priorityChip = (p) => h("span", { class: `chip ${p === "CRITICAL" ? "bad" : p === "HIGH" ? "warn" : ""}` }, titleCase(p));
export function slaChip(label, state) {
    const cls = state === "BREACHED" ? "bad" : state === "AT_RISK" ? "warn" : state === "MET" ? "ok" : "";
    return h("span", { class: `chip ${cls}` }, label);
}
export const field = (label, input, hint) => h("label", { class: "field" }, h("span", {}, label), input, hint ? h("div", { class: "hint" }, hint) : null);
export const spinner = () => h("div", { class: "spinner", role: "progressbar", "aria-label": "Loading" });
export const empty = (text) => h("div", { class: "empty" }, text);
export const stat = (label, value, sub) => h("div", { class: "stat" }, h("div", { class: "label" }, label), h("div", { class: "num" }, value), sub ? h("div", { class: "sub" }, sub) : null);
export { mount, append, clear };
