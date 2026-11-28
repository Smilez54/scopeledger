import { api } from "../api.js";
import { h, mount, credits, usd2, date, titleCase } from "../util.js";
import { state, isClient, navigate } from "../state.js";
import { burnBar, countdown, empty, fail, slaChip, spinner, stat, statusLabel } from "../ui.js";
import { openDeliverable } from "./deliverable.js";

const RANK = { BREACHED: 2, AT_RISK: 1 };
function worstClock(sla) {
    const clocks = [sla.delivery, sla.response];
    return clocks.sort((x, y) => (RANK[y.state] || 0) - (RANK[x.state] || 0))[0];
}

function greeting() {
    const hr = new Date().getHours();
    return hr < 12 ? "Good morning" : hr < 18 ? "Good afternoon" : "Good evening";
}

export async function renderOverview(view) {
    mount(view, spinner());
    let data;
    try { data = await api.get("/dashboard"); } catch (e) { fail(e); return; }
    const client = isClient();
    const risk = data.sla_counts.AT_RISK + data.sla_counts.BREACHED;
    const first = state.user.full_name.split(" ")[0];

    const sentence = data.totals.awaiting_review
        ? `${data.totals.awaiting_review} deliverable${data.totals.awaiting_review === 1 ? " is" : "s are"} waiting for ${client ? "your review" : "client review"}.`
        : risk ? `${risk} deliverable${risk === 1 ? " needs" : "s need"} attention.` : "Everything is on track.";

    const stats = h("div", { class: "stats" },
        stat("Credits remaining", credits(data.totals.credit_balance), `across ${data.retainers.length} retainer${data.retainers.length === 1 ? "" : "s"}`),
        stat(client ? "Awaiting your review" : "Awaiting client review", data.totals.awaiting_review, "in review now"),
        stat("SLA at risk", risk, data.sla_counts.BREACHED ? `${data.sla_counts.BREACHED} breached` : "none breached"),
        client ? stat("Decisions pending", data.pending_scope_requests.filter((p) => p.status === "PENDING").length, "scope changes to approve")
            : stat("Overage this period", usd2(data.totals.overage_usd), "billable"));

    const cards = data.retainers.map((r) => h("div", { class: "card link", role: "link", tabindex: 0, onclick: () => navigate(`/retainer/${r.id}`),
        onkeydown: (e) => { if (e.key === "Enter") navigate(`/retainer/${r.id}`); } },
        h("div", { class: "row between" }, h("span", { class: "chip solid" }, r.org_name),
            r.pending_scope_requests ? h("span", { class: "chip warn" }, `${r.pending_scope_requests} scope pending`) : null),
        h("h2", { class: "title", style: { margin: "18px 0 22px", fontSize: "22px" } }, r.title),
        h("div", { class: "row between", style: { alignItems: "flex-end" } },
            h("div", {}, h("div", { class: "big-num" }, credits(r.credit_balance)), h("div", { class: "hint" }, "credits remaining")),
            h("div", { style: { textAlign: "right" } }, h("div", { class: "v", style: { fontSize: "22px", fontWeight: 600, letterSpacing: "-0.03em" } }, r.runway_days ? `${Math.round(r.runway_days)} days` : "—"),
                h("div", { class: "hint" }, "runway"))),
        burnBar({ spent: r.period_debited, committed: r.committed_credits, capacity: Math.max(r.period_capacity, 1) })));

    const attention = data.attention.length ? h("div", { class: "card flat" }, data.attention.map((a) =>
        h("div", { class: "list-row", style: { gridTemplateColumns: "minmax(0,2fr) 1fr 1fr" }, role: "button", tabindex: 0, onclick: () => openDeliverable(a.id, () => renderOverview(view)) },
            h("div", {}, h("div", { class: "row-title" }, a.title), h("div", { class: "hint" }, `${a.org_name} · ${statusLabel(a.status)}`)),
            h("div", {}, slaChip(a.sla.state === "BREACHED" ? "Breached" : "At risk", a.sla.state)),
            h("div", {}, (() => { const c = worstClock(a.sla); return countdown(c.due_at, c.state); })())))) : h("div", { class: "card" }, empty("Nothing needs attention."));

    const pending = data.pending_scope_requests.length ? h("div", { class: "card flat" }, data.pending_scope_requests.map((p) =>
        h("div", { class: "list-row", style: { gridTemplateColumns: "minmax(0,2fr) 1fr 1fr" }, role: "button", tabindex: 0, onclick: () => navigate(`/retainer/${p.retainer_id}/scope`) },
            h("div", {}, h("div", { class: "row-title" }, p.title), h("div", { class: "hint" }, p.org_name)),
            h("div", {}, h("span", { class: `chip ${p.status === "PENDING" ? "warn" : ""}` }, p.status === "PENDING" ? "Awaiting approval" : "Needs quote")),
            h("div", { class: "muted" }, p.estimated_credits ? `${credits(p.estimated_credits)} credits` : "—")))) : null;

    mount(view, h("div", { class: "container page" },
        h("div", { class: "stack" },
            h("div", {}, h("h1", { class: "display" }, `${greeting()}, ${first}.`), h("p", { class: "lede" }, sentence)),
            stats,
            h("div", {}, h("h3", { class: "section" }, "Retainers"),
                data.retainers.length ? h("div", { class: "grid-2" }, cards) : h("div", { class: "card" }, empty("No retainers yet. An admin can onboard a client from the Team page."))),
            h("div", {}, h("h3", { class: "section" }, "Needs attention"), attention),
            pending ? h("div", {}, h("h3", { class: "section" }, client ? "Awaiting your decision" : "Scope changes in flight"), pending) : null)));
}
