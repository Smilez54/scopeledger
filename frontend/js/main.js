import { api, setUnauthorizedHandler } from "./api.js";
import { h, mount, parseHash, relTime, icon } from "./util.js";
import { state, isAdmin, navigate } from "./state.js";
import { empty, fail, formModal, spinner, toast } from "./ui.js";
import { renderLogin, renderForgot, renderReset, renderInvite } from "./views/auth.js";
import { renderOverview } from "./views/overview.js";
import { renderRetainer } from "./views/retainer.js";
import { renderTeam } from "./views/team.js";
import { openDeliverable } from "./views/deliverable.js";

const root = document.getElementById("root");
const PUBLIC_ROUTES = ["login", "forgot", "reset", "invite"];
let pendingOpen = null;
let pollTimer = null;
let shell = null;

// ---------------------------------------------------------------- shell (top bar)
function buildShell() {
    const view = h("main", { id: "view" });
    const bellBadge = h("span", { class: "badge hidden" });
    const bell = h("button", { class: "btn ghost icon", "aria-label": "Notifications", "aria-haspopup": "true" }, icon("bell"), bellBadge);
    const account = h("button", { class: "btn sm", "aria-haspopup": "true" }, state.user.full_name.split(" ")[0]);
    const nav = h("nav", { class: "nav", "aria-label": "Primary" },
        h("a", { href: "#/", dataset: { nav: "overview" } }, "Overview"),
        isAdmin() ? h("a", { href: "#/team", dataset: { nav: "team" } }, "Team") : null);
    const right = h("div", { class: "topbar-right" }, bell, account);
    const top = h("header", { class: "topbar" }, h("div", { class: "container" }, h("a", { class: "wordmark", href: "#/" }, "ScopeLedger"), nav, right));
    mount(root, top, view);

    let pop = null;
    const closePop = () => { if (pop) { pop.remove(); pop = null; } };
    document.addEventListener("click", (e) => { if (pop && !right.contains(e.target)) closePop(); });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape") closePop(); });

    async function refreshCount() {
        try {
            const { unread } = await api.get("/notifications?limit=1");
            bellBadge.textContent = unread > 99 ? "99+" : unread;
            bellBadge.classList.toggle("hidden", unread === 0);
        } catch { /* polling is best-effort */ }
    }

    bell.addEventListener("click", async (e) => {
        e.stopPropagation();
        if (pop) return closePop();
        pop = h("div", { class: "popover", role: "menu" }, spinner());
        right.append(pop);
        try {
            const data = await api.get("/notifications?limit=30");
            const markAll = h("button", { class: "btn sm ghost", onclick: async () => { await api.post("/notifications/read", { all: true }); closePop(); refreshCount(); } }, "Mark all read");
            mount(pop, h("div", { class: "row between", style: { padding: "14px 20px" } }, h("strong", {}, "Notifications"), data.unread ? markAll : null),
                data.notifications.length ? data.notifications.map((n) => h("div", { class: `note-item ${n.read_at ? "" : "unread"}`, role: "menuitem", tabindex: 0,
                    onclick: async () => { closePop(); if (!n.read_at) api.post("/notifications/read", { ids: [n.id] }).then(refreshCount).catch(() => {}); await follow(n.link); },
                    onkeydown: (ev) => { if (ev.key === "Enter") ev.target.click(); } },
                    h("div", { style: { fontWeight: 500 } }, n.title), h("div", { class: "hint" }, n.body), h("div", { class: "hint" }, relTime(n.created_at)))) : empty("You're all caught up."));
        } catch (err) { fail(err); closePop(); }
    });

    account.addEventListener("click", (e) => {
        e.stopPropagation();
        if (pop) return closePop();
        pop = h("div", { class: "popover small", role: "menu" },
            h("div", { style: { padding: "10px 12px" } }, h("div", { style: { fontWeight: 600 } }, state.user.full_name),
                h("div", { class: "hint" }, `${state.user.role.toLowerCase()}${state.user.organization ? " · " + state.user.organization : ""}`)),
            h("button", { class: "menu-item", role: "menuitem", onclick: () => { closePop(); changePassword(); } }, "Change password"),
            h("button", { class: "menu-item", role: "menuitem", onclick: async () => { closePop(); await api.post("/auth/logout-all").catch(() => {}); signedOut("Signed out of all devices."); } }, "Sign out everywhere"),
            h("button", { class: "menu-item", role: "menuitem", onclick: async () => { closePop(); await api.post("/auth/logout").catch(() => {}); signedOut(); } }, "Sign out"));
        right.append(pop);
    });

    state.hooks.refreshNotifications = refreshCount;
    refreshCount();
    clearInterval(pollTimer);
    pollTimer = setInterval(refreshCount, 45000);
    return { view, nav };
}

function changePassword() {
    formModal({
        title: "Change password", subtitle: "All your other sessions will be signed out.", submitLabel: "Update password",
        fields: [
            { name: "current_password", label: "Current password", type: "password", required: true },
            { name: "new_password", label: "New password", type: "password", required: true, hint: "At least 10 characters, mixing upper/lower case, digits or symbols." }],
        onSubmit: async (v, close) => { await api.post("/auth/change-password", v); close(); signedOut("Password changed. Please sign in again."); },
    });
}

async function follow(link) {
    if (!link) return;
    const [kind, id] = link.split(":");
    try {
        if (kind === "deliverable") {
            const { deliverable } = await api.get(`/deliverables/${id}`);
            pendingOpen = id; navigate(`/retainer/${deliverable.retainer.id}`);
            if (parseHash().parts[1] === deliverable.retainer.id && !parseHash().parts[2]) route();
        } else if (kind === "scope") {
            const { scope_request: s } = await api.get(`/scope-requests/${id}`);
            navigate(`/retainer/${s.retainer_id}/scope`);
        } else if (kind === "retainer") navigate(`/retainer/${id}`);
        else if (kind === "ledger") navigate(`/retainer/${id}/ledger`);
    } catch (e) { fail(e); }
}

function signedOut(message) {
    state.user = null; shell = null;
    clearInterval(pollTimer);
    document.querySelectorAll(".overlay").forEach((o) => o.remove());
    if (message) toast(message);
    location.hash = "#/login";
    route();
}

setUnauthorizedHandler(() => { if (state.user) signedOut("Your session ended. Please sign in again."); });

// ---------------------------------------------------------------- router
async function route() {
    const { parts } = parseHash();
    const first = parts[0] || "";
    if (!state.user) {
        if (!PUBLIC_ROUTES.includes(first)) { location.hash = "#/login"; return; }
        if (first === "forgot") return renderForgot(root);
        if (first === "reset") return renderReset(root);
        if (first === "invite") return renderInvite(root);
        return renderLogin(root, () => { location.hash = "#/"; route(); });
    }
    if (PUBLIC_ROUTES.includes(first)) { location.hash = "#/"; return; }
    if (!shell) shell = buildShell();
    shell.nav.querySelectorAll("a").forEach((a) => a.classList.toggle("active", a.dataset.nav === (first === "team" ? "team" : "overview")));
    window.scrollTo(0, 0);
    if (first === "retainer" && parts[1]) {
        await renderRetainer(shell.view, parts[1], parts[2] || "deliverables");
        if (pendingOpen) { const id = pendingOpen; pendingOpen = null; openDeliverable(id, () => route()); }
    } else if (first === "team" && isAdmin()) await renderTeam(shell.view, parts[1] || "users");
    else await renderOverview(shell.view);
}

window.addEventListener("hashchange", route);

(async function boot() {
    mount(root, spinner());
    try { state.health = await api.get("/health"); } catch { state.health = {}; }
    try { ({ user: state.user } = await api.get("/auth/session")); } catch { state.user = null; }
    if (!location.hash) location.hash = state.user ? "#/" : "#/login";
    route();
})();
