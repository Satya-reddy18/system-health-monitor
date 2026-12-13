/* Incident Management dashboard. All server data is rendered with textContent (no innerHTML). */
(() => {
    const CSRF = document.querySelector('meta[name="csrf-token"]').content;
    const SIGNED_IN = document.body.dataset.signedIn === "1";
    const IS_ADMIN = document.body.dataset.admin === "1";
    const PAGE_SIZE = 25;
    const REFRESH_MS = 30000;

    let meta = null;
    let offset = 0;
    let total = 0;
    let currentTicket = null;

    // ---- helpers -------------------------------------------------------------
    function el(tag, attrs = {}, ...children) {
        const node = document.createElement(tag);
        for (const [k, v] of Object.entries(attrs)) {
            if (v === null || v === undefined || v === false) continue;
            if (k === "class") node.className = v;
            else if (k === "dataset") Object.assign(node.dataset, v);
            else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
            else node.setAttribute(k, v === true ? "" : v);
        }
        for (const c of children.flat()) {
            if (c === null || c === undefined || c === false) continue;
            node.append(c instanceof Node ? c : document.createTextNode(String(c)));
        }
        return node;
    }

    // replaceChildren() turns null/undefined into the text "null"; skip empty slots instead.
    function setChildren(node, ...children) {
        node.replaceChildren(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
    }

    const fmt = (iso) => (iso ? new Date(iso).toLocaleString() : "—");
    const slug = (s) => String(s).toLowerCase().replace(/[^a-z0-9]+/g, "-");
    const badge = (text, kind) => el("span", { class: `badge ${kind}-${slug(text)}` }, text);

    async function api(path, options = {}) {
        const opts = { headers: { Accept: "application/json" }, credentials: "same-origin", ...options };
        if (opts.body !== undefined) {
            opts.headers["Content-Type"] = "application/json";
            opts.headers["X-CSRF-Token"] = CSRF;
            opts.body = JSON.stringify(opts.body);
        } else if (opts.method && opts.method !== "GET") {
            opts.headers["X-CSRF-Token"] = CSRF;
        }
        const res = await fetch(path, opts);
        let data = null;
        try { data = await res.json(); } catch (_) { /* non-JSON */ }
        if (!res.ok) throw new Error((data && data.error) || `Request failed (${res.status})`);
        return data;
    }

    // Rebuild a <select>'s dynamic options, keeping its static ones and the current choice.
    function fillSelect(select, options, keepStatic = true) {
        const previous = select.value;
        const fixed = keepStatic ? Array.from(select.options).filter((o) => o.value === "" || o.value === "active" || o.value === "unassigned") : [];
        select.replaceChildren(...fixed.map((o) => el("option", { value: o.value }, o.textContent)));
        options.forEach(([value, label]) => select.append(el("option", { value }, label)));
        select.value = previous;
        if (select.selectedIndex < 0) select.selectedIndex = 0;
    }

    function showMsg(node, text, ok = false) {
        node.textContent = text;
        node.classList.toggle("ok", ok);
        node.classList.toggle("error", !ok && !!text);
    }

    // ---- meta / filters --------------------------------------------------------
    async function loadMeta() {
        meta = await api("/api/incidents/meta");
        const f = document.getElementById("filters");
        fillSelect(f.status, meta.statuses.map((s) => [s, s]));
        fillSelect(f.priority, meta.priorities.map((p) => [p.code, `${p.code} - ${p.label}`]));
        fillSelect(f.category, meta.categories.map((c) => [c, c]));
        fillSelect(f.assignee, meta.engineers.map((u) => [u.id, u.full_name]));

        const nf = document.getElementById("new-form");
        if (nf) {
            fillSelect(nf.category, meta.categories.map((c) => [c, c]), false);
            fillSelect(nf.priority, meta.priorities.map((p) => [p.code, `${p.code} - ${p.label}`]), false);
            nf.priority.value = "P3";
            fillSelect(nf.assignee_id, meta.engineers.map((u) => [u.id, u.full_name]));
        }
        renderTeam();
    }

    function renderTeam() {
        const list = document.getElementById("team-list");
        if (!meta.engineers.length) {
            list.replaceChildren(el("li", { class: "empty" }, "No support engineers yet."));
            return;
        }
        list.replaceChildren(...meta.engineers.map((u) => el("li", {},
            el("strong", {}, u.full_name),
            u.username ? el("span", { class: "muted" }, ` @${u.username}`) : null,
            el("span", { class: `badge role-${u.role}` }, u.role === "admin" ? "Admin" : "Support Engineer"),
            u.email ? el("span", { class: "muted small" }, u.email) : null)));
    }

    function filterParams() {
        const f = new FormData(document.getElementById("filters"));
        const p = new URLSearchParams();
        for (const [k, v] of f.entries()) if (v) p.set(k, v);
        p.set("limit", PAGE_SIZE);
        p.set("offset", offset);
        return p;
    }

    // ---- list ----------------------------------------------------------------------
    async function loadTickets() {
        const body = document.getElementById("ticket-body");
        try {
            const data = await api(`/api/incidents?${filterParams()}`);
            total = data.total;
            document.getElementById("ticket-count").textContent = `(${total})`;
            if (!data.items.length) {
                body.replaceChildren(el("tr", {}, el("td", { colspan: 7, class: "empty" }, "No tickets match these filters.")));
            } else {
                body.replaceChildren(...data.items.map((t) => el("tr", {
                    tabindex: 0, class: "clickable",
                    onclick: () => openTicket(t.number),
                    onkeydown: (e) => { if (e.key === "Enter") openTicket(t.number); },
                },
                el("td", { "data-label": "Number" }, el("strong", {}, t.number)),
                el("td", { "data-label": "Title" }, t.title, t.source === "monitor" ? el("span", { class: "tag" }, "auto") : null,
                    t.occurrence_count > 1 ? el("span", { class: "muted small" }, ` ×${t.occurrence_count}`) : null),
                el("td", { "data-label": "Priority" }, badge(t.priority, "pri")),
                el("td", { "data-label": "Status" }, badge(t.status, "st")),
                el("td", { "data-label": "Category" }, t.category),
                el("td", { "data-label": "Assignee" }, t.assignee ? t.assignee.full_name : el("span", { class: "muted" }, "Unassigned")),
                el("td", { "data-label": "Updated" }, fmt(t.updated_at)))));
            }
            const page = Math.floor(offset / PAGE_SIZE) + 1;
            const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
            document.getElementById("page-info").textContent = `Page ${page} of ${pages}`;
            document.getElementById("prev-page").disabled = offset === 0;
            document.getElementById("next-page").disabled = offset + PAGE_SIZE >= total;
        } catch (err) {
            body.replaceChildren(el("tr", {}, el("td", { colspan: 7, class: "empty error" }, err.message)));
        }
    }

    // ---- stats --------------------------------------------------------------------
    async function loadStats() {
        try {
            const s = await api("/api/incidents/stats");
            const set = (k, v) => { const n = document.querySelector(`[data-stat-value="${k}"]`); if (n) n.textContent = v; };
            set("total", s.total);
            Object.entries(s.by_status).forEach(([k, v]) => set(k, v));
            set("mttr", s.mttr_display);
            document.getElementById("mttr-note").textContent =
                `MTTR ${s.mttr_display} across ${s.resolved_count} resolved incident(s) (time from creation to resolution).`;

            document.getElementById("by-priority").replaceChildren(...meta.priorities.map((p) =>
                el("li", {}, badge(p.code, "pri"), el("span", {}, p.label), el("strong", {}, s.active_by_priority[p.code]))));
            const cats = Object.entries(s.by_category);
            document.getElementById("by-category").replaceChildren(...(cats.length
                ? cats.map(([c, n]) => el("li", {}, el("span", {}, c), el("strong", {}, n)))
                : [el("li", { class: "empty" }, "No tickets yet.")]));

            const hist = document.getElementById("resolution-history");
            hist.replaceChildren(...(s.resolution_history.length
                ? s.resolution_history.map((h) => el("li", { class: "clickable", onclick: () => openTicket(h.number) },
                    el("div", {}, el("strong", {}, h.number), " ", badge(h.priority, "pri"), " ", h.title),
                    el("div", { class: "muted small" },
                        `Resolved ${fmt(h.resolved_at)} · ${h.assignee || "Unassigned"} · time to resolve ${h.time_to_resolve}`)))
                : [el("li", { class: "empty" }, "No resolved incidents yet.")]));
        } catch (_) { /* keep previous values */ }
    }

    // ---- detail -------------------------------------------------------------------
    async function openTicket(ref) {
        try {
            currentTicket = await api(`/api/incidents/${encodeURIComponent(ref)}`);
            renderDetail();
            const dlg = document.getElementById("detail-dialog");
            if (!dlg.open) dlg.showModal();
        } catch (err) {
            alert(err.message);
        }
    }

    function section(title, ...content) {
        return el("section", { class: "detail-section" }, el("h3", {}, title), ...content);
    }

    function textBlock(text, empty) {
        return text ? el("p", { class: "pre" }, text) : el("p", { class: "muted" }, empty);
    }

    function renderDetail() {
        const t = currentTicket;
        document.getElementById("d-number").textContent = `${t.number} · ${t.source === "monitor" ? "Automatic (monitoring)" : "Manual"}`;
        document.getElementById("detail-title").textContent = t.title;
        document.getElementById("d-badges").replaceChildren(badge(t.priority_label, "pri"), badge(t.status, "st"),
            el("span", { class: "badge" }, t.category));

        const a = t.assignee;
        const facts = [
            ["Assignee", a ? `${a.full_name} (${a.username ? "@" + a.username + ", " : ""}${a.role === "admin" ? "Admin" : "Support Engineer"})${a.email ? " · " + a.email : ""}` : "Unassigned"],
            ["Created by", t.created_by || "—"],
            ["Created", fmt(t.created_at)],
            ["Last updated", fmt(t.updated_at)],
            ["Resolved", fmt(t.resolved_at)],
            ["Closed", fmt(t.closed_at)],
        ];
        if (t.source === "monitor") {
            facts.push(["Occurrences", t.occurrence_count], ["Last value", t.last_metric_value != null ? `${t.last_metric_value}%` : "—"],
                ["Peak value", t.peak_metric_value != null ? `${t.peak_metric_value}%` : "—"], ["Last detected", fmt(t.last_detected_at)]);
            if (t.recovered_at) facts.push(["Metric recovered", `${fmt(t.recovered_at)} (awaiting verification)`]);
        }
        if (t.reopen_count) facts.push(["Times reopened", t.reopen_count]);

        const body = document.getElementById("detail-body");
        setChildren(body,
            el("dl", { class: "facts" }, ...facts.flatMap(([k, v]) => [el("dt", {}, k), el("dd", {}, v)])),
            section("Description", textBlock(t.description, "No description.")),
            t.restricted
                ? el("p", { class: "demo-banner" }, "Troubleshooting comments, root cause analysis and resolution notes are visible to signed-in support staff only.")
                : actionsSection(t),
            t.restricted ? null : aiSection(t),
            t.restricted ? null : section("Root Cause Analysis", textBlock(t.root_cause, "Not recorded yet.")),
            t.restricted ? null : section("Resolution Notes", textBlock(t.resolution_notes, "Not recorded yet.")),
            !t.restricted && t.status !== "Closed" ? investigationSection(t) : null,
            t.restricted ? null : section("Troubleshooting & Activity",
                t.comments.length
                    ? el("ul", { class: "timeline" }, ...t.comments.map((c) => el("li", { class: `kind-${c.kind}` },
                        el("div", { class: "muted small" }, `${fmt(c.created_at)} · ${c.author} · ${c.kind}`),
                        el("p", { class: "pre" }, c.body))))
                    : el("p", { class: "muted" }, "No comments yet."),
                SIGNED_IN && t.status !== "Closed" ? commentForm(t) : null),
            el("div", { class: "detail-columns" },
                section("Status History", el("ul", { class: "timeline" }, ...t.status_history.map((h) => el("li", {},
                    el("div", { class: "muted small" }, `${fmt(h.at)} · ${h.by}`),
                    el("div", {}, h.from ? `${h.from} → ${h.to}` : h.to), h.note ? el("div", { class: "muted small pre" }, h.note) : null)))),
                section("Assignment History", t.assignment_history.length
                    ? el("ul", { class: "timeline" }, ...t.assignment_history.map((h) => el("li", {},
                        el("div", { class: "muted small" }, `${fmt(h.at)} · by ${h.by}`),
                        el("div", {}, `${h.from || "Unassigned"} → ${h.to || "Unassigned"}`))))
                    : el("p", { class: "muted" }, "Never assigned."))),
            IS_ADMIN ? el("div", { class: "danger-zone" },
                el("button", { class: "btn btn-danger", type: "button", onclick: deleteTicket }, `Delete ${t.number}`)) : null,
        );
    }

    function msgNode() { return el("p", { class: "form-msg", role: "alert" }); }

    async function submitAction(path, method, payload, msg) {
        try {
            currentTicket = await api(path, { method, body: payload });
            renderDetail();
            refreshLists();
        } catch (err) {
            showMsg(msg, err.message);
        }
    }

    function actionsSection(t) {
        const path = `/api/incidents/${t.number}`;
        const nodes = [];
        if (t.status !== "Closed") {
            const msgA = msgNode();
            const sel = el("select", { name: "assignee_id", "aria-label": "Assign to" },
                el("option", { value: "" }, "Unassigned"),
                ...meta.engineers.map((u) => el("option", { value: u.id, selected: t.assignee && t.assignee.id === u.id }, u.full_name)));
            nodes.push(el("form", { class: "inline-form", onsubmit: (e) => {
                e.preventDefault();
                submitAction(`${path}/assign`, "POST", { assignee_id: sel.value ? Number(sel.value) : null }, msgA);
            } }, el("label", {}, t.assignee ? "Reassign to " : "Assign to ", sel),
            el("button", { class: "btn", type: "submit" }, t.assignee ? "Reassign" : "Assign"), msgA));

            const msgP = msgNode();
            const pri = el("select", { "aria-label": "Priority" },
                ...meta.priorities.map((p) => el("option", { value: p.code, selected: p.code === t.priority }, `${p.code} - ${p.label}`)));
            nodes.push(el("form", { class: "inline-form", onsubmit: (e) => {
                e.preventDefault();
                submitAction(path, "PATCH", { priority: pri.value }, msgP);
            } }, el("label", {}, "Priority ", pri), el("button", { class: "btn btn-ghost", type: "submit" }, "Update"), msgP));
        }

        if (t.allowed_transitions.length) {
            const msgS = msgNode();
            const status = el("select", { "aria-label": "New status" },
                ...t.allowed_transitions.map((s) => el("option", { value: s }, s)));
            const note = el("textarea", { rows: 2, maxlength: 2000, placeholder: "Note (required for Pending and Reopened)" });
            const resFields = el("div", { class: "res-fields" },
                el("label", {}, "Root cause", el("textarea", { name: "root_cause", rows: 2, maxlength: 5000 }, t.root_cause || "")),
                el("label", {}, "Resolution notes (required)", el("textarea", { name: "resolution_notes", rows: 2, maxlength: 5000 }, t.resolution_notes || "")));
            const toggle = () => resFields.classList.toggle("hidden", status.value !== "Resolved");
            status.addEventListener("change", toggle);
            toggle();
            nodes.push(el("form", { class: "status-form", onsubmit: (e) => {
                e.preventDefault();
                const payload = { status: status.value, note: note.value };
                if (status.value === "Resolved") {
                    payload.root_cause = resFields.querySelector("[name=root_cause]").value;
                    payload.resolution_notes = resFields.querySelector("[name=resolution_notes]").value;
                }
                submitAction(`${path}/status`, "POST", payload, msgS);
            } }, el("label", {}, `Change status (currently ${t.status}) `, status), note, resFields,
            el("button", { class: "btn", type: "submit" }, "Update Status"), msgS));
        }
        return section("Actions", ...nodes);
    }

    // ---- AI Incident Analyzer (advisory only: it never changes the ticket) ----------
    const aiResults = {};  // ticket number -> last analysis shown in this page

    function aiSection(t) {
        const cfg = meta && meta.ai;
        if (!SIGNED_IN || !cfg) return null;
        const out = el("div", { id: "ai-output", class: "ai-output", "aria-live": "polite" });
        const msg = msgNode();
        const btn = el("button", { class: "btn btn-ai", type: "button", disabled: !cfg.enabled }, "Analyze with AI");
        btn.addEventListener("click", async () => {
            btn.disabled = true;
            btn.textContent = "Analyzing…";
            showMsg(msg, "");
            try {
                const result = await api(`/api/incidents/${encodeURIComponent(t.number)}/ai-analysis`, { method: "POST", body: {} });
                aiResults[t.number] = result;
                // The popup may have been re-rendered or switched to another ticket meanwhile.
                const live = document.getElementById("ai-output");
                if (live && currentTicket && currentTicket.number === t.number) setChildren(live, renderAnalysis(result));
            } catch (err) {
                showMsg(msg, err.message);
            } finally {
                btn.disabled = false;
                btn.textContent = "Analyze with AI";
            }
        });
        if (aiResults[t.number]) setChildren(out, renderAnalysis(aiResults[t.number]));
        return section("AI Incident Analyzer",
            el("p", { class: "muted small" }, cfg.enabled
                ? `Sends a minimal, redacted summary of this incident (no names, emails, comments, root cause or resolution notes) to Google Gemini (${cfg.model}). The AI only suggests; it never changes the ticket.`
                : "AI analysis is not configured on this server. An administrator can enable it by setting GEMINI_API_KEY."),
            el("div", { class: "inline-form" }, btn), msg, out);
    }

    function renderAnalysis(r) {
        const a = r.analysis;
        return el("div", { class: "ai-result" },
            el("p", { class: "ai-warning" }, r.disclaimer),
            r.metrics_warning ? el("p", { class: "ai-warning" }, r.metrics_warning) : null,
            el("h4", {}, "Summary"), el("p", { class: "pre" }, a.summary),
            el("h4", {}, "Possible causes (unconfirmed, not root cause analysis)"),
            el("ul", { class: "ai-list" }, ...a.possible_causes.map((c) => el("li", {},
                el("strong", {}, c.cause), " ", el("span", { class: `badge ai-${c.likelihood}` }, `${c.likelihood} likelihood`),
                el("div", { class: "muted small pre" }, c.reasoning)))),
            el("h4", {}, "Suggested troubleshooting steps"),
            el("ol", { class: "ai-list" }, ...a.troubleshooting_steps.map((s) => el("li", { class: "pre" }, s))),
            el("h4", {}, "Suggested escalation"),
            el("p", {}, el("strong", {}, a.escalation.team), el("span", { class: "muted" }, ` · ${a.escalation.reason}`)),
            el("h4", {}, "Suggested incident notes (draft)"),
            el("p", { class: "pre ai-notes" }, a.suggested_notes),
            el("p", { class: "muted small" }, `Generated ${fmt(r.generated_at)} by ${r.model}. Not saved to the ticket.`));
    }

    function investigationSection(t) {
        const msg = msgNode();
        const rc = el("textarea", { rows: 3, maxlength: 5000 }, t.root_cause || "");
        const rn = el("textarea", { rows: 3, maxlength: 5000 }, t.resolution_notes || "");
        return section("Investigation",
            el("form", { class: "stack-form", onsubmit: (e) => {
                e.preventDefault();
                submitAction(`/api/incidents/${t.number}/investigation`, "PUT", { root_cause: rc.value, resolution_notes: rn.value }, msg);
            } }, el("label", {}, "Root cause analysis", rc), el("label", {}, "Resolution notes", rn),
            el("button", { class: "btn btn-ghost", type: "submit" }, "Save Investigation"), msg));
    }

    function commentForm(t) {
        const msg = msgNode();
        const body = el("textarea", { rows: 3, maxlength: 5000, required: true, placeholder: "Add a troubleshooting step or finding" });
        const kind = el("select", { "aria-label": "Comment type" },
            el("option", { value: "troubleshooting" }, "Troubleshooting"), el("option", { value: "note" }, "Note"));
        return el("form", { class: "stack-form", onsubmit: (e) => {
            e.preventDefault();
            submitAction(`/api/incidents/${t.number}/comments`, "POST", { body: body.value, kind: kind.value }, msg);
        } }, body, el("div", { class: "inline-form" }, kind, el("button", { class: "btn", type: "submit" }, "Add Comment")), msg);
    }

    async function deleteTicket() {
        const t = currentTicket;
        if (!confirm(`Permanently delete ${t.number}? This cannot be undone.`)) return;
        try {
            await api(`/api/incidents/${t.number}`, { method: "DELETE" });
            document.getElementById("detail-dialog").close();
            refreshLists();
        } catch (err) {
            alert(err.message);
        }
    }

    // ---- create / users ---------------------------------------------------------------
    function wireForms() {
        const btn = document.getElementById("new-ticket-btn");
        const dlg = document.getElementById("new-dialog");
        const form = document.getElementById("new-form");
        if (btn) btn.addEventListener("click", () => { form.reset(); form.priority.value = "P3"; showMsg(document.getElementById("new-msg"), ""); dlg.showModal(); });
        form.addEventListener("submit", async (e) => {
            e.preventDefault();
            const payload = {
                title: form.title.value, description: form.description.value,
                category: form.category.value, priority: form.priority.value,
                assignee_id: form.assignee_id.value ? Number(form.assignee_id.value) : null,
            };
            try {
                const t = await api("/api/incidents", { method: "POST", body: payload });
                dlg.close();
                refreshLists();
                openTicket(t.number);
            } catch (err) {
                showMsg(document.getElementById("new-msg"), err.message);
            }
        });

        const userForm = document.getElementById("user-form");
        if (userForm) userForm.addEventListener("submit", async (e) => {
            e.preventDefault();
            const msg = document.getElementById("user-msg");
            const payload = Object.fromEntries(new FormData(userForm).entries());
            try {
                const u = await api("/api/users", { method: "POST", body: payload });
                userForm.reset();
                showMsg(msg, `Created ${u.full_name} (@${u.username}).`, true);
                await loadMeta();
            } catch (err) {
                showMsg(msg, err.message);
            }
        });

        document.querySelectorAll("dialog [data-close]").forEach((b) =>
            b.addEventListener("click", () => b.closest("dialog").close()));

        const filters = document.getElementById("filters");
        let timer = null;
        const reload = () => { offset = 0; loadTickets(); };
        filters.addEventListener("change", reload);
        filters.addEventListener("input", (e) => { if (e.target.name === "q") { clearTimeout(timer); timer = setTimeout(reload, 300); } });
        filters.addEventListener("reset", () => setTimeout(reload, 0));
        filters.addEventListener("submit", (e) => { e.preventDefault(); reload(); });

        document.querySelectorAll(".stat-card").forEach((card) => card.addEventListener("click", () => {
            const key = card.dataset.stat;
            if (key === "mttr") return;
            filters.status.value = key === "total" ? "" : key;
            reload();
        }));
        document.getElementById("prev-page").addEventListener("click", () => { offset = Math.max(0, offset - PAGE_SIZE); loadTickets(); });
        document.getElementById("next-page").addEventListener("click", () => { offset += PAGE_SIZE; loadTickets(); });

        const date = document.getElementById("report-date");
        const now = new Date();
        date.value = now.toISOString().slice(0, 10);  // reports use UTC days
    }

    function refreshLists() {
        loadTickets();
        loadStats();
    }

    // ---- security logs (admins only; the API also enforces this) ----------------------
    const SEC_PAGE = 25;
    let secOffset = 0;
    let secOptionsLoaded = false;
    const label = (s) => s.replace(/_/g, " ");

    async function loadSecurityEvents() {
        const form = document.getElementById("sec-filters");
        if (!form) return;
        const params = new URLSearchParams();
        for (const [k, v] of new FormData(form).entries()) if (v) params.set(k, v);
        params.set("limit", SEC_PAGE);
        params.set("offset", secOffset);
        const body = document.getElementById("sec-body");
        try {
            const data = await api(`/api/security-events?${params}`);
            if (!secOptionsLoaded) {
                fillSelect(form.event_type, data.event_types.map((t) => [t, label(t)]));
                fillSelect(form.result, data.results.map((r) => [r, r]));
                secOptionsLoaded = true;
            }
            document.getElementById("sec-count").textContent = `(${data.total})`;
            if (!data.items.length) {
                body.replaceChildren(el("tr", {}, el("td", { colspan: 8, class: "empty" }, "No security events match these filters.")));
            } else {
                body.replaceChildren(...data.items.map((e) => el("tr", {},
                    el("td", { "data-label": "Time" }, fmt(e.timestamp)),
                    el("td", { "data-label": "Event" }, label(e.event_type)),
                    el("td", { "data-label": "Result" }, el("span", { class: `badge sec-${e.result}` }, e.result)),
                    el("td", { "data-label": "Actor" }, e.actor),
                    el("td", { "data-label": "Action" }, e.action),
                    el("td", { "data-label": "Target" }, e.target || "—"),
                    el("td", { "data-label": "Details" }, e.details || "—"),
                    el("td", { "data-label": "IP" }, e.ip_address || "—"))));
            }
            const pages = Math.max(1, Math.ceil(data.total / SEC_PAGE));
            document.getElementById("sec-page").textContent = `Page ${Math.floor(secOffset / SEC_PAGE) + 1} of ${pages}`;
            document.getElementById("sec-prev").disabled = secOffset === 0;
            document.getElementById("sec-next").disabled = secOffset + SEC_PAGE >= data.total;
        } catch (err) {
            body.replaceChildren(el("tr", {}, el("td", { colspan: 8, class: "empty error" }, err.message)));
        }
    }

    function wireSecurityLogs() {
        const form = document.getElementById("sec-filters");
        if (!form) return;
        let timer = null;
        const reload = () => { secOffset = 0; loadSecurityEvents(); };
        form.addEventListener("change", reload);
        form.addEventListener("input", (e) => { if (e.target.name === "q") { clearTimeout(timer); timer = setTimeout(reload, 300); } });
        form.addEventListener("reset", () => setTimeout(reload, 0));
        form.addEventListener("submit", (e) => { e.preventDefault(); reload(); });
        document.getElementById("sec-refresh").addEventListener("click", loadSecurityEvents);
        document.getElementById("sec-prev").addEventListener("click", () => { secOffset = Math.max(0, secOffset - SEC_PAGE); loadSecurityEvents(); });
        document.getElementById("sec-next").addEventListener("click", () => { secOffset += SEC_PAGE; loadSecurityEvents(); });
        loadSecurityEvents();
    }

    async function init() {
        wireForms();
        try {
            await loadMeta();
        } catch (err) {
            document.getElementById("ticket-body").replaceChildren(
                el("tr", {}, el("td", { colspan: 7, class: "empty error" }, err.message)));
            return;
        }
        refreshLists();
        if (IS_ADMIN) wireSecurityLogs();
        setInterval(() => { if (!document.querySelector("dialog[open]")) refreshLists(); }, REFRESH_MS);
    }

    init();
})();
