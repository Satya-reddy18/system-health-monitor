const REFRESH_MS = 5000;
const RESOURCES = ["cpu", "ram", "disk"];

function updateClock() {
    document.getElementById("clock").textContent = new Date().toLocaleString();
}

function setStatus(el, status) {
    el.classList.remove("healthy", "warning", "critical");
    el.classList.add(status);
}

function renderList(listId, items, emptyText) {
    const list = document.getElementById(listId);
    list.innerHTML = "";
    if (!items.length) {
        list.innerHTML = `<li class="empty">${emptyText}</li>`;
        return;
    }
    items.forEach((line) => {
        const li = document.createElement("li");
        li.textContent = line;
        if (line.includes("| WARNING |")) li.classList.add("warn");
        list.appendChild(li);
    });
}

async function refreshMetrics() {
    try {
        const res = await fetch("/api/metrics");
        const m = await res.json();

        RESOURCES.forEach((key) => {
            const status = m.status[key];
            document.getElementById(`value-${key}`).textContent = `${m[key]}%`;
            const bar = document.getElementById(`bar-${key}`);
            bar.style.width = `${m[key]}%`;
            setStatus(bar, status);
            setStatus(document.getElementById(`card-${key}`), status);
            const badge = document.getElementById(`badge-${key}`);
            badge.textContent = status;
            setStatus(badge, status);
        });

        document.getElementById("detail-cpu").textContent = "Processor load across all cores";
        document.getElementById("detail-ram").textContent = `${m.ram_used_gb} GB of ${m.ram_total_gb} GB used`;
        document.getElementById("detail-disk").textContent = `${m.disk_used_gb} GB of ${m.disk_total_gb} GB used (${m.disk_path})`;
        document.getElementById("uptime").textContent = m.uptime;
        document.getElementById("last-updated").textContent = m.timestamp;

        const overall = m.alerts.length ? "critical"
            : Object.values(m.status).includes("warning") ? "warning" : "healthy";
        const overallEl = document.getElementById("overall-status");
        overallEl.textContent = overall.toUpperCase();
        overallEl.className = `value status-${overall}`;

        const banner = document.getElementById("alert-banner");
        if (m.alerts.length) {
            banner.textContent = "⚠ WARNING: " + m.alerts.join(" | ");
            banner.classList.remove("hidden");
        } else {
            banner.classList.add("hidden");
        }
    } catch (err) {
        document.getElementById("overall-status").textContent = "OFFLINE";
    }
}

async function refreshLogs() {
    try {
        const res = await fetch("/api/logs");
        const data = await res.json();
        renderList("alert-list", data.alerts, "No alerts recorded.");
        renderList("log-list", data.logs, "No logs yet.");
    } catch (err) {
        /* server unreachable; keep previous logs */
    }
}

async function refreshIncidentCount() {
    const el = document.getElementById("active-incidents");
    if (!el) return;
    try {
        const res = await fetch("/api/incidents/stats");
        if (!res.ok) throw new Error();
        const s = await res.json();
        el.textContent = s.active;
        el.className = `value ${s.active ? "status-critical" : "status-healthy"}`;
    } catch (err) {
        el.textContent = "--";
    }
}

function refreshAll() {
    refreshMetrics();
    refreshLogs();
    refreshIncidentCount();
}

updateClock();
setInterval(updateClock, 1000);
refreshAll();
setInterval(refreshAll, REFRESH_MS);
