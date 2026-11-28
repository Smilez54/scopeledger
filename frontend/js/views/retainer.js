import { api } from "../api.js";
import { h, mount, credits, usd, usd2, date, titleCase } from "../util.js";
import { state, isStaff, isAdmin, navigate, dueToIso } from "../state.js";
import { burnBar, countdown, empty, fail, formModal, priorityChip, slaChip, spinner, statusChip, statusLabel, toast } from "../ui.js";
import { openDeliverable } from "./deliverable.js";
import { renderScope } from "./scope.js";
import { renderLedger } from "./ledger.js";

const FILTERS = [["ALL", "All"], ["BACKLOG", "Backlog"], ["IN_PROGRESS", "In progress"], ["IN_REVIEW", "In review"], ["REVISION_REQUESTED", "Revision"], ["APPROVED", "Approved"]];
const POLICY_TEXT = {
    HARD_CAP: "Hard cap: work and sign-offs are blocked once credits run out.",
    WARN: "Warn: overage is allowed and flagged to both sides.",
    BILL: "Bill: overage is allowed and billed at the hourly rate.",
};

export async function renderRetainer(view, id, tab = "deliverables") {
    mount(view, spinner());
    let retainer;
    try { ({ retainer } = await api.get(`/retainers/${id}`)); } catch (e) { fail(e); return navigate("/"); }

    const reload = () => renderRetainer(view, id, tab);
    const body = h("div", {});
    const staff = isStaff();

    const burn = burnBar({ spent: retainer.period_debited, committed: retainer.committed_credits, capacity: Math.max(retainer.period_capacity, 1) });
    const header = h("div", {},
        h("a", { href: "#/", class: "muted", style: { textDecoration: "none", fontSize: "14px" } }, "← Overview"),
        h("div", { class: "row between wrap", style: { margin: "20px 0 8px", alignItems: "flex-start" } },
            h("div", { style: { minWidth: "0", flex: "1" } },
                h("div", { class: "row wrap" }, h("span", { class: "chip solid" }, retainer.org_name),
                    retainer.status !== "ACTIVE" ? h("span", { class: "chip warn" }, titleCase(retainer.status)) : null),
                h("h1", { class: "display", style: { fontSize: "clamp(32px, 5vw, 56px)", marginTop: "16px" } }, retainer.title)),
            h("div", { class: "row wrap" },
                isAdmin() ? h("button", { class: "btn", onclick: () => adjust(retainer, reload) }, "Adjust credits") : null,
                isAdmin() ? h("button", { class: "btn", onclick: () => settings(retainer, reload) }, "Terms") : null,
                staff ? h("button", { class: "btn primary", onclick: () => newDeliverable(retainer, reload) }, "New deliverable") : null)),
        h("p", { class: "muted" }, `Period ${retainer.period ? `${date(retainer.period.period_start)} – ${date(retainer.period.period_end)}` : "—"} · ${usd(retainer.hourly_rate_usd)}/hour · ${retainer.sla_response_hours}h response SLA`),
        h("div", { class: "card", style: { marginTop: "36px" } },
            h("div", { class: "grid-3", style: { alignItems: "end" } },
                h("div", {}, h("div", { class: "label" }, "Credits remaining"), h("div", { class: `big-num ${retainer.credit_balance < 0 ? "neg" : ""}`, style: { marginTop: "10px" } }, credits(retainer.credit_balance)),
                    h("div", { class: "hint" }, `≈ ${usd(retainer.balance_usd_value)} of work`)),
                h("div", {}, h("div", { class: "label" }, "Runway"),
                    h("div", { class: "big-num", style: { marginTop: "10px" } }, retainer.runway_days ? `${Math.round(retainer.runway_days)}d` : "—"),
                    h("div", { class: "hint" }, retainer.runway_days ? `At ${credits(retainer.burn_rate_per_day)} cr/day · depletes ~${date(retainer.projected_depletion_date)}` : "Not enough burn history yet")),
                h("div", {}, h("div", { class: "label" }, "Available after in-flight work"),
                    h("div", { class: "big-num", style: { marginTop: "10px" } }, credits(retainer.available_credits)),
                    h("div", { class: "hint" }, `${credits(retainer.committed_credits)} credits committed to open work`))),
            burn,
            h("p", { class: "hint", style: { marginTop: "16px" } }, POLICY_TEXT[retainer.overage_policy] + (retainer.rollover_policy === "ROLLOVER" ? ` Up to ${credits(retainer.rollover_cap)} credits roll over.` : " Unused credits expire each period."))));

    const tabs = [["deliverables", "Deliverables"], ["scope", retainer.pending_scope_requests ? `Scope changes (${retainer.pending_scope_requests})` : "Scope changes"], ["ledger", "Ledger"], ["billing", "Billing"]];
    const tabBar = h("div", { class: "tabs" }, tabs.map(([key, label]) =>
        h("button", { class: `tab ${tab === key ? "active" : ""}`, onclick: () => navigate(`/retainer/${id}/${key}`) }, label)));

    mount(view, h("div", { class: "container page" }, header, tabBar, body));
    body.append(spinner());
    try {
        const slot = h("div", {});
        if (tab === "scope") await renderScope(slot, retainer, reload);
        else if (tab === "ledger") await renderLedger(slot, retainer, reload);
        else if (tab === "billing") await renderBilling(slot, retainer);
        else await renderDeliverables(slot, retainer, reload);
        mount(body, slot);
    } catch (e) { fail(e); mount(body, empty("Could not load this tab.")); }
}

async function renderDeliverables(slot, retainer, reload) {
    const { deliverables } = await api.get(`/retainers/${retainer.id}/deliverables?limit=500`);
    let filter = "ALL";
    const list = h("div", { class: "card flat" });
    const filters = h("div", { class: "filters", style: { marginBottom: "20px" } });
    function draw() {
        mount(filters, FILTERS.map(([k, label]) => {
            const count = k === "ALL" ? deliverables.length : deliverables.filter((d) => d.status === k).length;
            return h("button", { class: `filter ${filter === k ? "active" : ""}`, onclick: () => { filter = k; draw(); } }, `${label} ${count}`);
        }));
        const shown = deliverables.filter((d) => filter === "ALL" || d.status === filter);
        mount(list, shown.length ? shown.map((d) => row(d)) : empty("Nothing here."));
    }
    function row(d) {
        const clock = d.status === "APPROVED" ? null : (d.sla.delivery.state === "MET" || d.sla.delivery.state === "MET_LATE") ? d.sla.response : d.sla.delivery;
        return h("div", { class: "list-row deliverable-row", role: "button", tabindex: 0, onclick: () => openDeliverable(d.id, reload),
            onkeydown: (e) => { if (e.key === "Enter") openDeliverable(d.id, reload); } },
            h("div", { style: { minWidth: "0" } }, h("div", { class: "row-title" }, d.title),
                h("div", { class: "row wrap", style: { marginTop: "6px", gap: "8px" } }, priorityChip(d.priority),
                    d.is_out_of_scope ? h("span", { class: "chip warn" }, "Add-on") : null)),
            h("div", {}, statusChip(d.status)),
            h("div", { class: "hide-sm" }, d.estimated_credits > 0 ? h("div", {},
                h("div", { class: "hint" }, `${credits(d.actual_credits)} / ${credits(d.estimated_credits)} cr`),
                burnBar({ spent: d.actual_credits, capacity: d.estimated_credits, thin: true, legend: false })) : null),
            h("div", { class: "hide-sm" }, clock ? countdown(clock.due_at, clock.state) : h("span", { class: "muted" }, "—")));
    }
    draw();
    slot.append(filters, list);
}

async function renderBilling(slot, retainer) {
    const { periods } = await api.get(`/retainers/${retainer.id}/billing`);
    const cols = ["Period", "Allocated", "Burned", "Expired", "Add-ons", "Overage", "Billable"];
    slot.append(
        h("div", { class: "grid-3", style: { marginBottom: "32px" } },
            infoCard("Hourly rate", usd(retainer.hourly_rate_usd), `${credits(retainer.credits_per_hour)} credit per hour`),
            infoCard("Overage this period", usd2(retainer.overage_usd_this_period), titleCase(retainer.overage_policy)),
            infoCard("Burn rate", `${credits(retainer.burn_rate_per_day)}/day`, `Last ${retainer.window_days} days`)),
        h("div", { class: "card flat scroll-x" }, h("table", { class: "table" },
            h("thead", {}, h("tr", {}, cols.map((c, i) => h("th", { class: i ? "num" : "" }, c)))),
            h("tbody", {}, [...periods].reverse().map((p) => h("tr", {},
                h("td", {}, `#${p.seq}`, h("div", { class: "hint" }, `${date(p.period_start)} – ${date(p.period_end)}${p.closed ? "" : " (current)"}`)),
                h("td", { class: "num" }, credits(p.allocated)), h("td", { class: "num" }, credits(p.debited)),
                h("td", { class: "num" }, p.expired ? credits(p.expired) : "—"),
                h("td", { class: "num" }, p.addon_credits ? `${credits(p.addon_credits)} (${usd(p.addon_usd)})` : "—"),
                h("td", { class: "num" }, p.overage_usd ? usd2(p.overage_usd) : "—"),
                h("td", { class: "num" }, usd2(p.billable_usd))))))));
}

const infoCard = (label, value, sub) => h("div", { class: "card" }, h("div", { class: "label" }, label), h("div", { class: "big-num", style: { fontSize: "40px", marginTop: "10px" } }, value), h("div", { class: "hint" }, sub));

function newDeliverable(retainer, reload) {
    formModal({
        title: "New deliverable", subtitle: "In-scope work. Anything beyond the retainer needs a scope change the client approves.", submitLabel: "Create",
        fields: [
            { name: "title", label: "Title", required: true, maxlength: 200 },
            { name: "description", label: "Description", type: "textarea", required: true, maxlength: 4000 },
            { name: "priority", label: "Priority", type: "select", options: ["LOW", "MEDIUM", "HIGH", "CRITICAL"], value: "MEDIUM" },
            { name: "credits", label: "Estimated credits", type: "number", step: "0.5", min: "0", required: true, value: 10 },
            { name: "due", label: "Delivery due", type: "date", required: true }],
        onSubmit: async (v, close) => {
            const res = await api.post(`/retainers/${retainer.id}/deliverables`, { title: v.title, description: v.description, priority: v.priority, estimated_credits: Number(v.credits), sla_due_at: dueToIso(v.due) });
            close(); toast(res.deliverable.warnings?.[0] || "Deliverable created"); reload();
        },
    });
}

function adjust(retainer, reload) {
    formModal({
        title: "Adjust credits", subtitle: "Recorded permanently on the ledger with your name.", submitLabel: "Post to ledger",
        fields: [
            { name: "entry_type", label: "Type", type: "select", options: [{ value: "ADJUSTMENT", label: "Adjustment (+ top-up / − correction)" }, { value: "REFUND", label: "Refund (+ credits back)" }] },
            { name: "credits", label: "Credits", type: "number", step: "0.5", required: true, hint: "Use a negative number to deduct." },
            { name: "note", label: "Reason (shown to the client)", required: true, maxlength: 300 }],
        onSubmit: async (v, close) => { await api.post(`/retainers/${retainer.id}/credits`, { entry_type: v.entry_type, credits: Number(v.credits), note: v.note }); close(); toast("Ledger updated"); reload(); },
    });
}

function settings(retainer, reload) {
    formModal({
        title: "Retainer terms", subtitle: "Monthly credits and rollover apply from the next renewal.", submitLabel: "Save terms",
        fields: [
            { name: "status", label: "Status", type: "select", options: ["ACTIVE", "PAUSED", "ARCHIVED"], value: retainer.status },
            { name: "monthly_credits", label: "Monthly credits", type: "number", step: "1", min: "1", value: retainer.monthly_credits },
            { name: "hourly_rate_usd", label: "Hourly rate (USD)", type: "number", step: "1", min: "1", value: retainer.hourly_rate_usd },
            { name: "sla_response_hours", label: "Response SLA (hours)", type: "number", min: "1", value: retainer.sla_response_hours },
            { name: "overage_policy", label: "When credits run out", type: "select", value: retainer.overage_policy,
                options: [{ value: "HARD_CAP", label: "Hard cap (block)" }, { value: "WARN", label: "Warn only" }, { value: "BILL", label: "Bill the overage" }] },
            { name: "rollover_policy", label: "Unused credits", type: "select", value: retainer.rollover_policy, options: [{ value: "NONE", label: "Expire each period" }, { value: "ROLLOVER", label: "Roll over (up to cap)" }] },
            { name: "rollover_cap", label: "Rollover cap (credits)", type: "number", min: "0", value: retainer.rollover_cap }],
        onSubmit: async (v, close) => {
            await api.patch(`/retainers/${retainer.id}`, { status: v.status, monthly_credits: Number(v.monthly_credits), hourly_rate_usd: Number(v.hourly_rate_usd),
                sla_response_hours: Number(v.sla_response_hours), overage_policy: v.overage_policy, rollover_policy: v.rollover_policy, rollover_cap: Number(v.rollover_cap) });
            close(); toast("Terms updated"); reload();
        },
    });
}
