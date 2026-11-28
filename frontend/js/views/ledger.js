import { api } from "../api.js";
import { h, mount, credits, dateTime, short, titleCase, usd2 } from "../util.js";
import { isStaff, isAdmin } from "../state.js";
import { openOverlay, modalHead, toast, fail, spinner, empty } from "../ui.js";
import { canonical, verifyChain, GENESIS } from "../chain.js";

const TYPE_LABEL = {
    ALLOCATION: "Allocation", ROLLOVER: "Rollover", EXPIRY: "Expiry", DEBIT: "Debit", SCOPE_CHANGE_ADDON: "Scope add-on", REFUND: "Refund",
    ADJUSTMENT: "Adjustment", OVERAGE: "Overage", SIGN_OFF: "Sign-off", SCOPE_REQUEST: "Scope request", SCOPE_DECISION: "Scope decision", SLA_BREACH: "SLA breach",
};
const delta = (n) => (n === 0 ? "—" : `${n > 0 ? "+" : "−"}${credits(Math.abs(n))}`);

export async function renderLedger(container, retainer, reload) {
    const data = await api.get(`/retainers/${retainer.id}/ledger?limit=1000&order=asc`);
    const entries = data.ledger_entries;
    const v = data.verification;

    // running balance (ascending), displayed newest-first
    let bal = 0;
    const withBal = entries.map((e) => ({ ...e, balance: (bal += e.credits_delta) }));

    const banner = h("div", { class: `verify-banner ${v.valid ? "" : "bad"}` },
        h("i", { class: `dot ${v.valid ? "ok" : "bad"}` }),
        h("div", { style: { flex: "1" } },
            h("strong", {}, v.valid ? "Chain intact" : `Tampering detected${v.broken_at_seq ? ` at entry #${v.broken_at_seq}` : ""}`),
            h("div", { class: "hint" }, v.valid
                ? `Server verified ${v.entries_verified} entries (hashes + keyed signatures + checkpoints).`
                : `Reason: ${v.reason}. Do not trust balances until an admin investigates.`),
            h("div", { class: "hint mono", style: { marginTop: "4px" } }, `head #${v.head_seq} ${short(v.head_hash, 16)}`)),
        h("button", { class: "btn primary", onclick: () => openInspector(retainer, data) }, "Open Ledger Inspector"));

    const tools = h("div", { class: "row wrap", style: { margin: "20px 0 28px" } },
        h("button", { class: "btn sm", onclick: () => api.download(`/retainers/${retainer.id}/ledger/export?format=json`, `ledger-${retainer.id}.json`).catch(fail) }, "Export JSON (verifiable)"),
        h("button", { class: "btn sm", onclick: () => api.download(`/retainers/${retainer.id}/ledger/export?format=csv`, `ledger-${retainer.id}.csv`).catch(fail) }, "Export CSV"),
        isStaff() ? h("button", { class: "btn sm", onclick: () => api.post(`/retainers/${retainer.id}/checkpoints`).then(() => { toast("Checkpoint recorded"); reload(); }).catch(fail) }, "Record checkpoint") : null,
        h("span", { class: "spacer" }),
        h("span", { class: "hint" }, `${data.checkpoints.length} checkpoint${data.checkpoints.length === 1 ? "" : "s"} anchored`));

    const rows = [...withBal].reverse().map((e) => h("tr", { style: { cursor: "pointer" }, onclick: () => openInspector(retainer, data, e.seq) },
        h("td", { class: "muted mono" }, `#${e.seq}`),
        h("td", {}, h("span", { class: `chip ${e.entry_type === "SLA_BREACH" ? "bad" : e.entry_type === "OVERAGE" ? "warn" : "solid"}` }, TYPE_LABEL[e.entry_type] || e.entry_type)),
        h("td", {}, e.note, h("div", { class: "hint" }, `${e.actor_name} · ${dateTime(e.created_at)}`)),
        h("td", { class: `num ${e.credits_delta > 0 ? "pos" : "neg"}` }, delta(e.credits_delta)),
        h("td", { class: "num" }, credits(e.balance)),
        h("td", {}, h("span", { class: "hash", title: e.entry_hash }, short(e.entry_hash, 8)))));

    container.append(banner, tools,
        h("div", { class: "card flat scroll-x" }, h("table", { class: "table" },
            h("thead", {}, h("tr", {}, ["Seq", "Type", "Details", "Credits", "Balance", "Hash"].map((c, i) => h("th", { class: i === 3 || i === 4 ? "num" : "" }, c)))),
            h("tbody", {}, rows))));
    if (data.total > entries.length) container.append(h("p", { class: "hint", style: { marginTop: "12px" } }, `Showing the first ${entries.length} of ${data.total} entries. Use the JSON export for the full chain.`));
}

// ---------------------------------------------------------------------------------------------
// Ledger Inspector: recomputes every SHA-256 in the browser and shows hash continuity.
// ---------------------------------------------------------------------------------------------
export function openInspector(retainer, data, startSeq) {
    const original = data.ledger_entries;
    let working = original.map((e) => ({ ...e }));
    let analysis = null, selected = startSeq || original[original.length - 1]?.seq || 1;
    let simulated = null;
    const body = h("div", {});
    const { close } = openOverlay(body, { wide: true });

    async function analyse() {
        mount(body, modalHead("Ledger Inspector", close), spinner());
        analysis = await verifyChain(working);
        draw();
    }

    function draw() {
        const broken = analysis.firstBroken;
        const checkpointInfo = data.checkpoints.map((c) => {
            const e = working[c.head_seq - 1];
            const ok = e && e.entry_hash === c.head_hash;
            return h("div", { class: "row", style: { marginBottom: "6px" } }, h("i", { class: `dot ${ok ? "ok" : "bad"}` }),
                h("span", { class: "hint" }, `Checkpoint #${c.head_seq} (${dateTime(c.created_at)}) ${ok ? "matches" : "DOES NOT MATCH"} the chain`));
        });

        const summary = h("div", { class: `verify-banner ${broken < 0 ? "" : "bad"}`, style: { marginBottom: "20px" } },
            h("i", { class: `dot ${broken < 0 ? "ok" : "bad"}` }),
            h("div", { style: { flex: "1" } },
                h("strong", {}, broken < 0 ? `All ${working.length} hashes recomputed in your browser — chain intact`
                    : `Chain broken at entry #${working[broken].seq}`),
                h("div", { class: "hint" }, simulated
                    ? "SIMULATION ONLY: you edited a local copy. Nothing was sent to the server."
                    : "SHA-256 is computed locally from the raw fields. The server's keyed signature (HMAC) is checked server-side.")),
            simulated ? h("button", { class: "btn sm", onclick: reset }, "Reset simulation") : null);

        const blocks = working.map((e, i) => {
            const r = analysis.results[i];
            const prev = i === 0 ? { seq: 0 } : working[i - 1];
            const linkText = i === 0 ? `prev_hash = genesis (${"0".repeat(8)}…)` :
                r.linkOk ? `prev_hash ← #${prev.seq} entry_hash  ✓ continuous` : `prev_hash does not match #${prev.seq}  ✗`;
            return h("div", { class: `block ${r.ok ? "ok" : "bad"} ${selected === e.seq ? "selected" : ""}`, id: `blk-${e.seq}`, onclick: () => { selected = e.seq; draw(); } },
                h("div", { class: "hrow" }, h("strong", {}, `#${e.seq}`), h("span", {}, TYPE_LABEL[e.entry_type] || e.entry_type),
                    h("span", { class: "muted" }, delta(e.credits_delta)), h("span", { class: "spacer" }),
                    h("span", { class: `chip ${r.hashOk ? "ok" : "bad"}` }, r.hashOk ? "hash ✓" : "hash ✗")),
                h("div", { class: "hash", style: { marginTop: "8px", wordBreak: "break-all" } }, e.entry_hash),
                h("div", { class: `link-line ${r.linkOk && r.seqOk ? "" : "bad"}` }, r.seqOk ? linkText : `sequence gap before #${e.seq}`));
        });

        const sel = working.find((e) => e.seq === selected) || working[0];
        const selIdx = working.indexOf(sel);
        const r = analysis.results[selIdx];
        let meta = sel.metadata;
        try { meta = JSON.stringify(JSON.parse(sel.metadata), null, 2); } catch { /* keep raw */ }

        const expect = h("input", { placeholder: "Paste a head hash from a checkpoint e-mail", "aria-label": "Head hash to look up" });
        const expectOut = h("div", { class: "hint", style: { marginTop: "8px" } });
        expect.addEventListener("input", () => {
            const val = expect.value.trim().toLowerCase();
            if (!val) { expectOut.textContent = ""; return; }
            const hit = working.find((e) => e.entry_hash === val);
            expectOut.textContent = hit ? `✓ Found at entry #${hit.seq}. History up to that point is unchanged.` : "✗ This hash is not in the ledger. Entries may have been altered or removed.";
        });

        const detail = h("div", {},
            h("h3", { class: "section" }, `Entry #${sel.seq}`),
            h("div", { class: "kv", style: { gridTemplateColumns: "1fr 1fr", margin: "0 0 16px" } },
                h("div", {}, h("div", { class: "label" }, "Type"), h("div", { class: "v" }, TYPE_LABEL[sel.entry_type] || sel.entry_type)),
                h("div", {}, h("div", { class: "label" }, "Credits"), h("div", { class: "v" }, delta(sel.credits_delta))),
                h("div", {}, h("div", { class: "label" }, "Billable"), h("div", { class: "v" }, sel.amount_usd ? usd2(sel.amount_usd) : "—")),
                h("div", {}, h("div", { class: "label" }, "Recorded"), h("div", { class: "v", style: { fontSize: "14px" } }, `${dateTime(sel.created_at)} · ${sel.actor_name || sel.actor_id}`))),
            h("p", {}, sel.note),
            h("div", { class: "detail-box" }, h("div", { class: "label" }, "stored entry_hash"), sel.entry_hash,
                h("div", { class: "label", style: { marginTop: "10px" } }, "recomputed in browser"),
                h("span", { class: r.hashOk ? "" : "neg" }, r.computed), " ", r.hashOk ? "✓" : "✗ differs",
                h("div", { class: "label", style: { marginTop: "10px" } }, "prev_hash"), sel.prev_hash),
            h("details", { style: { marginTop: "14px" } }, h("summary", { class: "hint", style: { cursor: "pointer" } }, "Hashed canonical payload & metadata"),
                h("div", { class: "detail-box" }, canonical(sel)), h("pre", { class: "detail-box" }, meta)),
            h("div", { class: "row", style: { marginTop: "18px" } },
                h("button", { class: "btn sm", onclick: () => simulate(sel) }, "Simulate tampering with this entry")),
            h("div", { class: "divider" }),
            h("h3", { class: "section" }, "Check against an e-mailed checkpoint"), expect, expectOut,
            checkpointInfo.length ? h("div", { style: { marginTop: "16px" } }, checkpointInfo) : null);

        const prevChain = body.querySelector(".chain");
        const keepScroll = prevChain ? prevChain.scrollTop : null;
        const chain = h("div", { class: "chain", style: { maxHeight: "58vh", overflowY: "auto", paddingRight: "8px" } }, blocks);
        mount(body, modalHead("Ledger Inspector", close, `${retainer.title} · ${working.length} entries · genesis ${GENESIS.slice(0, 6)}…`), summary,
            h("div", { class: "grid-2", style: { alignItems: "start" } }, chain, detail));
        if (keepScroll !== null) chain.scrollTop = keepScroll;
        else {
            const target = chain.querySelector(`#blk-${selected}`);
            if (target) chain.scrollTop = Math.max(0, target.offsetTop - chain.clientHeight / 2);
        }
    }

    function simulate(entry) {
        const idx = working.findIndex((e) => e.seq === entry.seq);
        working = original.map((e) => ({ ...e }));
        working[idx].credits_delta = working[idx].credits_delta === 0 ? 1 : working[idx].credits_delta * 0.5;
        simulated = entry.seq;
        analyse();
    }
    function reset() { working = original.map((e) => ({ ...e })); simulated = null; analyse(); }

    analyse().catch((e) => { fail(e); close(); });
}
