const API_BASE = "/api";
let state = {
    token: localStorage.getItem("sl_token") || null,
    user: JSON.parse(localStorage.getItem("sl_user") || "null"),
    retainers: [],
    currentRetainer: null,
    deliverables: [],
    ledgerData: null,
    notifications: [],
    dashboard: null
};

document.addEventListener("DOMContentLoaded", () => {
    initAuth();
    initNavigation();
    initModal();
    initPasswordToggle();
    initForgotPassword();
    if (state.token && state.user) {
        showDashboard();
    } else {
        showAuth();
    }
});

function apiCall(endpoint, options = {}) {
    const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
    if (state.token) {
        headers["Authorization"] = `Bearer ${state.token}`;
    }
    return fetch(`${API_BASE}${endpoint}`, { ...options, headers })
        .then(async res => {
            const data = await res.json();
            if (!res.ok) {
                throw new Error(data.error?.message || "An error occurred");
            }
            return data;
        });
}

function initAuth() {
    const form = document.getElementById("login-form");
    form.addEventListener("submit", async e => {
        e.preventDefault();
        const email = document.getElementById("email").value;
        const password = document.getElementById("password").value;
        try {
            const res = await apiCall("/auth/login", {
                method: "POST",
                body: JSON.stringify({ email, password })
            });
            state.token = res.access_token;
            state.user = res.user;
            localStorage.setItem("sl_token", state.token);
            localStorage.setItem("sl_user", JSON.stringify(state.user));
            showDashboard();
        } catch (err) {
            alert(err.message);
        }
    });

    document.getElementById("logout-btn").addEventListener("click", () => {
        state.token = null;
        state.user = null;
        localStorage.removeItem("sl_token");
        localStorage.removeItem("sl_user");
        showAuth();
    });
}

function showAuth() {
    document.getElementById("auth-view").classList.add("active");
    document.getElementById("dashboard-view").classList.remove("active");
}

function showDashboard() {
    document.getElementById("auth-view").classList.remove("active");
    document.getElementById("dashboard-view").classList.add("active");
    document.getElementById("user-display").textContent = `${state.user.full_name} (${state.user.organization})`;
    document.getElementById("user-badge").textContent = state.user.role;

    const newClientBtn = document.getElementById("new-client-btn");
    const newDelBtn = document.getElementById("new-deliverable-btn");

    if (state.user.role === "ADMIN") {
        newClientBtn.classList.remove("hidden");
        document.getElementById("renew-btn").classList.remove("hidden");
        document.getElementById("team-member-btn").classList.remove("hidden");
    } else {
        newClientBtn.classList.add("hidden");
        document.getElementById("renew-btn").classList.add("hidden");
        document.getElementById("team-member-btn").classList.add("hidden");
    }

    newDelBtn.classList.remove("hidden");
    newDelBtn.textContent = state.user.role === "CLIENT" ? "+ Request Scope Change" : "+ Add Deliverable";

    state.currentRetainer = null;
    loadRetainers();
    loadNotifications();
}

function loadRetainers(selectId = null) {
    apiCall("/retainers").then(res => {
        state.retainers = res.retainers;
        renderRetainerList();
        const selected = selectId || (state.currentRetainer && state.currentRetainer.id);
        if (selected && state.retainers.some(r => r.id === selected)) {
            selectRetainer(selected);
        } else if (state.retainers.length > 0 && !state.currentRetainer) {
            selectRetainer(state.retainers[0].id);
        } else if (state.retainers.length === 0) {
            state.currentRetainer = null;
            document.getElementById("retainer-detail").classList.add("hidden");
        }
    }).catch(err => alert(`Could not load retainers: ${err.message}`));
}

function renderRetainerList() {
    const container = document.getElementById("retainer-list");
    if (!state.retainers.length) {
        container.innerHTML = `<p class="text-muted">No retainers yet. An admin can add a client and retainer.</p>`;
        return;
    }
    container.innerHTML = state.retainers.map(r => `
        <div class="retainer-item ${state.currentRetainer?.id === r.id ? 'active' : ''}" onclick="selectRetainer('${r.id}')">
            <h4>${r.client_org}</h4>
            <p>${r.title}</p>
        </div>
    `).join("");
}

function selectRetainer(id) {
    state.currentRetainer = state.retainers.find(r => r.id === id);
    if (!state.currentRetainer) return;
    renderRetainerList();
    document.getElementById("retainer-detail").classList.remove("hidden");
    document.getElementById("ret-title").textContent = state.currentRetainer.title;
    document.getElementById("ret-org").textContent = `Client: ${state.currentRetainer.client_org}`;
    document.getElementById("ret-balance").textContent = `${state.currentRetainer.credit_balance.toFixed(1)} cr`;
    document.getElementById("new-deliverable-btn").disabled = false;
    
    loadDeliverables(id);
    loadLedger(id);
    loadDashboard(id);
}

function loadDeliverables(retainerId) {
    apiCall(`/retainers/${retainerId}/deliverables`).then(res => {
        state.deliverables = res.deliverables;
        renderDeliverables();
        loadCollaborationOptions();
    }).catch(err => alert(`Could not load deliverables: ${err.message}`));
}

function renderDeliverables() {
    const container = document.getElementById("deliverables-table-container");
    if (state.deliverables.length === 0) {
        container.innerHTML = `<p class="text-muted">No deliverables found.</p>`;
        return;
    }
    container.innerHTML = `
        <table class="data-table">
            <thead>
                <tr>
                    <th>Title</th>
                    <th>Priority</th>
                    <th>Status</th>
                    <th>Credits</th>
                    <th>SLA Due</th>
                    <th>SLA</th>
                    <th>Actions</th>
                </tr>
            </thead>
            <tbody>
                ${state.deliverables.map(d => `
                    <tr>
                        <td><strong>${d.title}</strong><br><small style="color:var(--text-muted);">${d.description}</small></td>
                        <td>${d.priority}</td>
                        <td><span class="status-badge ${d.status.toLowerCase()}">${d.status}</span></td>
                        <td>${d.estimated_credits} cr</td>
                        <td>${new Date(d.sla_due_at).toLocaleDateString()}</td>
                        <td><span class="status-badge">${d.sla_status || "ON_TRACK"}</span></td>
                        <td>${renderDeliverableActions(d)}</td>
                    </tr>
                `).join("")}
            </tbody>
        </table>
    `;
}

function renderDeliverableActions(d) {
    const role = state.user.role;
    let html = "";
    if (d.scope_status === "PENDING_APPROVAL" && role === "CLIENT") {
        html += `<button class="btn btn-primary btn-sm" onclick="scopeDecision('${d.id}', 'APPROVED')">Approve Scope</button>`;
        html += ` <button class="btn btn-secondary btn-sm" onclick="scopeDecision('${d.id}', 'REJECTED')">Reject Scope</button>`;
    }
    if (d.scope_status === "PENDING_APPROVAL" && role !== "CLIENT") {
        html += `<button class="btn btn-secondary btn-sm" onclick="setScopeCost('${d.id}')">Set Cost</button>`;
    }
    const scopeIsApproved = d.is_out_of_scope !== 1 || d.scope_status === "APPROVED";
    if (role !== 'CLIENT' && d.status === 'BACKLOG' && scopeIsApproved) {
        html += `<button class="btn btn-secondary btn-sm" onclick="transitionDeliverable('${d.id}', 'IN_PROGRESS')">Start</button>`;
    }
    if (role !== 'CLIENT' && d.status === 'IN_PROGRESS' && scopeIsApproved) {
        html += `<button class="btn btn-secondary btn-sm" onclick="transitionDeliverable('${d.id}', 'IN_REVIEW')">Submit</button>`;
    }
    if ((role === 'CLIENT' || role === 'ADMIN') && d.status === 'IN_REVIEW') {
        html += `<button class="btn btn-primary btn-sm" onclick="transitionDeliverable('${d.id}', 'APPROVED')">Approve & Sign-off</button>`;
        html += ` <button class="btn btn-secondary btn-sm" onclick="transitionDeliverable('${d.id}', 'REVISION_REQUESTED')">Revise</button>`;
    }
    if (
        (role !== "CLIENT" && d.status !== "APPROVED") ||
        (role === "CLIENT" && d.scope_status === "PENDING_APPROVAL" && d.created_by === state.user.id)
    ) {
        html += `<button class="btn btn-secondary btn-sm" onclick="deleteDeliverable('${d.id}')">Delete</button>`;
    }
    return html || `<span class="text-muted">—</span>`;
}

function transitionDeliverable(id, nextStatus) {
    apiCall(`/deliverables/${id}/transition`, {
        method: "POST",
        body: JSON.stringify({ status: nextStatus })
    }).then(() => {
        loadDeliverables(state.currentRetainer.id);
        loadRetainers();
        loadLedger(state.currentRetainer.id);
        loadDashboard(state.currentRetainer.id);
    }).catch(err => alert(err.message));
}

function deleteDeliverable(id) {
    if (!window.confirm("Delete this deliverable? This cannot be undone.")) return;
    apiCall(`/deliverables/${id}`, { method: "DELETE" }).then(() => {
        loadDeliverables(state.currentRetainer.id);
        loadRetainers();
        loadLedger(state.currentRetainer.id);
        loadDashboard(state.currentRetainer.id);
    }).catch(err => alert(err.message));
}

function scopeDecision(id, decision) {
    apiCall(`/deliverables/${id}/scope-decision`, {
        method: "POST",
        body: JSON.stringify({ decision })
    }).then(() => {
        loadDeliverables(state.currentRetainer.id);
        loadRetainers();
        loadLedger(state.currentRetainer.id);
        loadDashboard(state.currentRetainer.id);
    }).catch(err => alert(err.message));
}

function setScopeCost(id) {
    const input = window.prompt("Estimated credits:");
    if (!input) return;
    const estimated_credits = parseFloat(input);
    if (!Number.isFinite(estimated_credits) || estimated_credits < 0) {
        alert("Enter a valid credit cost.");
        return;
    }
    apiCall(`/deliverables/${id}/scope-cost`, {
        method: "POST",
        body: JSON.stringify({ estimated_credits })
    }).then(() => loadDeliverables(state.currentRetainer.id))
      .catch(err => alert(err.message));
}

function loadLedger(retainerId) {
    apiCall(`/retainers/${retainerId}/ledger`).then(res => {
        state.ledgerData = res;
        renderLedger();
    }).catch(err => alert(`Could not load the audit ledger: ${err.message}`));
}

function renderLedger() {
    const data = state.ledgerData;
    const container = document.getElementById("ledger-table-container");
    const statusBadge = document.getElementById("ledger-status");
    
    if (data.verification.valid) {
        statusBadge.className = "status-badge valid";
        statusBadge.textContent = `Chain Verified (${data.verification.entries_verified} blocks)`;
    } else {
        statusBadge.className = "status-badge";
        statusBadge.style.background = "var(--danger)";
        statusBadge.style.color = "#fff";
        statusBadge.textContent = `Chain Tampered at Index ${data.verification.broken_at_index}`;
    }

    container.innerHTML = `
        <table class="data-table">
            <thead>
                <tr>
                    <th>Type</th>
                    <th>Delta</th>
                    <th>Note</th>
                    <th>Prev Hash</th>
                    <th>Entry Hash</th>
                </tr>
            </thead>
            <tbody>
                ${data.ledger_entries.map(e => `
                    <tr>
                        <td><strong>${e.entry_type}</strong></td>
                        <td style="color:${e.credits_delta >= 0 ? 'var(--success)' : 'var(--danger)'};">${e.credits_delta > 0 ? '+' : ''}${e.credits_delta}</td>
                        <td>${e.note}</td>
                        <td><span class="hash-text">${e.prev_hash.substring(0, 10)}...</span></td>
                        <td><span class="hash-text">${e.entry_hash.substring(0, 10)}...</span></td>
                    </tr>
                `).join("")}
            </tbody>
        </table>
    `;
}

function loadDashboard(retainerId) {
    apiCall(`/retainers/${retainerId}/dashboard`).then(res => {
        state.dashboard = res;
        document.getElementById("dashboard-container").innerHTML = `
            <div class="metric-grid">
                ${[
                    ["Credit Balance", `${res.credit_balance} cr`],
                    ["Credit Utilization", `${res.credit_utilization} cr`],
                    ["Dollar Value", `$${res.dollar_value.toFixed(2)}`],
                    ["Deliverables", res.deliverable_count],
                    ["Approved", res.approved_count],
                    ["Pending Scope", res.pending_scope_count],
                    ["SLA Breached", res.breached_count],
                    ["Due Soon", res.due_soon_count],
                    ["Time Logged", `${Math.floor(res.time_minutes / 60)}h ${res.time_minutes % 60}m`]
                ].map(([label, value]) => `
                    <div class="metric-card">
                        <span class="metric-label">${label}</span>
                        <span class="metric-value">${value}</span>
                    </div>
                `).join("")}
            </div>
        `;
    }).catch(err => alert(`Could not load dashboard: ${err.message}`));
}

function loadNotifications() {
    if (!state.token) return;
    apiCall("/notifications").then(res => {
        state.notifications = res.notifications;
        const nav = document.querySelector(".nav-actions");
        let badge = document.getElementById("notification-badge");
        if (!badge) {
            badge = document.createElement("button");
            badge.id = "notification-badge";
            badge.className = "btn btn-secondary btn-sm";
            nav.prepend(badge);
            badge.addEventListener("click", () => {
                alert(res.notifications.map(n => n.title + ": " + n.message).join("\n") || "No notifications.");
            });
        }
        badge.textContent = `Notifications (${res.unread_count})`;
    }).catch(err => console.error("Could not load notifications:", err));
}

function loadTeamNotifications() {
    apiCall("/notifications").then(res => {
        document.getElementById("team-container").innerHTML = res.notifications.map(n => `
            <div class="collaboration-item">
                <strong>${n.title}</strong>
                <br><span class="text-muted">${n.message}</span>
                ${n.is_read ? "" : `<button class="btn btn-secondary btn-sm" onclick="markNotificationRead('${n.id}')">Mark Read</button>`}
            </div>
        `).join("") || "<p class='text-muted'>No notifications.</p>";
    }).catch(err => alert(err.message));
}

function markNotificationRead(id) {
    apiCall(`/notifications/${id}/read`, { method: "POST" })
        .then(() => {
            loadNotifications();
            loadTeamNotifications();
        })
        .catch(err => alert(err.message));
}

function loadCollaborationOptions() {
    const select = document.getElementById("collaboration-deliverable");
    select.innerHTML = state.deliverables.map(d =>
        `<option value="${d.id}">${d.title}</option>`
    ).join("");
    if (state.deliverables.length) loadCollaboration(state.deliverables[0].id);
}

function loadCollaboration(deliverableId) {
    Promise.all([
        apiCall(`/deliverables/${deliverableId}/comments`),
        apiCall(`/deliverables/${deliverableId}/attachments`),
        apiCall(`/deliverables/${deliverableId}/time`)
    ]).then(([commentsData, attachmentsData, timeData]) => {
        document.getElementById("collaboration-container").innerHTML = `
            <div class="collaboration-grid">
                <div class="sub-panel">
                    <h4>Comments</h4>
                    ${commentsData.comments.map(c => `<div class="collaboration-item"><strong>${c.full_name}</strong>: ${c.body}</div>`).join("") || "<p class='text-muted'>No comments.</p>"}
                    <form id="comment-form" class="form-group" style="margin-top:12px">
                        <input type="text" id="comment-body" placeholder="Add a comment" required>
                        <button type="submit" class="btn btn-secondary btn-sm" style="margin-top:8px">Post</button>
                    </form>
                </div>
                <div class="sub-panel">
                    <h4>Attachments</h4>
                    ${attachmentsData.attachments.map(a => `<div class="collaboration-item">${a.file_name}</div>`).join("") || "<p class='text-muted'>No attachments.</p>"}
                    <input type="file" id="attachment-file" style="margin-top:12px">
                    <button class="btn btn-secondary btn-sm" onclick="uploadAttachment('${deliverableId}')">Upload</button>
                    <h4 style="margin-top:20px">Time</h4>
                    <p><strong>${timeData.total_minutes}</strong> minutes logged</p>
                    ${state.user.role !== "CLIENT" ? `
                        <form id="time-form" class="form-group" style="margin-top:12px">
                            <input type="number" id="time-minutes" min="1" value="30" required>
                            <input type="text" id="time-note" placeholder="Optional note" style="margin-top:8px">
                            <button type="submit" class="btn btn-secondary btn-sm" style="margin-top:8px">Log Time</button>
                        </form>
                    ` : ""}
                </div>
            </div>
        `;
        const commentForm = document.getElementById("comment-form");
        commentForm.addEventListener("submit", e => {
            e.preventDefault();
            apiCall(`/deliverables/${deliverableId}/comments`, {
                method: "POST",
                body: JSON.stringify({ body: document.getElementById("comment-body").value })
            }).then(() => loadCollaboration(deliverableId)).catch(err => alert(err.message));
        });
        if (document.getElementById("time-form")) {
            document.getElementById("time-form").addEventListener("submit", e => {
                e.preventDefault();
                apiCall(`/deliverables/${deliverableId}/time`, {
                    method: "POST",
                    body: JSON.stringify({
                        minutes: parseInt(document.getElementById("time-minutes").value),
                        note: document.getElementById("time-note").value
                    })
                }).then(() => loadCollaboration(deliverableId)).catch(err => alert(err.message));
            });
        }
    }).catch(err => alert(err.message));
}

function uploadAttachment(deliverableId) {
    const fileInput = document.getElementById("attachment-file");
    const file = fileInput.files[0];
    if (!file) return alert("Choose an attachment.");
    const reader = new FileReader();
    reader.onload = () => {
        const content_base64 = String(reader.result).split(",")[1];
        apiCall(`/deliverables/${deliverableId}/attachments`, {
            method: "POST",
            body: JSON.stringify({
                file_name: file.name,
                content_type: file.type || "application/octet-stream",
                content_base64
            })
        }).then(() => loadCollaboration(deliverableId)).catch(err => alert(err.message));
    };
    reader.readAsDataURL(file);
}

function initNavigation() {
    document.querySelectorAll(".tab-btn").forEach(btn => {
        btn.addEventListener("click", e => {
            document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
            document.querySelectorAll(".tab-content").forEach(c => c.classList.remove("active"));
            e.target.classList.add("active");
            document.getElementById(e.target.dataset.tab).classList.add("active");
            if (e.target.dataset.tab === "team-tab") loadTeamNotifications();
        });
    });
    document.getElementById("collaboration-deliverable").addEventListener("change", e => {
        loadCollaboration(e.target.value);
    });
}

function initPasswordToggle() {
    document.addEventListener("click", e => {
        const toggleBtn = e.target.closest(".toggle-password");
        if (!toggleBtn) return;
        
        const wrapper = toggleBtn.closest(".password-wrapper");
        const input = wrapper.querySelector("input");
        const svg = toggleBtn.querySelector("svg");

        toggleBtn.style.transform = "scale(0.85)";
        setTimeout(() => toggleBtn.style.transform = "scale(1)", 150);

        if (input.type === "password") {
            input.type = "text";
            svg.innerHTML = '<path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24"></path><line x1="1" y1="1" x2="23" y2="23"></line>';
        } else {
            input.type = "password";
            svg.innerHTML = '<path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"></path><circle cx="12" cy="12" r="3"></circle>';
        }
    });
}

function initForgotPassword() {
    const fpModal = document.getElementById("forgot-modal");
    document.getElementById("reset-password-btn").addEventListener("click", e => {
        e.preventDefault();
        fpModal.classList.add("active");
    });
    document.getElementById("fp-cancel").addEventListener("click", () => {
        fpModal.classList.remove("active");
    });
    document.getElementById("forgot-form").addEventListener("submit", async e => {
        e.preventDefault();
        const current_password = document.getElementById("fp-current-password").value;
        const new_password = document.getElementById("fp-password").value;

        try {
            const res = await apiCall("/auth/reset-password", {
                method: "POST",
                body: JSON.stringify({ current_password, new_password })
            });
            alert(res.message);
            fpModal.classList.remove("active");
            document.getElementById("forgot-form").reset();
        } catch (err) {
            alert(err.message);
        }
    });
}

function initModal() {
    const modal = document.getElementById("deliverable-modal");
    const obModal = document.getElementById("onboard-modal");
    const teamModal = document.getElementById("team-modal");

    document.getElementById("export-btn").addEventListener("click", () => {
        if (!state.currentRetainer) return;
        apiCall(`/retainers/${state.currentRetainer.id}/export`).then(res => {
            const blob = new Blob([res.csv], { type: "text/csv" });
            const url = URL.createObjectURL(blob);
            const link = document.createElement("a");
            link.href = url;
            link.download = res.file_name;
            link.click();
            URL.revokeObjectURL(url);
        }).catch(err => alert(err.message));
    });

    document.getElementById("renew-btn").addEventListener("click", () => {
        if (!state.currentRetainer) return;
        const rollover = confirm("Carry the remaining positive credit balance into the next cycle?");
        apiCall(`/retainers/${state.currentRetainer.id}/renew`, {
            method: "POST",
            body: JSON.stringify({ rollover })
        }).then(() => {
            loadRetainers();
            loadLedger(state.currentRetainer.id);
        }).catch(err => alert(err.message));
    });

    document.getElementById("team-member-btn").addEventListener("click", () => {
        teamModal.classList.add("active");
    });
    document.getElementById("team-cancel").addEventListener("click", () => {
        teamModal.classList.remove("active");
    });
    document.getElementById("team-form").addEventListener("submit", e => {
        e.preventDefault();
        apiCall("/admin/team-member", {
            method: "POST",
            body: JSON.stringify({
                full_name: document.getElementById("team-name").value,
                email: document.getElementById("team-email").value,
                role: document.getElementById("team-role").value,
                password: document.getElementById("team-password").value,
                organization: "Studio Internal"
            })
        }).then(() => {
            teamModal.classList.remove("active");
            document.getElementById("team-form").reset();
            alert("Team member added.");
        }).catch(err => alert(err.message));
    });

    document.getElementById("new-deliverable-btn").addEventListener("click", () => {
        document.querySelector("#deliverable-modal h3").textContent =
            state.user.role === "CLIENT" ? "Request Scope Change" : "New Deliverable / Scope Add-on";
        document.getElementById("del-outofscope").checked = state.user.role === "CLIENT";
        document.getElementById("del-outofscope").disabled = state.user.role === "CLIENT";
        modal.classList.add("active");
    });
    document.getElementById("modal-cancel").addEventListener("click", () => {
        modal.classList.remove("active");
    });
    document.getElementById("deliverable-form").addEventListener("submit", e => {
        e.preventDefault();
        const title = document.getElementById("del-title").value;
        const description = document.getElementById("del-desc").value;
        const priority = document.getElementById("del-priority").value;
        const estimated_credits = parseFloat(document.getElementById("del-credits").value);
        const dueValue = document.getElementById("del-due").value;
        if (!state.currentRetainer || !dueValue) {
            alert("Select a retainer and SLA due date first.");
            return;
        }
        const sla_due_at = new Date(dueValue).toISOString();
        const is_out_of_scope = document.getElementById("del-outofscope").checked ? 1 : 0;

        apiCall(`/retainers/${state.currentRetainer.id}/deliverables`, {
            method: "POST",
            body: JSON.stringify({ title, description, priority, estimated_credits, sla_due_at, is_out_of_scope })
        }).then(() => {
            modal.classList.remove("active");
            document.getElementById("deliverable-form").reset();
            loadDeliverables(state.currentRetainer.id);
            loadRetainers();
            loadLedger(state.currentRetainer.id);
        }).catch(err => alert(err.message));
    });

    document.getElementById("new-client-btn").addEventListener("click", () => {
        obModal.classList.add("active");
    });
    document.getElementById("ob-cancel").addEventListener("click", () => {
        obModal.classList.remove("active");
    });
    document.getElementById("onboard-form").addEventListener("submit", e => {
        e.preventDefault();
        const payload = {
            full_name: document.getElementById("ob-name").value,
            organization: document.getElementById("ob-org").value,
            email: document.getElementById("ob-email").value,
            password: document.getElementById("ob-pass").value,
            retainer_title: document.getElementById("ob-title").value,
            monthly_credits: parseFloat(document.getElementById("ob-credits").value),
            hourly_rate_usd: parseFloat(document.getElementById("ob-rate").value)
        };

        apiCall("/admin/onboard", {
            method: "POST",
            body: JSON.stringify(payload)
        }).then(res => {
            obModal.classList.remove("active");
            document.getElementById("onboard-form").reset();
            loadRetainers(res.retainer_id);
        }).catch(err => alert(err.message));
    });
}

window.selectRetainer = selectRetainer;
window.transitionDeliverable = transitionDeliverable;
window.deleteDeliverable = deleteDeliverable;
window.scopeDecision = scopeDecision;
window.setScopeCost = setScopeCost;
window.uploadAttachment = uploadAttachment;
window.markNotificationRead = markNotificationRead;