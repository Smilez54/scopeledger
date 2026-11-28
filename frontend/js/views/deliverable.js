import { api } from "../api.js";
import { h, mount, credits, usd, dateTime, relTime, short, titleCase, fileToBase64 } from "../util.js";
import { state, isStaff, dueToIso } from "../state.js";
import { openOverlay, formModal, confirmModal, countdown, burnBar, statusChip, priorityChip, toast, fail, spinner, empty } from "../ui.js";

const SLA_LABEL = { ON_TRACK: "On track", AT_RISK: "At risk", BREACHED: "Breached", MET: "Met", MET_LATE: "Met late" };

export async function openDeliverable(id, onChange = () => {}) {
    const holder = h("div", {}, spinner());
    const { close } = openOverlay(holder, { side: "right" });
    let tab = "activity";

    async function load() {
        try {
            const { deliverable } = await api.get(`/deliverables/${id}`);
            render(deliverable);
        } catch (err) { fail(err); close(); }
    }
    const changed = async (msg) => { if (msg) toast(msg); await load(); onChange(); };
    const move = (d, status, body = {}) => api.post(`/deliverables/${d.id}/transition`, { status, ...body });

    function render(d) {
        const staff = isStaff();
        const role = state.user.role;
        const inFlight = d.status === "IN_PROGRESS" || d.status === "REVISION_REQUESTED";
        const usdValue = d.retainer.hourly_rate_usd / d.retainer.credits_per_hour;

        const actions = [];
        if (staff && d.status === "BACKLOG") actions.push(btn("Start work", "primary", () => move(d, "IN_PROGRESS").then(() => changed("Work started")).catch(fail)));
        if (staff && d.status === "REVISION_REQUESTED") actions.push(btn("Resume work", "primary", () => move(d, "IN_PROGRESS").then(() => changed("Work resumed")).catch(fail)));
        if (staff && inFlight) {
            actions.push(btn("Log time", "", () => logTime(d)));
            actions.push(btn("Submit for review", "primary", () => submitForReview(d)));
        }
        if (staff && d.status === "IN_PROGRESS") actions.push(btn("Back to backlog", "", () => move(d, "BACKLOG").then(() => changed("Moved to backlog")).catch(fail)));
        if (staff && ["BACKLOG", "IN_PROGRESS", "REVISION_REQUESTED"].includes(d.status)) actions.push(btn("Edit", "", () => edit(d)));
        if (d.status === "IN_REVIEW" && (role === "CLIENT" || role === "ADMIN")) {
            actions.push(btn("Approve & sign off", "primary", () => approve(d, usdValue)));
            actions.push(btn("Request revision", "", () => requestRevision(d)));
        }

        const view = h("div", {},
            h("div", { class: "row between" },
                h("div", { class: "row wrap" }, statusChip(d.status), priorityChip(d.priority),
                    d.is_out_of_scope ? h("span", { class: "chip warn" }, "Client-approved add-on") : null),
                h("button", { class: "btn ghost icon", "aria-label": "Close", onclick: close }, "✕")),
            h("h2", { class: "title", style: { margin: "20px 0 12px", fontSize: "34px", letterSpacing: "-0.04em" } }, d.title),
            h("p", { class: "desc" }, d.description),
            h("div", { class: "kv" },
                kv("Estimate", `${credits(d.estimated_credits)} cr`),
                kv(d.status === "APPROVED" ? "Billed" : "Logged", `${credits(d.actual_credits)} cr`, `≈ ${usd(d.actual_credits * usdValue)}`),
                kv("Version", `v${d.version}`)),
            d.estimated_credits > 0 ? burnBar({ spent: d.actual_credits, capacity: d.estimated_credits, thin: true }) : null,
            h("div", { class: "divider" }),
            h("div", { class: "grid-2" },
                clockBlock("First response", d.sla.response),
                clockBlock("Delivery (to review)", d.sla.delivery)),
            actions.length ? h("div", { class: "actions" }, actions) : null,
            d.signoff ? proof(d.signoff) : null,
            tabsBar(d),
            tabBody(d));
        mount(holder, view);
    }

    function kv(label, value, sub) { return h("div", {}, h("div", { class: "label" }, label), h("div", { class: "v" }, value), sub ? h("div", { class: "hint" }, sub) : null); }
    function btn(label, kind, fn) { return h("button", { class: `btn ${kind}`, onclick: fn }, label); }
    function clockBlock(label, c) {
        return h("div", {}, h("div", { class: "label" }, label),
            h("div", { class: "row", style: { marginTop: "6px" } }, countdown(c.due_at, c.state), h("span", { class: "hint" }, SLA_LABEL[c.state])));
    }

    function proof(so) {
        const details = h("pre", { class: "detail-box hidden" }, JSON.stringify(so.snapshot, null, 2));
        return h("div", { class: "proof" },
            h("div", { class: "row between wrap" }, h("strong", {}, "Sign-off record"),
                h("span", { class: "chip ok" }, so.on_behalf ? "Signed by admin on behalf" : "Signed by client")),
            h("div", { class: "hint", style: { marginTop: "8px" } }, `${so.signer_name} · ${dateTime(so.created_at)}`),
            h("span", { class: "mono" }, `snapshot sha256 ${so.snapshot_hash}`),
            h("div", { class: "hint", style: { marginTop: "10px" } }, "This hash is chained into the ledger. It proves exactly what was approved (title, description, version, credits, attachments)."),
            h("button", { class: "btn sm", style: { marginTop: "12px" }, onclick: () => details.classList.toggle("hidden") }, "View approved snapshot"),
            details);
    }

    function tabsBar(d) {
        const mk = (key, label) => h("button", { class: `tab ${tab === key ? "active" : ""}`, onclick: () => { tab = key; render(d); } }, label);
        return h("div", { class: "tabs", style: { margin: "40px 0 20px" } }, mk("activity", "Activity"),
            mk("time", `Time (${d.time_entries.length})`), mk("files", `Files (${d.attachments.length})`));
    }

    function tabBody(d) {
        if (tab === "time") return timeTab(d);
        if (tab === "files") return filesTab(d);
        return activityTab(d);
    }

    function activityTab(d) {
        const box = h("textarea", { placeholder: "Write a comment…", maxlength: 4000, "aria-label": "Comment" });
        const post = h("button", { class: "btn primary sm" }, "Post comment");
        post.addEventListener("click", async () => {
            if (!box.value.trim()) return;
            post.disabled = true;
            try { await api.post(`/deliverables/${d.id}/comments`, { body: box.value }); await changed(); } catch (e) { fail(e); post.disabled = false; }
        });
        return h("div", {}, h("div", { class: "activity" }, d.activity.length ? [...d.activity].reverse().map((a) =>
            h("div", { class: `act ${a.kind}` },
                h("div", { class: "who" }, `${a.actor_name} · ${titleCase(a.actor_role)} · ${relTime(a.created_at)}${a.kind === "COMMENT" ? "" : " · " + titleCase(a.kind)}`),
                h("div", { class: "body" }, a.body))) : empty("No activity yet.")),
            h("div", { class: "divider" }), box, h("div", { class: "row", style: { justifyContent: "flex-end", marginTop: "10px" } }, post));
    }

    function timeTab(d) {
        if (!d.time_entries.length) return empty(isStaff() ? "No time logged yet. Use “Log time” above." : "No time logged yet.");
        const total = d.time_entries.reduce((s, t) => s + t.hours, 0);
        return h("div", {}, h("div", { class: "scroll-x" }, h("table", { class: "table" },
            h("thead", {}, h("tr", {}, ["Date", "Who", "Note", "Hours", "Credits", ""].map((c, i) => h("th", { class: i >= 3 ? "num" : "" }, c)))),
            h("tbody", {}, d.time_entries.map((t) => h("tr", {},
                h("td", {}, t.logged_on), h("td", {}, t.user_name), h("td", { class: "muted" }, t.note || "—"),
                h("td", { class: "num" }, t.hours), h("td", { class: "num" }, credits(t.credits)),
                h("td", { class: "num" }, isStaff() && (t.user_id === state.user.id || state.user.role === "ADMIN") &&
                    ["IN_PROGRESS", "REVISION_REQUESTED"].includes(d.status) ?
                    h("button", { class: "btn sm ghost", onclick: () => api.del(`/time/${t.id}`).then(() => changed("Entry removed")).catch(fail) }, "Remove") : null)))))),
            h("p", { class: "hint", style: { marginTop: "12px" } }, `${total} hours total · ${credits(d.actual_credits)} credits`));
    }

    function filesTab(d) {
        const input = h("input", { type: "file", "aria-label": "Attach a file" });
        const upload = h("button", { class: "btn sm primary" }, "Upload");
        upload.addEventListener("click", async () => {
            const f = input.files[0];
            if (!f) return toast("Choose a file first.", "error");
            if (f.size > 2 * 1024 * 1024) return toast("Files are limited to 2 MB.", "error");
            upload.disabled = true;
            try {
                await api.post(`/deliverables/${d.id}/attachments`, { filename: f.name, mime: f.type, data: await fileToBase64(f) });
                await changed("File attached");
            } catch (e) { fail(e); upload.disabled = false; }
        });
        return h("div", {},
            d.attachments.length ? d.attachments.map((a) => h("div", { class: "attach" },
                h("div", { style: { flex: "1", minWidth: "0" } }, h("div", { class: "row-title" }, a.filename),
                    h("div", { class: "hint mono" }, `${(a.size / 1024).toFixed(1)} KB · sha256 ${short(a.sha256, 12)}`)),
                h("button", { class: "btn sm", onclick: () => api.download(`/attachments/${a.id}`, a.filename).catch(fail) }, "Download"))) : empty("No files attached."),
            d.status === "APPROVED" ? null : h("div", { class: "row", style: { marginTop: "20px" } }, input, upload));
    }

    // ---- actions ----
    function logTime(d) {
        formModal({
            title: "Log time", subtitle: `1 hour = ${credits(d.retainer.credits_per_hour)} credit(s)`, submitLabel: "Log time",
            fields: [
                { name: "hours", label: "Hours", type: "number", step: "0.25", min: "0.25", max: "24", required: true },
                { name: "logged_on", label: "Date", type: "date", value: new Date().toISOString().slice(0, 10), required: true },
                { name: "note", label: "What did you work on?", maxlength: 300 }],
            onSubmit: async (v, closeModal) => {
                await api.post(`/deliverables/${d.id}/time`, { hours: Number(v.hours), logged_on: v.logged_on, note: v.note });
                closeModal(); await changed("Time logged");
            },
        });
    }

    function submitForReview(d) {
        formModal({
            title: "Submit for client review", subtitle: "Credits are locked at submission and billed on client sign-off.", submitLabel: "Submit",
            fields: [{ name: "actual_credits", label: "Credits to bill", type: "number", step: "0.25", min: "0", required: true,
                value: d.actual_credits > 0 ? d.actual_credits : d.estimated_credits,
                hint: d.actual_credits > 0 ? `Defaults to your logged time (${credits(d.actual_credits)}).` : `Defaults to the estimate (${credits(d.estimated_credits)}).` }],
            onSubmit: async (v, closeModal) => {
                await move(d, "IN_REVIEW", { actual_credits: Number(v.actual_credits) });
                closeModal(); await changed("Submitted for review");
            },
        });
    }

    function edit(d) {
        const toDate = (iso) => iso.slice(0, 10);
        formModal({
            title: "Edit deliverable", subtitle: "Saving creates a new version.", submitLabel: "Save changes",
            fields: [
                { name: "title", label: "Title", value: d.title, required: true, maxlength: 200 },
                { name: "description", label: "Description", type: "textarea", value: d.description, required: true },
                { name: "priority", label: "Priority", type: "select", options: ["LOW", "MEDIUM", "HIGH", "CRITICAL"], value: d.priority },
                { name: "estimated_credits", label: "Estimated credits", type: "number", step: "0.5", min: "0", value: d.estimated_credits },
                { name: "due", label: "Delivery due", type: "date", value: toDate(d.sla_due_at) }],
            onSubmit: async (v, closeModal) => {
                const body = { title: v.title, description: v.description, priority: v.priority, estimated_credits: Number(v.estimated_credits) };
                if (v.due && v.due !== toDate(d.sla_due_at)) body.sla_due_at = dueToIso(v.due);
                await api.patch(`/deliverables/${d.id}`, body);
                closeModal(); await changed("Saved");
            },
        });
    }

    function approve(d, usdPerCredit) {
        const amount = d.actual_credits;
        confirmModal({
            title: "Approve & sign off",
            message: `You approve “${d.title}” (v${d.version}). ${credits(amount)} credits (≈ ${usd(amount * usdPerCredit)}) will be debited and a tamper-evident sign-off record is written to the ledger. This cannot be undone.`,
            confirmLabel: `Approve · ${credits(amount)} credits`,
            onConfirm: async (closeModal) => { await move(d, "APPROVED"); closeModal(); await changed("Signed off. Ledger updated."); },
        });
    }

    function requestRevision(d) {
        formModal({
            title: "Request a revision", submitLabel: "Send to studio",
            fields: [{ name: "note", label: "What needs to change?", type: "textarea", required: true, maxlength: 1000 }],
            onSubmit: async (v, closeModal) => { await move(d, "REVISION_REQUESTED", { note: v.note }); closeModal(); await changed("Revision requested"); },
        });
    }

    load();
}
