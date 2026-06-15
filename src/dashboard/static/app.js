const POLL_MS = 5000;

const $ = (id) => document.getElementById(id);

let lastActiveKeys = new Set();
let historyFilterMode = "all"; // all | recovered | failed

function fmtTime(ts) {
  if (!ts || ts === "None") return "—";
  try {
    const d = new Date(ts);
    if (isNaN(d.getTime())) return ts;
    return d.toLocaleString();
  } catch {
    return ts;
  }
}

function badge(text, cls) {
  return `<span class="badge ${cls}">${escapeHtml(text)}</span>`;
}

function escapeHtml(v) {
  return String(v ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function deviceStatusToBadge(dev) {
  const ok = dev?.device_ping?.ok === true;
  return ok ? badge("Online", "ok") : badge("Down", "bad");
}

function pingText(dev) {
  const ok = dev?.device_ping?.ok === true;
  const detail = dev?.device_ping?.detail ?? "";
  if (!detail) return ok ? "OK" : "N/A";
  return detail;
}

function computeStats(statusObj, activeObj, historyArr) {
  const devices = Object.values(statusObj || {});
  const online = devices.filter(d => d.device_ping?.ok === true).length;
  const total = devices.length;
  const activeCount = Object.keys(activeObj || {}).length;

  const recovering = Object.values(activeObj || {}).filter(a => (a.action_taken && a.retries > 0)).length;
  const failed = (historyArr || []).filter(h => h.success === false).length;

  const healthPct = total === 0 ? 0 : Math.round((online / total) * 100);
  return { online, incidents: activeCount, recovering, failed, deviceCount: total, healthPct };
}

async function fetchJSON(url) {
  const res = await fetch(url, { cache: "no-store" });
  return await res.json();
}

function normalizeText(s) {
  return String(s ?? "").toLowerCase();
}

function renderDevices(statusObj, filterText) {
  const tbody = $("tblDevices").querySelector("tbody");
  const keys = Object.keys(statusObj || {});
  const q = normalizeText(filterText);

  const items = keys.map(name => ({ name, d: statusObj[name] }));

  const filtered = !q ? items : items.filter(({ name, d }) => {
    const hay = [name, d.role, d.ip, d.device_ping?.detail].map(normalizeText).join(" ");
    return hay.includes(q);
  });

  if (filtered.length === 0) {
    tbody.innerHTML = `<tr><td class="muted" colspan="6">No matching devices.</td></tr>`;
    $("deviceCount").textContent = `${keys.length} devices`;
    return;
  }

  const rows = filtered.map(({ name, d }) => {
    const role = escapeHtml(d.role || "—");
    const ip = escapeHtml(d.ip || "—");
    const st = deviceStatusToBadge(d);
    const ping = escapeHtml(pingText(d));
    const last = escapeHtml(fmtTime(d.ts));

    return `
      <tr>
        <td><b>${escapeHtml(name)}</b></td>
        <td>${role}</td>
        <td>${ip}</td>
        <td>${st}</td>
        <td>${ping}</td>
        <td>${last}</td>
      </tr>
    `;
  }).join("");

  tbody.innerHTML = rows;
  $("deviceCount").textContent = `${keys.length} devices`;
}

function renderActive(activeObj, filterText) {
  const tbody = $("tblActive").querySelector("tbody");
  const keys = Object.keys(activeObj || {});
  const q = normalizeText(filterText);

  if (keys.length === 0) {
    tbody.innerHTML = `<tr><td class="muted" colspan="4">No active incidents.</td></tr>`;
    $("activeCount").textContent = "0 active";
    return;
  }

  const items = keys.map(k => ({ k, a: activeObj[k] }));
  const filtered = !q ? items : items.filter(({ a }) => {
    const hay = [a.target, a.fault_type, a.action_taken].map(normalizeText).join(" ");
    return hay.includes(q);
  });

  if (filtered.length === 0) {
    tbody.innerHTML = `<tr><td class="muted" colspan="4">No matching incidents.</td></tr>`;
    $("activeCount").textContent = `${keys.length} active`;
    return;
  }

  const rows = filtered.map(({ a }) => {
    const ft = String(a.fault_type || "—");
    const target = escapeHtml(a.target || "—");
    const retries = a.retries ?? 0;
    const action = escapeHtml(a.action_taken || "—");

    const typeBadge =
      ft.includes("SERVICE") ? badge(ft, "info") :
      ft.includes("LINK") ? badge(ft, "warn") :
      ft.includes("UNREACH") ? badge(ft, "bad") :
      badge(ft, "warn");

    return `
      <tr>
        <td><b>${target}</b></td>
        <td>${typeBadge}</td>
        <td>${retries}</td>
        <td>${action}</td>
      </tr>
    `;
  }).join("");

  tbody.innerHTML = rows;
  $("activeCount").textContent = `${keys.length} active`;
}

function renderHistory(historyArr, filterText) {
  const tbody = $("tblHistory").querySelector("tbody");
  const q = normalizeText(filterText);

  if (!historyArr || historyArr.length === 0) {
    tbody.innerHTML = `<tr><td class="muted" colspan="7">No history yet…</td></tr>`;
    return;
  }

  let arr = historyArr.slice().reverse();

  if (historyFilterMode === "recovered") {
    arr = arr.filter(h => h.success === true);
  } else if (historyFilterMode === "failed") {
    arr = arr.filter(h => h.success === false);
  }

  if (q) {
    arr = arr.filter(h => {
      const hay = [
        h.target,
        h.fault_type,
        h.down_ts,
        h.recover_ts,
        String(h.downtime_s),
        h.action_taken,
        String(h.success)
      ].map(normalizeText).join(" ");
      return hay.includes(q);
    });
  }

  arr = arr.slice(0, 70);

  if (arr.length === 0) {
    tbody.innerHTML = `<tr><td class="muted" colspan="7">No matching history.</td></tr>`;
    return;
  }

  const rows = arr.map(h => {
    const target = escapeHtml(h.target || "—");
    const ft = String(h.fault_type || "—");
    const down = escapeHtml(fmtTime(h.down_ts));
    const rec = escapeHtml(fmtTime(h.recover_ts));
    const dt = (h.downtime_s !== null && h.downtime_s !== undefined) ? `${h.downtime_s}s` : "—";
    const action = escapeHtml(h.action_taken || "—");
    const result = (h.success === true) ? badge("Recovered", "ok") : badge("Failed", "bad");

    const typeBadge =
      ft.includes("SERVICE") ? badge(ft, "info") :
      ft.includes("LINK") ? badge(ft, "warn") :
      ft.includes("UNREACH") ? badge(ft, "bad") :
      badge(ft, "warn");

    return `
      <tr>
        <td><b>${target}</b></td>
        <td>${typeBadge}</td>
        <td>${down}</td>
        <td>${rec}</td>
        <td>${escapeHtml(dt)}</td>
        <td>${action}</td>
        <td>${result}</td>
      </tr>
    `;
  }).join("");

  tbody.innerHTML = rows;
}

function setHealthRing(pct) {
  const ring = $("healthRing");
  const clamped = Math.max(0, Math.min(100, Number(pct) || 0));
  const deg = Math.round((clamped / 100) * 360);

  let c = "var(--red)";
  if (clamped >= 80) c = "var(--green)";
  else if (clamped >= 50) c = "var(--amber)";

  ring.style.background = `conic-gradient(${c} ${deg}deg, rgba(255,255,255,.10) 0deg)`;
}

function drawSparkline(historyArr) {
  const svg = $("sparkline");
  if (!svg) return;

  const pts = (historyArr || []).slice(-40).map(h => (h.success === false ? 1 : 0));
  if (pts.length < 2) {
    svg.innerHTML = "";
    return;
  }

  const w = 120, h = 28;
  const max = Math.max(...pts, 1);
  const min = Math.min(...pts, 0);

  const xStep = w / (pts.length - 1);
  const scaleY = (v) => {
    const t = (v - min) / (max - min || 1);
    return h - 4 - t * (h - 8);
  };

  const d = pts.map((v, i) => {
    const x = i * xStep;
    const y = scaleY(v);
    return `${i === 0 ? "M" : "L"}${x.toFixed(2)} ${y.toFixed(2)}`;
  }).join(" ");

  const dArea = `${d} L ${w} ${h} L 0 ${h} Z`;

  svg.innerHTML = `
    <path class="grid" d="M0 ${h-1} H${w}" />
    <path class="area" d="${dArea}" />
    <path d="${d}" />
  `;
}

function toast(title, subtitle) {
  const host = $("toasts");
  if (!host) return;

  const el = document.createElement("div");
  el.className = "toast";
  el.innerHTML = `
    <div class="t-row">
      <div>
        <div class="t-title">${escapeHtml(title)}</div>
        <div class="t-sub">${escapeHtml(subtitle)}</div>
      </div>
      <button class="t-x" aria-label="Dismiss">×</button>
    </div>
  `;

  el.querySelector(".t-x").addEventListener("click", () => el.remove());
  host.appendChild(el);

  setTimeout(() => {
    if (el.isConnected) el.remove();
  }, 6500);
}

function diffAndNotify(activeObj) {
  const keys = new Set(Object.keys(activeObj || {}));
  const added = [];
  for (const k of keys) {
    if (!lastActiveKeys.has(k)) added.push(k);
  }

  if (added.length) {
    const first = activeObj[added[0]];
    const t = first?.target || "Unknown target";
    const ft = first?.fault_type || "Incident";
    toast("New incident detected", `${ft} • ${t}`);
  }

  lastActiveKeys = keys;
}

function setManagerOnline(isOnline) {
  const dot = document.querySelector(".dot");
  if (!dot) return;

  $("mgrOnline").textContent = isOnline ? "Online" : "Offline";
  $("mgrState").textContent = isOnline ? "ONLINE" : "OFFLINE";
  $("mgrState").classList.toggle("ok", isOnline);
  dot.classList.toggle("ok", isOnline);
  dot.classList.toggle("bad", !isOnline);
}

function initTheme() {
  const key = "autoheal_theme";
  const saved = localStorage.getItem(key);
  if (saved === "light" || saved === "dark") {
    document.documentElement.dataset.theme = saved;
  }

  const toggle = () => {
    const cur = document.documentElement.dataset.theme || "dark";
    const next = cur === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    localStorage.setItem(key, next);

    const ic = $("btnThemeDesktop")?.querySelector(".chip-ic");
    if (ic) ic.textContent = next === "dark" ? "☾" : "☀";
  };

  $("btnTheme")?.addEventListener("click", toggle);
  $("btnThemeDesktop")?.addEventListener("click", toggle);

  const ic = $("btnThemeDesktop")?.querySelector(".chip-ic");
  const cur = document.documentElement.dataset.theme || "dark";
  if (ic) ic.textContent = cur === "dark" ? "☾" : "☀";
}

function initMobileNav() {
  const sidebar = $("sidebar");
  const overlay = $("overlay");
  if (!sidebar || !overlay) return;

  const open = () => { sidebar.classList.add("open"); overlay.classList.add("show"); };
  const close = () => { sidebar.classList.remove("open"); overlay.classList.remove("show"); };

  $("btnMenu")?.addEventListener("click", open);
  overlay.addEventListener("click", close);
  sidebar.querySelectorAll("a.nav-item").forEach(a => a.addEventListener("click", close));
}

function initHistoryFilter() {
  document.querySelectorAll(".seg-btn").forEach(btn => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".seg-btn").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      historyFilterMode = btn.dataset.history || "all";
      refresh();
    });
  });
}

async function refresh() {
  try {
    const [statusObj, activeObj, historyArr] = await Promise.all([
      fetchJSON("/api/status"),
      fetchJSON("/api/active"),
      fetchJSON("/api/history"),
    ]);

    diffAndNotify(activeObj);

    renderDevices(statusObj, $("filterDevices")?.value);
    renderActive(activeObj, $("filterActive")?.value);
    renderHistory(historyArr, $("filterHistory")?.value);

    const stats = computeStats(statusObj, activeObj, historyArr);
    $("statOnline").textContent = stats.online;
    $("statIncidents").textContent = stats.incidents;
    $("statRecovering").textContent = stats.recovering;
    $("statHealth").textContent = `${stats.healthPct}%`;
    setHealthRing(stats.healthPct);
    drawSparkline(historyArr);

    $("lastUpdate").textContent = new Date().toLocaleTimeString();
    setManagerOnline(true);
  } catch (e) {
    setManagerOnline(false);
    console.error(e);
  }
}

document.addEventListener("DOMContentLoaded", () => {
  $("pollInterval").textContent = `${Math.round(POLL_MS / 1000)}s`;

  initTheme();
  initMobileNav();
  initHistoryFilter();

  $("filterDevices")?.addEventListener("input", () => refresh());
  $("filterActive")?.addEventListener("input", () => refresh());
  $("filterHistory")?.addEventListener("input", () => refresh());

  $("btnRefresh")?.addEventListener("click", (e) => {
    e.preventDefault();
    refresh();
  });

  refresh();
  setInterval(refresh, POLL_MS);
});