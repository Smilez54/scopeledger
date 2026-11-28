import { api } from "../api.js";
import { h, mount, parseHash } from "../util.js";
import { state } from "../state.js";
import { field } from "../ui.js";

function shell(title, subtitle, ...body) {
    return h("div", { class: "auth" }, h("div", { class: "auth-box" },
        h("h1", {}, "ScopeLedger"), h("p", { class: "muted" }, subtitle),
        h("div", { class: "card" }, h("h2", { class: "title", }, title), h("div", { class: "divider" }), ...body)));
}

function submitHandler(form, errorEl, button, fn) {
    form.addEventListener("submit", async (e) => {
        e.preventDefault();
        button.disabled = true; errorEl.textContent = "";
        try { await fn(); } catch (err) { errorEl.textContent = err.message; button.disabled = false; }
    });
}

export function renderLogin(root, onSuccess) {
    const email = h("input", { type: "email", required: true, autocomplete: "username", placeholder: "you@company.com" });
    const password = h("input", { type: "password", required: true, autocomplete: "current-password", placeholder: "••••••••" });
    const err = h("div", { class: "error-text", role: "alert" });
    const btn = h("button", { class: "btn primary", type: "submit", style: { width: "100%" } }, "Sign in");
    const form = h("form", {}, field("Email", email), field("Password", password), err, btn,
        h("div", { class: "auth-links" }, h("a", { href: "#/forgot" }, "Forgot password?")));
    submitHandler(form, err, btn, async () => {
        const res = await api.post("/auth/login", { email: email.value, password: password.value });
        state.user = res.user;
        onSuccess();
    });
    const demo = state.health.demo_accounts ? h("div", { class: "demo" },
        h("div", {}, h("strong", {}, "Demo accounts (development only)")),
        h("div", {}, "Admin: admin@scopeledger.io / AdminPass123!"),
        h("div", {}, "Lead: lead@scopeledger.io / LeadPass123!"),
        h("div", {}, "Client: client@apexpower.com / ClientPass123!"),
        h("div", {}, "Other client: client@northwind.co / ClientPass123!")) : null;
    mount(root, shell("Sign in", "Retainer governance with a tamper-evident audit ledger.", form, demo));
}

export function renderForgot(root) {
    const email = h("input", { type: "email", required: true, autocomplete: "username" });
    const err = h("div", { class: "error-text", role: "alert" });
    const btn = h("button", { class: "btn primary", type: "submit", style: { width: "100%" } }, "Send reset link");
    const form = h("form", {}, field("Email", email), err, btn, h("div", { class: "auth-links" }, h("a", { href: "#/login" }, "Back to sign in")));
    submitHandler(form, err, btn, async () => {
        await api.post("/auth/forgot-password", { email: email.value });
        mount(root, shell("Check your inbox", "If that account exists, a reset link is on its way.",
            h("p", { class: "muted" }, "The link is valid for 30 minutes and can be used once."),
            h("div", { class: "auth-links" }, h("a", { href: "#/login" }, "Back to sign in"))));
    });
    mount(root, shell("Reset password", "We'll e-mail you a one-time link.", form));
}

function passwordForm(label, onSubmit) {
    const pw = h("input", { type: "password", required: true, autocomplete: "new-password", minlength: 10 });
    const pw2 = h("input", { type: "password", required: true, autocomplete: "new-password" });
    const err = h("div", { class: "error-text", role: "alert" });
    const btn = h("button", { class: "btn primary", type: "submit", style: { width: "100%" } }, label);
    const form = h("form", {}, field("New password", pw, "At least 10 characters, mixing upper/lower case, digits or symbols."),
        field("Repeat password", pw2), err, btn);
    submitHandler(form, err, btn, async () => {
        if (pw.value !== pw2.value) throw new Error("Passwords do not match.");
        await onSubmit(pw.value);
    });
    return form;
}

export function renderReset(root) {
    const { query } = parseHash();
    const form = passwordForm("Update password", async (pw) => {
        await api.post("/auth/reset-password", { token: query.token || "", new_password: pw });
        location.hash = "#/login";
    });
    mount(root, shell("Choose a new password", "Reset link verified on submit.", form));
}

export async function renderInvite(root) {
    const { query } = parseHash();
    let info;
    try { info = await api.post("/invites/inspect", { token: query.token || "" }); }
    catch (e) { return mount(root, shell("Invitation unavailable", "", h("p", { class: "muted" }, e.message), h("div", { class: "auth-links" }, h("a", { href: "#/login" }, "Go to sign in")))); }
    const form = passwordForm("Create account", async (pw) => {
        await api.post("/invites/accept", { token: query.token, password: pw });
        location.hash = "#/login";
    });
    mount(root, shell(`Welcome, ${info.full_name}`,
        `${info.email} · ${info.role === "CLIENT" ? info.organization : "Studio " + info.role.toLowerCase()}`, form));
}
