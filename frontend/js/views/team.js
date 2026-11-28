import { api } from "../api.js";
import { h, mount, date, dateTime, titleCase, relTime } from "../util.js";
import { state } from "../state.js";
import { confirmModal, empty, fail, formModal, modalHead, openOverlay, spinner, toast } from "../ui.js";

const TABS = [["users", "People"], ["onboard", "Onboard client"], ["orgs", "Organizations"], ["audit", "Audit trail"], ["system", "System"]];

export async function renderTeam(view, tab = "users") {
    const body = h("div", {});
    const nav = h("div", { class: "tabs" }, TABS.map(([k, label]) => h("button", { class: `tab ${tab === k ? "active" : ""}`, onclick: () => { location.hash = `#/team/${k}`; } }, label)));
    mount(view, h("div", { class: "container page" }, h("h1", { class: "display" }, "Team"),
        h("p", { class: "lede" }, "People, clients and the append-only audit trail."), nav, body));
    body.append(spinner());
    try {
        const slot = h("div", {});
        await ({ users, onboard, orgs, audit, system }[tab] || users)(slot, () => renderTeam(view, tab));
        mount(body, slot);
    } catch (e) { fail(e); mount(body, empty("Could not load.")); }
}

function showInvite(url, email) {
    const input = h("input", { readonly: true, value: url, "aria-label": "Invitation link" });
    const { close } = openOverlay([modalHead("Invitation ready", () => close()),
        h("p", { class: "muted", style: { marginBottom: "16px" } }, `An e-mail was queued for ${email}. You can also share this one-time link directly (valid 7 days). It lets them set their own password; you never see it.`),
        input, h("div", { class: "row", style: { justifyContent: "flex-end", marginTop: "16px" } },
            h("button", { class: "btn primary", onclick: async () => { input.select(); try { await navigator.clipboard.writeText(url); toast("Link copied"); } catch { toast("Press Ctrl/⌘+C to copy"); } } }, "Copy link"))]);
}

async function users(slot, reload) {
    const [{ users: list }, { organizations }] = await Promise.all([api.get("/admin/users"), api.get("/admin/organizations")]);
    const invite = () => formModal({
        title: "Invite someone", submitLabel: "Create invitation",
        fields: [
            { name: "full_name", label: "Full name", required: true, maxlength: 120 },
            { name: "email", label: "Email", type: "email", required: true },
            { name: "role", label: "Role", type: "select", options: [{ value: "CLIENT", label: "Client" }, { value: "LEAD", label: "Studio lead" }, { value: "ADMIN", label: "Studio admin" }] },
            { name: "org_id", label: "Client organization (for clients)", type: "select", options: [{ value: "", label: "—" }, ...organizations.map((o) => ({ value: o.id, label: o.name }))] }],
        onSubmit: async (v, close) => { const res = await api.post("/admin/users/invite", { ...v, org_id: v.org_id || undefined }); close(); showInvite(res.invite_url, v.email); reload(); },
    });
    const toggle = (u) => confirmModal({
        title: u.is_active ? "Deactivate user" : "Reactivate user",
        message: u.is_active ? `${u.full_name} will be signed out immediately and unable to sign in.` : `${u.full_name} will be able to sign in again.`,
        confirmLabel: u.is_active ? "Deactivate" : "Reactivate", danger: u.is_active,
        onConfirm: async (close) => { await api.patch(`/admin/users/${u.id}`, { is_active: !u.is_active }); close(); toast("Updated"); reload(); },
    });
    slot.append(h("div", { class: "row between", style: { marginBottom: "20px" } }, h("span", { class: "muted" }, `${list.filter((u) => !u.invited).length} people`),
        h("button", { class: "btn primary", onclick: invite }, "Invite")),
        h("div", { class: "card flat scroll-x" }, h("table", { class: "table" },
            h("thead", {}, h("tr", {}, ["Name", "Role", "Organization", "Status", "Last sign-in", ""].map((c) => h("th", {}, c)))),
            h("tbody", {}, list.map((u) => h("tr", {},
                h("td", {}, u.full_name, h("div", { class: "hint" }, u.email)),
                h("td", {}, h("span", { class: "chip solid" }, titleCase(u.role))),
                h("td", { class: "muted" }, u.organization || "Studio"),
                h("td", {}, u.invited ? h("span", { class: "chip warn" }, "Invited") : h("span", { class: `chip ${u.is_active ? "ok" : "bad"}` }, u.is_active ? "Active" : "Deactivated")),
                h("td", { class: "muted" }, u.last_login_at ? relTime(u.last_login_at) : "—"),
                h("td", { class: "num" }, !u.invited && u.id !== state.user.id ? h("button", { class: "btn sm", onclick: () => toggle(u) }, u.is_active ? "Deactivate" : "Reactivate") : null)))))));
}

async function onboard(slot, reload) {
    const inputs = {};
    const f = (name, label, attrs = {}, hint) => { inputs[name] = attrs.options
        ? h("select", { name }, attrs.options.map((o) => h("option", { value: o.value }, o.label)))
        : h("input", { name, ...attrs }); if (attrs.value !== undefined) inputs[name].value = attrs.value;
        return h("label", { class: "field" }, h("span", {}, label), inputs[name], hint ? h("div", { class: "hint" }, hint) : null); };
    const err = h("div", { class: "error-text", role: "alert" });
    const btn = h("button", { class: "btn primary", type: "submit" }, "Onboard client");
    const form = h("form", { class: "card", style: { maxWidth: "720px" } },
        h("h3", { class: "section" }, "Client"),
        h("div", { class: "form-row" }, f("organization", "Organization", { required: true, maxlength: 120 }), f("full_name", "Primary contact", { required: true, maxlength: 120 })),
        f("email", "Contact email", { type: "email", required: true }, "They receive a one-time link to set their own password."),
        h("div", { class: "divider" }), h("h3", { class: "section" }, "Retainer"),
        f("retainer_title", "Retainer name", { required: true, maxlength: 200 }),
        h("div", { class: "form-row" }, f("monthly_credits", "Monthly credits", { type: "number", min: "1", step: "1", required: true, value: 100 }),
            f("hourly_rate_usd", "Hourly rate (USD)", { type: "number", min: "1", step: "1", required: true, value: 150 })),
        h("div", { class: "form-row" }, f("credits_per_hour", "Credits per hour", { type: "number", min: "0.1", step: "0.1", required: true, value: 1 }),
            f("sla_response_hours", "Response SLA (hours)", { type: "number", min: "1", required: true, value: 24 })),
        h("div", { class: "form-row" }, f("overage_policy", "When credits run out", { options: [{ value: "HARD_CAP", label: "Hard cap (block)" }, { value: "WARN", label: "Warn only" }, { value: "BILL", label: "Bill the overage" }] }),
            f("rollover_policy", "Unused credits", { options: [{ value: "NONE", label: "Expire each period" }, { value: "ROLLOVER", label: "Roll over (up to cap)" }] })),
        f("rollover_cap", "Rollover cap (credits)", { type: "number", min: "0", value: 0 }),
        err, btn);
    form.addEventListener("submit", async (e) => {
        e.preventDefault(); btn.disabled = true; err.textContent = "";
        const v = Object.fromEntries(Object.entries(inputs).map(([k, el]) => [k, el.value]));
        try {
            const res = await api.post("/admin/onboard", { ...v, monthly_credits: Number(v.monthly_credits), hourly_rate_usd: Number(v.hourly_rate_usd),
                credits_per_hour: Number(v.credits_per_hour), sla_response_hours: Number(v.sla_response_hours), rollover_cap: Number(v.rollover_cap) });
            showInvite(res.invite_url, v.email); toast("Client onboarded"); form.reset(); reload();
        } catch (x) { err.textContent = x.message; }
        btn.disabled = false;
    });
    slot.append(form);
}

async function orgs(slot, reload) {
    const { organizations } = await api.get("/admin/organizations");
    const addRetainer = (o) => formModal({
        title: `New retainer for ${o.name}`, submitLabel: "Create retainer",
        fields: [
            { name: "title", label: "Retainer name", required: true },
            { name: "monthly_credits", label: "Monthly credits", type: "number", min: "1", required: true, value: 100 },
            { name: "hourly_rate_usd", label: "Hourly rate (USD)", type: "number", min: "1", required: true, value: 150 },
            { name: "overage_policy", label: "When credits run out", type: "select", options: [{ value: "HARD_CAP", label: "Hard cap" }, { value: "WARN", label: "Warn only" }, { value: "BILL", label: "Bill the overage" }] }],
        onSubmit: async (v, close) => { const r = await api.post("/admin/retainers", { org_id: o.id, title: v.title, monthly_credits: Number(v.monthly_credits), hourly_rate_usd: Number(v.hourly_rate_usd), overage_policy: v.overage_policy }); close(); toast("Retainer created"); location.hash = `#/retainer/${r.retainer_id}`; },
    });
    slot.append(h("div", { class: "card flat scroll-x" }, h("table", { class: "table" },
        h("thead", {}, h("tr", {}, ["Organization", "Users", "Retainers", "Since", ""].map((c) => h("th", {}, c)))),
        h("tbody", {}, organizations.map((o) => h("tr", {}, h("td", {}, o.name), h("td", {}, o.users), h("td", {}, o.retainers), h("td", { class: "muted" }, date(o.created_at)),
            h("td", { class: "num" }, h("button", { class: "btn sm", onclick: () => addRetainer(o) }, "Add retainer"))))))));
}

async function audit(slot) {
    let offset = 0;
    const tbody = h("tbody", {});
    const more = h("button", { class: "btn", style: { marginTop: "16px" } }, "Load more");
    async function load() {
        const data = await api.get(`/admin/audit?limit=100&offset=${offset}`);
        tbody.append(...data.events.map((e) => h("tr", {}, h("td", { class: "muted" }, dateTime(e.created_at)),
            h("td", {}, e.action), h("td", {}, e.actor_name || e.actor_email || "—"), h("td", { class: "mono muted" }, e.target || "—"), h("td", { class: "mono muted" }, e.ip || ""))));
        offset += data.events.length;
        more.classList.toggle("hidden", offset >= data.total);
    }
    more.addEventListener("click", () => load().catch(fail));
    await load();
    slot.append(h("div", { class: "card flat scroll-x" }, h("table", { class: "table" },
        h("thead", {}, h("tr", {}, ["When", "Action", "Who", "Target", "IP"].map((c) => h("th", {}, c)))), tbody)), more);
}

async function system(slot) {
    const out = h("pre", { class: "detail-box hidden" });
    const run = (force) => api.post("/admin/jobs/run", { force_checkpoints: force }).then((r) => { out.classList.remove("hidden"); out.textContent = JSON.stringify(r.result, null, 2); toast("Maintenance run complete"); }).catch(fail);
    slot.append(h("div", { class: "card", style: { maxWidth: "720px" } },
        h("h3", { class: "section" }, "Maintenance"),
        h("p", { class: "muted", style: { marginBottom: "20px" } }, "Renewals, SLA breach detection, daily ledger checkpoints and e-mail delivery run automatically. Trigger them now if needed."),
        h("div", { class: "row wrap" }, h("button", { class: "btn primary", onclick: () => run(false) }, "Run jobs now"),
            h("button", { class: "btn", onclick: () => run(true) }, "Run + force checkpoints"),
            h("a", { class: "btn", href: "/api/openapi.json", target: "_blank", rel: "noopener" }, "API description (OpenAPI)")), out));
}
