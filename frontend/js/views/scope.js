import { api } from "../api.js";
import { h, credits, usd, date, dateTime, titleCase } from "../util.js";
import { state, isStaff, isClient, dueToIso } from "../state.js";
import { formModal, confirmModal, toast, fail, empty, priorityChip } from "../ui.js";

const STATUS_CLASS = { REQUESTED: "", PENDING: "warn", APPROVED: "ok", REJECTED: "bad", CANCELLED: "" };
const STATUS_TEXT = { REQUESTED: "Awaiting studio quote", PENDING: "Awaiting client approval", APPROVED: "Approved", REJECTED: "Rejected", CANCELLED: "Cancelled" };

export async function renderScope(container, retainer, reload) {
    const { scope_requests: list } = await api.get(`/retainers/${retainer.id}/scope-requests`);
    const staff = isStaff();

    const header = h("div", { class: "row between", style: { marginBottom: "24px" } },
        h("div", {}, h("h3", { class: "section", style: { marginBottom: "4px" } }, "Scope changes"),
            h("p", { class: "muted" }, "Extra work is never absorbed silently: nothing is booked until the client approves a quote.")),
        h("button", { class: "btn primary", onclick: () => newRequest(retainer, reload) }, staff ? "Quote a scope change" : "Request new work"));

    const cards = list.length ? list.map((r) => card(r, retainer, reload)) : [h("div", { class: "card" }, empty("No scope changes yet."))];
    container.append(header, h("div", { style: { display: "grid", gap: "16px" } }, cards));
}

function card(r, retainer, reload) {
    const canDecide = r.status === "PENDING" && (state.user.role === "CLIENT" || state.user.role === "ADMIN");
    const canQuote = isStaff() && (r.status === "REQUESTED" || r.status === "PENDING");
    const canCancel = (r.status === "REQUESTED" || r.status === "PENDING") && (r.requested_by === state.user.id || state.user.role === "ADMIN");
    const buttons = [];
    if (canDecide) {
        buttons.push(h("button", { class: "btn primary", onclick: () => approve(r, retainer, reload) }, "Approve quote"));
        buttons.push(h("button", { class: "btn", onclick: () => reject(r, reload) }, "Reject"));
    }
    if (canQuote) buttons.push(h("button", { class: "btn", onclick: () => quote(r, reload) }, r.status === "PENDING" ? "Re-quote" : "Add quote"));
    if (canCancel) buttons.push(h("button", { class: "btn ghost", onclick: () => confirmModal({
        title: "Cancel request", message: `Cancel “${r.title}”? This is recorded on the ledger.`, confirmLabel: "Cancel request", danger: true,
        onConfirm: async (close) => { await api.post(`/scope-requests/${r.id}/cancel`); close(); toast("Request cancelled"); reload(); } }) }, "Cancel"));

    return h("div", { class: "card", id: `scope-${r.id}` },
        h("div", { class: "row between wrap" },
            h("div", { class: "row wrap" }, h("span", { class: `chip ${STATUS_CLASS[r.status]}` }, STATUS_TEXT[r.status]), priorityChip(r.priority)),
            r.estimated_credits ? h("div", { style: { textAlign: "right" } },
                h("div", { class: "big-num", style: { fontSize: "36px" } }, `${credits(r.estimated_credits)} cr`),
                h("div", { class: "hint" }, `${usd(r.billable_usd)} billable at ${usd(retainer.hourly_rate_usd)}/h`)) : h("span", { class: "muted" }, "Not quoted yet")),
        h("h2", { class: "title", style: { margin: "16px 0 8px", fontSize: "22px" } }, r.title),
        h("p", { class: "desc" }, r.description),
        h("p", { class: "hint", style: { marginTop: "14px" } },
            `Requested by ${r.requested_by_name} · ${dateTime(r.created_at)}` +
            (r.sla_due_at ? ` · Delivery ${date(r.sla_due_at)}` : "") +
            (r.decided_by_name ? ` · Decided by ${r.decided_by_name}` : "")),
        r.decision_note ? h("p", { class: "hint" }, `Note: ${r.decision_note}`) : null,
        buttons.length ? h("div", { class: "actions" }, buttons) : null);
}

function approve(r, retainer, reload) {
    confirmModal({
        title: "Approve scope change",
        message: `Approving “${r.title}” adds ${credits(r.estimated_credits)} credits (${usd(r.billable_usd)} billable) to the retainer and creates the deliverable. The approval is recorded on the tamper-evident ledger.`,
        confirmLabel: `Approve · ${usd(r.billable_usd)}`,
        onConfirm: async (close) => { await api.post(`/scope-requests/${r.id}/decide`, { decision: "APPROVE" }); close(); toast("Approved. Ledger updated."); reload(); },
    });
}

function reject(r, reload) {
    formModal({
        title: "Reject scope change", submitLabel: "Reject", danger: true,
        fields: [{ name: "note", label: "Reason", type: "textarea", required: true, maxlength: 500 }],
        onSubmit: async (v, close) => { await api.post(`/scope-requests/${r.id}/decide`, { decision: "REJECT", note: v.note }); close(); toast("Rejected"); reload(); },
    });
}

function quote(r, reload) {
    formModal({
        title: "Quote scope change", subtitle: r.title, submitLabel: "Send quote to client",
        fields: [
            { name: "credits", label: "Estimated credits", type: "number", step: "0.5", min: "0.5", required: true, value: r.estimated_credits ?? "" },
            { name: "due", label: "Delivery date", type: "date", required: true, value: r.sla_due_at ? r.sla_due_at.slice(0, 10) : "" }],
        onSubmit: async (v, close) => {
            await api.post(`/scope-requests/${r.id}/quote`, { estimated_credits: Number(v.credits), sla_due_at: dueToIso(v.due) });
            close(); toast("Quote sent"); reload();
        },
    });
}

function newRequest(retainer, reload) {
    const staff = isStaff();
    const fields = [
        { name: "title", label: "Title", required: true, maxlength: 200 },
        { name: "description", label: "Describe the work", type: "textarea", required: true, maxlength: 4000 },
        { name: "priority", label: "Priority", type: "select", options: ["LOW", "MEDIUM", "HIGH", "CRITICAL"], value: "MEDIUM" }];
    if (staff) fields.push(
        { name: "credits", label: "Estimated credits", type: "number", step: "0.5", min: "0.5", required: true },
        { name: "due", label: "Delivery date", type: "date", required: true });
    formModal({
        title: staff ? "Quote a scope change" : "Request new work",
        subtitle: staff ? "The client must approve before any credits are added." : "The studio will reply with a credit quote for you to approve.",
        submitLabel: staff ? "Send quote" : "Submit request", fields,
        onSubmit: async (v, close) => {
            const body = { title: v.title, description: v.description, priority: v.priority };
            if (staff) { body.estimated_credits = Number(v.credits); body.sla_due_at = dueToIso(v.due); }
            await api.post(`/retainers/${retainer.id}/scope-requests`, body);
            close(); toast(staff ? "Quote sent to client" : "Request submitted"); reload();
        },
    });
}
