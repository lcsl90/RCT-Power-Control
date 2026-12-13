"use strict";

/* ================================================================ Hilfen */
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const nf0 = new Intl.NumberFormat("de-DE", { maximumFractionDigits: 0 });
const nf1 = new Intl.NumberFormat("de-DE", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const nf2 = new Intl.NumberFormat("de-DE", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const nfKw = new Intl.NumberFormat("de-DE", { maximumFractionDigits: 2 });
const DAYS = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"];
const STRATEGY = { 0: "SOC-Ziel = SOC", 1: "Konstant", 2: "Extern", 3: "Mittl. Batteriespannung", 4: "Intern", 5: "Zeitplan" };
const INV_STATE = {
  0: "Standby", 1: "Initialisierung", 2: "Standby", 3: "Effizienz", 4: "Isolationsprüfung", 5: "Inselprüfung",
  6: "Wartet auf Energie", 7: "Symmetrierung", 8: "Relaistest", 9: "Netz passiv", 10: "Batterie passiv (Vorb.)",
  11: "Inselbetrieb", 12: "Hardware-Prüfung", 13: "Netzbetrieb",
};

const isNum = (v) => typeof v === "number" && Number.isFinite(v);
function fmtW(w) {
  if (!isNum(w)) return "–";
  if (Math.abs(w) < 0.5) w = 0;   // kein "-0 W"
  const a = Math.abs(w);
  return a >= 1000 ? `${nf2.format(w / 1000)} kW` : `${nf0.format(w)} W`;
}
function fmtWh(wh) {
  if (!isNum(wh)) return "–";
  if (Math.abs(wh) < 0.5) wh = 0;
  return Math.abs(wh) >= 1000 ? `${nf1.format(wh / 1000)} kWh` : `${nf0.format(wh)} Wh`;
}
const fmtCt = (ct) => (isNum(ct) ? `${nf1.format(ct)} ct/kWh` : "–");
const fmtKwh = (k) => (isNum(k) ? `${nf1.format(k)} kWh` : "–");
const fmtPct = (f, digits = 0) => (isNum(f) ? `${(f * 100).toFixed(digits).replace(".", ",")} %` : "–");
const fmtTime = (iso) => (iso ? new Date(iso).toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" }) : "");
function fmtWhen(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  const today = new Date();
  const tomorrow = new Date(); tomorrow.setDate(today.getDate() + 1);
  const t = fmtTime(iso);
  if (d.toDateString() === today.toDateString()) return `heute ${t}`;
  if (d.toDateString() === tomorrow.toDateString()) return `morgen ${t}`;
  return `${DAYS[(d.getDay() + 6) % 7]} ${d.toLocaleDateString("de-DE", { day: "2-digit", month: "2-digit" })} ${t}`;
}
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

async function api(method, path, body) {
  const res = await fetch(path, {
    method,
    headers: { "Content-Type": "application/json", "X-RCT-Control": "1" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let data = null;
  try { data = await res.json(); } catch { /* leer */ }
  if (res.status === 401 && !path.startsWith("api/auth/")) {
    location.replace("login");
    throw new Error("Bitte anmelden");
  }
  if (!res.ok) {
    let msg = data && data.detail;
    if (Array.isArray(msg)) msg = msg.map((e) => e.msg).join("; ");
    throw new Error(msg || `Fehler ${res.status}`);
  }
  return data;
}

let toastTimer;
function toast(text, isError = false) {
  const t = $("#toast");
  t.textContent = text;
  t.className = `toast show${isError ? " error" : ""}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.className = "toast"; }, isError ? 6000 : 3000);
}

function confirmDialog(title, text, okLabel = "Übernehmen") {
  const dlg = $("#confirm");
  $("#confirm-title").textContent = title;
  $("#confirm-text").textContent = text;
  $("#confirm-ok").textContent = okLabel;
  dlg.showModal();
  return new Promise((resolve) => {
    dlg.addEventListener("close", () => resolve(dlg.returnValue === "ok"), { once: true });
  });
}

async function guarded(btn, fn) {
  if (btn) btn.disabled = true;
  try { await fn(); } catch (e) { toast(e.message, true); } finally { if (btn) btn.disabled = false; }
}

/* ================================================================ Tabs */
let currentTab = "overview";
function showTab(name) {
  currentTab = name;
  $$(".tabs button").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.tab === name)));
  $$(".tab").forEach((s) => { s.hidden = s.id !== `tab-${name}`; });
  if (name === "settings") loadSettings();
  if (name === "params") loadCatalog();
  if (name === "events") loadEvents();
  if (name === "connection") { loadConfig(); loadSecurity(); }
  if (name === "overview") { loadHistory(); loadModules(); }
  if (name === "charging") { loadPlan(); loadTariff(); loadForecast(); }
  history.replaceState(null, "", `#${name}`);
}
$$(".tabs button").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));
document.addEventListener("click", (e) => {
  const a = e.target.closest("[data-goto]");
  if (a) { e.preventDefault(); showTab(a.dataset.goto); }
});

/* ================================================================ Zustand */
let state = null;

async function refreshState() {
  try {
    state = await api("GET", "api/state");
    renderState();
  } catch (e) {
    const c = $("#conn");
    c.className = "conn bad";
    $("#conn-text").textContent = "Programm nicht erreichbar";
  }
}

function renderState() {
  const s = state.status || {};
  const dev = state.device || {};
  const sim = String(dev.android_description || "").includes("SIM");

  // Verbindung
  const c = $("#conn");
  c.className = `conn ${state.connected ? "ok" : "bad"}${sim ? " sim" : ""}`;
  $("#conn-text").textContent = state.connected
    ? `${sim ? "SIMULATION · " : ""}${state.read_only ? "NUR LESEN · " : ""}aktualisiert ${fmtTime(state.status_at)}`
    : (state.last_error || (state.status_at ? "Getrennt" : "Verbinde …"));
  document.body.classList.toggle("read-only", !!state.read_only);
  $("#device-name").textContent = dev.android_description ? `RCT Power ${dev.android_description}` : "Kein Wechselrichter verbunden";

  renderBanner();

  // Batterie
  const soc = s["battery.soc"];
  const ring = $("#ring-fg");
  const circ = 2 * Math.PI * 52;
  ring.style.strokeDasharray = `${circ}`;
  ring.style.strokeDashoffset = `${isNum(soc) ? circ * (1 - Math.max(0, Math.min(1, soc))) : circ}`;
  // Beim Netzladen ist soc_min vorübergehend gesenkt – angezeigt wird die eigene Reserve
  const ctl = state.control || {};
  const savedMin = ctl.managed && ctl.saved ? ctl.saved["power_mng.soc_min"] : undefined;
  const socMin = isNum(savedMin) ? savedMin : s["power_mng.soc_min"];
  $("#soc-ring").classList.toggle("low", isNum(soc) && isNum(socMin) && soc <= socMin + 0.02);
  $("#soc-value").textContent = isNum(soc) ? `${Math.round(soc * 100)} %` : "–";
  renderCapacity(state.battery || {}, soc);
  const bp = s["g_sync.p_acc_lp"];
  $("#soc-ring").classList.toggle("charging", isNum(bp) && bp <= -20);
  $("#soc-ring").classList.toggle("discharging", isNum(bp) && bp >= 20);
  const bpEl = $("#bat-power");
  if (isNum(bp) && Math.abs(bp) >= 20) {
    bpEl.textContent = bp < 0 ? `Lädt mit ${fmtW(-bp)}` : `Entlädt mit ${fmtW(bp)}`;
    bpEl.className = `bat-power ${bp < 0 ? "charging" : "discharging"}`;
  } else {
    bpEl.textContent = isNum(bp) ? "Ruht" : "–";
    bpEl.className = "bat-power";
  }
  $("#bat-soh").textContent = fmtPct(s["battery.soh"]);
  $("#bat-temp").textContent = isNum(s["battery.temperature"]) ? `${nf1.format(s["battery.temperature"])} °C` : "–";
  $("#bat-volt").textContent = isNum(s["battery.voltage"]) ? `${nf1.format(s["battery.voltage"])} V` : "–";
  renderCycles(state.battery || {}, s["battery.cycles"]);
  $("#bat-limits").textContent = `${fmtPct(socMin)} / ${fmtPct(s["power_mng.soc_max"])}`;
  const curMin = s["power_mng.soc_min"];
  $("#bat-limits").title = isNum(savedMin) && isNum(curMin) && Math.abs(curMin - savedMin) > 0.002
    ? `Während des Netzladens vorübergehend ${fmtPct(curMin)} – der Wechselrichter lädt sonst unterhalb der Reserve nur mit der Erhaltungsladung`
    : "";
  const strat = s["power_mng.soc_strategy"];
  $("#bat-strategy").textContent = isNum(strat) ? (STRATEGY[strat] || strat) : "–";

  // Fluss
  const pvA = s["dc_conv.dc_conv_struct[0].p_dc_lp"], pvB = s["dc_conv.dc_conv_struct[1].p_dc_lp"];
  const pv = (isNum(pvA) ? pvA : 0) + (isNum(pvB) ? pvB : 0);
  $("#flow-pv").textContent = isNum(pvA) || isNum(pvB) ? fmtW(pv) : "–";
  $("#flow-pv-sub").textContent = isNum(pvA) && isNum(pvB) ? `A ${fmtW(pvA)} · B ${fmtW(pvB)}` : "";
  $("#flow-load").textContent = fmtW(s["g_sync.p_ac_load_sum_lp"]);
  const grid = s["g_sync.p_ac_grid_sum_lp"];
  $("#flow-grid-label").textContent = isNum(grid) ? (grid >= 0 ? "Netzbezug" : "Einspeisung") : "Netz";
  $("#flow-grid").textContent = isNum(grid) ? fmtW(Math.abs(grid)) : "–";
  const load = s["g_sync.p_ac_load_sum_lp"];
  $("#flow-load-sub").textContent = isNum(load) && isNum(grid) && load > 0
    ? `${Math.max(0, Math.min(100, Math.round((1 - Math.max(0, grid) / load) * 100)))} % selbst versorgt` : "";
  $("#flow-grid-sub").textContent = "";
  const rated = state.rated_w || 10000;
  const glow = (sel, w) => $(sel).style.setProperty("--intensity", isNum(w) ? Math.min(1, Math.abs(w) / rated).toFixed(2) : "0");
  glow(".flow-card.pv", pv); glow(".flow-card.house", load); glow(".flow-card.grid", grid); glow(".flow-card.inv", s["g_sync.p_ac_sum_lp"]);
  const inv = s["prim_sm.state"];
  $("#flow-inv").textContent = isNum(inv) ? (INV_STATE[inv] || `Zustand ${inv}`) : "–";
  $("#flow-inv-sub").textContent = isNum(s["g_sync.p_ac_sum_lp"]) ? `AC ${fmtW(s["g_sync.p_ac_sum_lp"])}` : "";

  // Fehler
  const faults = [0, 1, 2, 3].map((i) => s[`fault[${i}].flt`]).filter((v) => isNum(v) && v !== 0);
  $("#fault-card").hidden = faults.length === 0;
  if (faults.length) $("#fault-text").textContent = ` Bits: ${faults.map((v) => "0x" + v.toString(16).toUpperCase()).join(", ")} – Details in der RCT-App bzw. beim Installateur.`;

  // Heute / Gerät
  const d0 = s["energy.e_dc_day[0]"], d1 = s["energy.e_dc_day[1]"];
  $("#day-pv").textContent = isNum(d0) || isNum(d1) ? fmtWh((d0 || 0) + (d1 || 0)) : "–";
  $("#day-load").textContent = fmtWh(s["energy.e_load_day"]);
  $("#day-grid-in").textContent = fmtWh(s["energy.e_grid_load_day"]);
  $("#day-grid-out").textContent = fmtWh(s["energy.e_grid_feed_day"]);
  const tf = state.tariff || {}, fc = state.forecast || {};
  $("#day-price").textContent = !tf.source || tf.source === "none" ? "keine Preisquelle"
    : isNum(tf.current_ct) ? fmtCt(tf.current_ct) : (tf.error ? "Fehler beim Abruf" : "–");
  $("#day-forecast").textContent = !fc.enabled ? "aus"
    : isNum(fc.today_kwh) || isNum(fc.tomorrow_kwh) ? `${fmtKwh(fc.today_kwh)} / ${fmtKwh(fc.tomorrow_kwh)}` : (fc.error ? "Fehler beim Abruf" : "–");
  $("#dev-model").textContent = dev.android_description ? `RCT Power ${dev.android_description}` : "–";
  $("#dev-fw").textContent = dev.svnversion || "–";
  $("#dev-norm").textContent = dev.parameter_file || "–";
  $("#dev-sn").textContent = dev.inverter_sn || "–";
  $("#dev-temp").textContent = isNum(s["db.temp1"]) ? `${nf1.format(s["db.temp1"])} °C` : "–";
  $("#dev-switch").textContent = dev["rb485.available"] === true ? "vorhanden" : dev["rb485.available"] === false ? "nicht vorhanden" : "–";

  renderChargingStatus();
  if (currentTab === "charging") renderPlanMeta();
  if (currentTab === "settings") updateSettingValues();
}

// Kapazität kommt fertig vom Server (params.battery_capacity): Ah × Nennspannung der Module,
// damit der Wert nicht mit der Ladespannung mitwandert.
function renderCapacity(b, soc) {
  const cap = b.capacity_wh;
  const ca = b.estimated ? "ca. " : "";
  $("#soc-kwh").textContent = isNum(cap) && isNum(soc)
    ? `${ca}${nf1.format((soc * cap) / 1000)} von ${nf1.format(cap / 1000)} kWh` : "";
  const withSub = (main, sub) => `${esc(main)}${sub ? `<span class="sub">${esc(sub)}</span>` : ""}`;
  const capEl = $("#bat-cap");
  capEl.innerHTML = isNum(cap)
    ? withSub(`${ca}${fmtWh(cap)}`, [isNum(b.capacity_share) ? fmtPct(b.capacity_share) : "",
      isNum(b.capacity_ah) ? `${nf1.format(b.capacity_ah)} Ah` : ""].filter(Boolean).join(" · "))
    : "–";
  capEl.title = !isNum(cap) ? "" : [
    "Kapazität laut Batteriesteuerung × Nennspannung der Module",
    isNum(b.measured_ah) ? `Zuletzt gemessen: ${nf1.format(b.measured_ah)} Ah` : "",
    b.estimated ? "Geschätzt aus der aktuellen Spannung – keine Modulangaben" : "",
  ].filter(Boolean).join("\n");
  $("#bat-nominal").innerHTML = isNum(b.nominal_wh)
    ? withSub(fmtWh(b.nominal_wh), `${b.modules} ${b.modules === 1 ? "Modul" : "Module"}${isNum(b.nominal_ah) ? ` · ${nf0.format(b.nominal_ah)} Ah` : ""}`)
    : "–";
}

// battery.cycles bleibt bei RCT oft 0 – die Module zählen selbst.
function renderCycles(b, total) {
  const el = $("#bat-cycles");
  const per = b.module_cycles || [];
  const known = per.filter(isNum);
  if (known.length) {
    const lo = Math.min(...known), hi = Math.max(...known);
    el.textContent = lo === hi ? nf0.format(hi) : `${nf0.format(lo)} – ${nf0.format(hi)}`;
    el.title = per.map((c, i) => `Modul ${i + 1}: ${isNum(c) ? nf0.format(c) : "?"}`).join("\n");
  } else {
    el.textContent = isNum(total) ? nf0.format(total) : "–";
    el.title = "";
  }
}

/* ---------------------------------------------------------------- Batteriemodule */
let modulesLoading = false;
let modulesRetries = 0;
async function loadModules() {
  if (modulesLoading) return;
  modulesLoading = true;
  try {
    const d = await api("GET", "api/modules");
    renderModules(d);
    // Direkt nach dem Start kennt der Server die Module noch nicht – kurz danach erneut fragen.
    if (!(d.modules || []).length && modulesRetries++ < 6) setTimeout(loadModules, 5000);
  } catch (e) {
    $("#modules").innerHTML = `<div class="empty muted">${esc(e.message)}</div>`;
    $("#modules-meta").textContent = "";
  } finally {
    modulesLoading = false;
  }
}

const fmtV = (v, d = 3) => (isNum(v) ? `${v.toFixed(d).replace(".", ",")} V` : "–");
const fmtMv = (mv) => (isNum(mv) ? `${mv > 0 ? "+" : mv < 0 ? "−" : "±"}${nf0.format(Math.abs(mv))} mV` : "–");

function niceTicks(lo, hi, maxTicks = 6) {
  const step = [0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5].find((s) => (hi - lo) / s <= maxTicks) || 1;
  const out = [];
  for (let t = Math.ceil(lo / step) * step; t <= hi + 1e-9; t += step) out.push(+t.toFixed(4));
  return { ticks: out, digits: step < 0.01 ? 3 : 2 };
}

function renderModules(d) {
  const mods = d.modules || [];
  const box = $("#modules");
  if (!mods.length) {
    box.innerHTML = `<div class="empty muted">Der Wechselrichter meldet (noch) keine Batteriemodule.</div>`;
    $("#modules-meta").textContent = "";
    return;
  }
  const cur = d.current_a;
  $("#modules-meta").textContent = [
    isNum(cur) ? (Math.abs(cur) < 0.5 ? "gemessen in Ruhe" : `gemessen bei ${nf1.format(Math.abs(cur))} A ${cur > 0 ? "Entladung" : "Ladung"}`) : "",
    isNum(d.soc) ? `${Math.round(d.soc * 100)} %` : "",
    d.at ? fmtTime(d.at) : "",
  ].filter(Boolean).join(" · ");

  // Gemeinsame Achse für alle Module – nur so sind sie vergleichbar.
  let [lo, hi] = d.v_range || [3.2, 3.4];
  const span = Math.max(hi - lo, 0.03);
  const mid = (lo + hi) / 2;
  lo = mid - span / 2 - span * 0.08;
  hi = mid + span / 2 + span * 0.08;
  const x = (v) => `${(((v - lo) / (hi - lo)) * 100).toFixed(2)}%`;
  const avgs = mods.map((m) => m.v_avg).filter(isNum).sort((a, b) => a - b);
  const median = avgs.length ? (avgs.length % 2 ? avgs[(avgs.length - 1) / 2] : (avgs[avgs.length / 2 - 1] + avgs[avgs.length / 2]) / 2) : null;
  const { ticks, digits } = niceTicks(lo, hi, box.clientWidth < 500 ? 3 : 6);

  const rows = mods.map((m) => {
    const dots = m.cells.map((c, i) => isNum(c.v)
      ? `<span class="cell-dot" style="left:${x(c.v)}" title="Modul ${m.nr} · Zelle ${i + 1}: ${fmtV(c.v)}${isNum(c.t) ? ` · ${c.t} °C` : ""}"></span>` : "").join("");
    const flag = m.outlier ? `<span class="mod-flag">⚠ ${m.deviation_mv < 0 ? "weniger geladen" : "höher geladen"}</span>` : "";
    return `<div class="mod-row${m.outlier ? " outlier" : ""}">
      <div class="mod-name">Modul ${m.nr}${isNum(m.cycles) ? `<span class="sub">${nf0.format(m.cycles)} Zyklen</span>` : ""}</div>
      <div class="strip">${isNum(median) ? `<span class="strip-median" style="left:${x(median)}"></span>` : ""}${dots}</div>
      <div class="mod-val">${fmtV(m.v_avg)}<span class="sub">${fmtMv(m.deviation_mv)}</span>${flag}</div>
    </div>`;
  }).join("");
  const axis = `<div class="mod-row axis-row"><div></div><div class="strip-axis">${ticks
    .map((t) => `<span style="left:${x(t)}">${fmtV(t, digits)}</span>`).join("")}</div><div></div></div>`;

  const table = `<div class="table-wrap mod-table"><table class="params">
    <thead><tr><th>Modul</th><th class="num">Zyklen</th><th class="num">Zellen Ø</th><th class="num">Abweichung</th>
      <th class="num">Spanne im Modul</th><th class="num">Temperatur Ø / max</th><th class="num">Innenwiderstand Ø</th><th>Seriennummer</th></tr></thead>
    <tbody>${mods.map((m) => `<tr${m.outlier ? ' class="outlier"' : ""}>
      <td>Modul ${m.nr}</td><td class="num">${isNum(m.cycles) ? nf0.format(m.cycles) : "–"}</td>
      <td class="num">${fmtV(m.v_avg)}</td><td class="num">${fmtMv(m.deviation_mv)}</td>
      <td class="num">${isNum(m.spread_mv) ? `${nf0.format(m.spread_mv)} mV` : "–"}</td>
      <td class="num">${isNum(m.t_avg) ? `${nf1.format(m.t_avg)} / ${nf0.format(m.t_max)} °C` : "–"}</td>
      <td class="num">${isNum(m.r_avg) ? `${nf1.format(m.r_avg)} mΩ` : "–"}</td>
      <td class="mono">${esc(m.sn || "–")}</td></tr>`).join("")}</tbody></table></div>`;

  const ext = (e, unit) => {
    if (!e || !isNum(e.value)) return "–";
    const where = [e.cell ? `Zelle ${e.cell}` : "", e.date ? new Date(e.date).toLocaleDateString("de-DE") : ""].filter(Boolean).join(", ");
    return `${unit === "V" ? fmtV(e.value) : `${nf0.format(e.value)} °C`}${where ? ` <span class="muted">(${where})</span>` : ""}`;
  };
  const wasOpen = $(".mod-details", box)?.open ? " open" : "";
  const extremes = `<details class="mod-details"${wasOpen}><summary>Gespeicherte Extremwerte je Modul</summary>
    <div class="table-wrap"><table class="params"><thead><tr><th>Modul</th><th>Tiefste Zellspannung</th><th>Höchste Zellspannung</th>
      <th>Kälteste Zelle</th><th>Wärmste Zelle</th></tr></thead><tbody>${mods.map((m) => `<tr><td>Modul ${m.nr}</td>
      <td>${ext(m.stats?.u_min, "V")}</td><td>${ext(m.stats?.u_max, "V")}</td>
      <td>${ext(m.stats?.t_min, "C")}</td><td>${ext(m.stats?.t_max, "C")}</td></tr>`).join("")}</tbody></table></div></details>`;

  box.innerHTML = `<div class="mod-strips">${rows}${axis}</div>${table}${extremes}`;
}

function renderBanner() {
  const ctl = state.control;
  const b = $("#control-banner");
  const actions = $("#banner-actions");
  actions.innerHTML = "";
  if (!state.connected && !ctl.managed && !ctl.manual) { b.hidden = true; return; }
  b.hidden = false;
  let cls = "", icon = "⚙", title = "Automatik des Wechselrichters";
  if (ctl.desired === "charge") {
    cls = "charge"; icon = "⚡"; title = `Lädt aus dem Netz mit ${fmtW(ctl.power_w)}`;
  } else if (ctl.desired === "hold") {
    cls = "hold"; icon = "⏸"; title = "Batterie gehalten (keine Entladung)";
  } else if (ctl.manual && ctl.manual.mode === "normal") {
    title = "Zeitpläne pausiert";
  }
  b.className = `banner ${cls}`;
  $("#banner-icon").textContent = icon;
  $("#banner-title").textContent = title;
  // Läuft ein Fenster, das gerade bewusst nicht lädt (günstigere Preise, PV-Prognose …), zählt dessen Begründung.
  const windowActive = (state.schedules || []).some((x) => x.active) && state.automation_enabled;
  let reason = ctl.desired === "normal" && !ctl.manual && !(windowActive && ctl.reason && ctl.reason.startsWith("„"))
    ? nextWindowText() : ctl.reason;
  if (ctl.managed && ctl.desired === "normal") reason = "Originalwerte werden wiederhergestellt …";
  // Inbetriebnahme oder Kalibrierung über die RCT-App: dann hält sich RCT Control komplett raus.
  if (state.battery_service && !ctl.managed) {
    b.className = "banner service";
    $("#banner-icon").textContent = "🔧";
    $("#banner-title").textContent = "Batterie wird kalibriert – RCT Control greift nicht ein";
    reason = state.battery_service + (windowActive ? ". Das laufende Ladefenster wird ausgesetzt." : ".");
  }
  $("#banner-reason").textContent = reason || "";

  if (ctl.manual) {
    const stop = document.createElement("button");
    stop.className = "btn small";
    stop.textContent = ctl.manual.mode === "normal" ? "Pause beenden" : "Manuelle Steuerung beenden";
    stop.onclick = () => guarded(stop, async () => { await api("DELETE", "api/manual"); await refreshState(); toast("Manuelle Steuerung beendet"); });
    actions.append(stop);
  }
  if (!ctl.manual && ctl.desired !== "normal") {
    const pause = document.createElement("button");
    pause.className = "btn small";
    pause.textContent = "Dieses Fenster überspringen";
    pause.onclick = () => guarded(pause, async () => {
      await api("POST", "api/manual", { mode: "normal" });
      await refreshState();
      toast("Zeitplan bis Fensterende pausiert");
    });
    actions.append(pause);
  }
}

function nextWindowText() {
  if (!state.automation_enabled) return "Zeitpläne sind ausgeschaltet.";
  const next = (state.schedules || []).filter((s) => s.enabled && s.next_start)
    .sort((a, b) => a.next_start.localeCompare(b.next_start))[0];
  if (!next) return "Kein Netzladen geplant.";
  return next.action === "hold"
    ? `Nächste Entladesperre: „${next.name}“ ${fmtWhen(next.next_start)} bis ${fmtTime(next.next_end)}`
    : `Nächstes Netzladen: „${next.name}“ ${fmtWhen(next.next_start)} bis ${next.target_soc} %`;
}

/* ================================================================ Verlauf (zoombar) */
const seriesOn = { pv: true, load: true, grid: true, bat: false };
const HIST_SERIES = [
  { key: "soc", panel: 0, color: "--bat", area: true },
  { key: "pv", panel: 1, color: "--pv" },
  { key: "load", panel: 1, color: "--load", width: 1.8 },
  { key: "grid", panel: 1, color: "--grid", dash: "5 4", width: 1.6 },
  { key: "bat", panel: 1, color: "--bat", width: 1.6, visible: false },
];
let rangeHours = 24;
const histChart = TimeChart.create($("#chart"), {
  height: 320, defaultSpan: 24 * 3600, gapSec: 600,
  emptyText: "Verlauf wird ab jetzt minütlich aufgezeichnet.",
  bounds: (d) => { const now = Date.now() / 1000; return [Math.min(now - 3600, d.length ? d[0].t : now), now]; },
  panels: [
    { label: "Ladezustand", weight: 1, min: 0, max: 100, tickStep: 50, fmt: (v) => `${v} %` },
    { label: "Leistung", weight: 2.4, ticks: 4, minRange: 1000, fmt: (v) => (v === 0 ? "0" : `${nfKw.format(v / 1000)} kW`) },
  ],
  series: HIST_SERIES,
  now: () => Date.now() / 1000,
  onView: (v, isDef) => updateRangeLabel(v, isDef),
  ariaLabel: (v) => `Verlauf von ${fmtWhen(new Date(v[0] * 1000).toISOString())} bis ${fmtWhen(new Date(v[1] * 1000).toISOString())}`,
  tooltip: (p) => {
    const d = new Date(p.t * 1000);
    let h = `<div class="tt">${TimeChart.dayLabel(d)} ${TimeChart.hm(d)} Uhr</div>`;
    if (isNum(p.soc)) h += tipRow("--bat", "Ladezustand", `${nf0.format(p.soc)} %`, "box");
    if (seriesOn.pv && isNum(p.pv)) h += tipRow("--pv", "PV", fmtW(p.pv));
    if (seriesOn.load && isNum(p.load)) h += tipRow("--load", "Haus", fmtW(p.load));
    if (seriesOn.grid && isNum(p.grid)) h += tipRow("--grid", p.grid >= 0 ? "Netzbezug" : "Einspeisung", fmtW(Math.abs(p.grid)), "dash");
    if (seriesOn.bat && isNum(p.bat)) {
      h += tipRow("--bat", Math.abs(p.bat) < 20 ? "Batterie ruht" : p.bat > 0 ? "Batterie entlädt" : "Batterie lädt", fmtW(Math.abs(p.bat)));
    }
    return h;
  },
});

function tipRow(color, label, value, cls = "") {
  return `<div class="tr ${cls}" style="--c:var(${color})"><i></i><span>${esc(label)}</span><b>${esc(value)}</b></div>`;
}

function updateRangeLabel(v, isDef) {
  const span = v[1] - v[0];
  const fmtSpan = span >= 86400 * 1.5 ? `${nf1.format(span / 86400)} Tage` : span >= 5400 ? `${nf1.format(span / 3600)} h` : `${nf0.format(span / 60)} min`;
  $("#chart-range-label").textContent = isDef ? "" : `· Ausschnitt ${fmtSpan}`;
  $$("#chart-range button").forEach((b) => b.setAttribute("aria-pressed", String(isDef && Number(b.dataset.hours) === rangeHours)));
}

$$("#chart-range button").forEach((b) => b.addEventListener("click", () => {
  rangeHours = Number(b.dataset.hours);
  histChart.reset(rangeHours * 3600);
}));
$$("#chart-legend button").forEach((b) => b.addEventListener("click", () => {
  const k = b.dataset.series;
  seriesOn[k] = !seriesOn[k];
  b.setAttribute("aria-pressed", String(seriesOn[k]));
  HIST_SERIES.find((x) => x.key === k).visible = seriesOn[k];
  histChart.render();
}));

let historyLoadedAt = 0;
async function loadHistory(force = false) {
  if (!force && Date.now() - historyLoadedAt < 55000) return;
  historyLoadedAt = Date.now();
  try { histChart.setData(await api("GET", "api/history?hours=168")); } catch { /* egal */ }
}

/* ================================================================ Netzladen */
let schedules = [];
let schedulesDirty = false;

let lastSchedKey = "";
function renderChargingStatus() {
  $("#auto-enabled").checked = !!state.automation_enabled;
  const mp = $("#max-power");
  if (document.activeElement !== mp && !mp.dataset.touched) mp.value = state.max_charge_power_w;
  mp.max = state.rated_w || 30000;
  $("#m-power").max = Math.min(state.max_charge_power_w, state.rated_w || 30000);
  $("#max-power-hint").textContent = state.rated_w ? `Nennleistung des Wechselrichters: ${fmtW(state.rated_w)}` : "";
  const key = JSON.stringify(state.schedules || []) + (state.tariff || {}).source + (state.forecast || {}).enabled;
  if (!schedulesDirty && key !== lastSchedKey) {
    lastSchedKey = key;
    schedules = (state.schedules || []).map((s) => ({ ...s }));
    renderSchedules();
  } else if (schedulesDirty) {
    // nur Anzeige "nächstes Fenster" aktualisieren
    $$(".sched").forEach((el) => {
      const srv = (state.schedules || []).find((s) => s.id === el.dataset.id);
      el.classList.toggle("active", !!(srv && srv.active));
    });
  }
}

const STRATEGY_HINT = {
  immediate: () => "Lädt zu Fensterbeginn los, bis das Ziel erreicht ist.",
  deadline: (s) => `Startet so spät wie möglich, damit das Ziel um ${s.end} Uhr erreicht ist (mit Reserve).`,
  cheapest: () => "Lädt in den günstigsten Viertel-/Stunden des Fensters, die für das Ziel nötig sind.",
};
const todayIso = (offset = 0) => {
  const d = new Date(); d.setDate(d.getDate() + offset);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
};

function renderSchedules() {
  const box = $("#schedules");
  box.innerHTML = "";
  if (!schedules.length) {
    box.innerHTML = '<p class="muted">Noch kein Zeitplan. Lege einen an, z. B. nachts zu den günstigsten Stunden.</p>';
  }
  const tpl = $("#tpl-schedule");
  schedules.forEach((s, idx) => {
    const el = tpl.content.firstElementChild.cloneNode(true);
    el.dataset.id = s.id || "";
    const sync = () => {
      const hold = s.action === "hold", once = !!s.date;
      el.classList.toggle("off", !s.enabled);
      el.classList.toggle("active", !!s.active);
      el.classList.toggle("hold-action", hold);
      $$(".charge-only", el).forEach((x) => { x.hidden = hold; });
      $$(".cheapest-only", el).forEach((x) => { x.hidden = s.strategy !== "cheapest"; });
      $(".days", el).hidden = once;
      $(".once-row", el).hidden = !once;
      $$('[data-seg="action"] button', el).forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.v === s.action)));
      $$('[data-seg="repeat"] button', el).forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.v === (once ? "once" : "weekly"))));
      const tariff = state && state.tariff ? state.tariff.source : "none";
      let hint = (STRATEGY_HINT[s.strategy] || STRATEGY_HINT.immediate)(s);
      if (s.strategy === "cheapest" && (!tariff || tariff === "none")) hint += " ⚠ Keine Preisquelle eingestellt – dann wird wie „Fertig bis Fensterende“ geladen.";
      if (isNum(s.pv_skip_kwh) && state && state.forecast && !state.forecast.enabled) hint += " ⚠ PV-Prognose ist aus – die PV-Schwelle wirkt erst, wenn sie eingeschaltet ist.";
      $(".sched-strategy-hint", el).textContent = hint;
    };
    $$("[data-f]", el).forEach((inp) => {
      const f = inp.dataset.f;
      if (inp.type === "checkbox") inp.checked = !!s[f];
      else inp.value = s[f] === null || s[f] === undefined ? "" : s[f];
      inp.addEventListener(inp.type === "checkbox" || inp.tagName === "SELECT" ? "change" : "input", () => {
        if (inp.type === "checkbox") s[f] = inp.checked;
        else if (inp.type === "number") s[f] = inp.value === "" ? null : Number(inp.value);
        else s[f] = inp.value || (f === "date" ? null : "");
        if (f === "date" && !s.date) s.date = todayIso(1);
        sync();
        markDirty();
      });
    });
    $$('[data-seg="action"] button', el).forEach((b) => b.addEventListener("click", () => {
      if (s.action === b.dataset.v) return;
      const defaultName = s.action === "hold" ? "Entladesperre" : "Netzladen";
      s.action = b.dataset.v;
      if (!s.name || s.name === defaultName) { s.name = s.action === "hold" ? "Entladesperre" : "Netzladen"; $(".sched-name", el).value = s.name; }
      sync(); markDirty();
    }));
    $$('[data-seg="repeat"] button', el).forEach((b) => b.addEventListener("click", () => {
      if (b.dataset.v === "once") s.date = s.date || todayIso(1);
      else { s.date = null; if (!s.days.length) s.days = [0, 1, 2, 3, 4, 5, 6]; }
      $('[data-f="date"]', el).value = s.date || "";
      renderDays(); sync(); markDirty();
    }));
    const days = $(".days", el);
    const renderDays = () => {
      days.innerHTML = "";
      DAYS.forEach((dn, i) => {
        const btn = document.createElement("button");
        btn.type = "button"; btn.className = "day"; btn.textContent = dn;
        btn.setAttribute("aria-pressed", String(s.days.includes(i)));
        btn.onclick = () => {
          s.days = s.days.includes(i) ? s.days.filter((d) => d !== i) : [...s.days, i].sort();
          btn.setAttribute("aria-pressed", String(s.days.includes(i)));
          markDirty();
        };
        days.append(btn);
      });
    };
    renderDays();
    $(".sched-next", el).textContent = s.active ? "läuft gerade" : s.enabled && s.next_start ? `nächstes: ${fmtWhen(s.next_start)}` : (s.date && !s.next_start ? "vorbei" : "");
    $('[data-act="delete"]', el).onclick = () => { schedules.splice(idx, 1); markDirty(); renderSchedules(); };
    sync();
    box.append(el);
  });
}

function markDirty() {
  schedulesDirty = true;
  $("#sched-save").disabled = false;
  $("#sched-dirty").textContent = "Ungespeicherte Änderungen";
}

$("#sched-add").onclick = () => {
  schedules.push({ name: "Netzladen", enabled: true, action: "charge", days: [0, 1, 2, 3, 4, 5, 6], date: null, start: "22:00", end: "06:00",
                   target_soc: 80, power_w: Math.min(3000, state ? state.max_charge_power_w : 3000), hold_after_target: true,
                   strategy: state && state.tariff && state.tariff.source !== "none" ? "cheapest" : "deadline",
                   max_price_ct: null, pv_skip_kwh: null });
  markDirty();
  renderSchedules();
};
$("#sched-add-hold").onclick = () => {
  schedules.push({ name: "Entladesperre", enabled: true, action: "hold", days: [0, 1, 2, 3, 4], date: null, start: "17:00", end: "21:00",
                   target_soc: 80, power_w: 3000, hold_after_target: true, strategy: "immediate", max_price_ct: null, pv_skip_kwh: null });
  markDirty();
  renderSchedules();
};

$("#sched-save").onclick = async (e) => {
  const btn = e.target;
  btn.disabled = true;
  try {
    for (const s of schedules) {
      if (!s.date && !s.days.length) throw new Error(`„${s.name}“: mindestens einen Wochentag wählen`);
      if (s.start === s.end) throw new Error(`„${s.name}“: Start und Ende sind gleich`);
    }
    const payload = schedules.map(({ active, next_start, next_end, ...rest }) => rest);
    await api("PUT", "api/schedules", payload);
    schedulesDirty = false;
    lastSchedKey = "";
    $("#sched-dirty").textContent = "";
    await refreshState();
    loadPlan(true);
    toast("Zeitpläne gespeichert");
  } catch (err) {
    btn.disabled = false;   // Änderungen sind noch nicht gespeichert
    toast(err.message, true);
  }
};

/* ---------------------------------------------------------------- Ladeplan & Strompreis */
let plan = null;
let planLoadedAt = 0;
const priceChart = TimeChart.create($("#price-chart"), {
  height: 210, padB: 24, gapSec: 3600, defaultSpan: 36 * 3600,
  emptyText: "Keine Strompreise – unten bei „Strompreis“ Tibber oder den Börsenpreis einstellen.",
  bounds: (d) => (d.length ? [d[0].t, d[d.length - 1].t1] : [0, 1]),
  defaultStart: (d, b0) => Math.max(b0, Date.now() / 1000 - 3 * 3600),
  defaultEnd: (d, b1) => b1,
  panels: [{ weight: 1, ticks: 4, zero: true, fmt: (v) => `${nf0.format(v)} ct` }],
  series: [{ key: "ct", panel: 0, color: "--price", step: true, width: 2 }],
  bands: () => planBands(),
  now: () => Date.now() / 1000,
  ariaLabel: () => "Strompreis und geplante Ladezeiten",
  tooltip: (p, t) => {
    const a = new Date(p.t * 1000), b = new Date(p.t1 * 1000);
    let h = `<div class="tt">${TimeChart.dayLabel(a)} ${TimeChart.hm(a)}–${TimeChart.hm(b)}</div>`;
    h += tipRow("--price", "Strompreis", fmtCt(p.ct));
    const hits = (plan ? plan.items : []).filter((it) => it.enabled && it.blocks.some((bl) => t >= Date.parse(bl.start) / 1000 && t < Date.parse(bl.end) / 1000));
    for (const it of hits) {
      const bl = it.blocks.find((x) => t >= Date.parse(x.start) / 1000 && t < Date.parse(x.end) / 1000);
      h += tipRow(bl.kind === "hold" ? "--warn" : "--accent", bl.kind === "hold" ? "Entladesperre" : "Laden geplant", it.name, "box");
    }
    return h;
  },
});
priceChart.reset();

function planBands() {
  if (!plan) return [];
  const out = [];
  for (const it of plan.items) {
    if (!it.enabled) continue;
    for (const b of it.blocks) {
      out.push({ t0: Date.parse(b.start) / 1000, t1: Date.parse(b.end) / 1000, cls: b.kind === "hold" ? "band-hold" : "band-charge" });
    }
  }
  return out;
}

async function loadPlan(force = false) {
  if (!force && Date.now() - planLoadedAt < 30000 && plan) return;
  planLoadedAt = Date.now();
  try {
    plan = await api("GET", "api/plan");
  } catch { return; }
  priceChart.setData(plan.prices.map((p) => ({ t: Date.parse(p.start) / 1000, t1: Date.parse(p.end) / 1000, ct: p.ct })));
  renderPlanMeta();
  renderWeek();
}

function renderPlanMeta() {
  const tf = (state && state.tariff) || {}, fc = (state && state.forecast) || {};
  const src = { tibber: "Tibber", "energy-charts": "Börsenpreis (Energy-Charts)" }[tf.source];
  const parts = [];
  parts.push(src ? `Preise: <b>${esc(src)}</b>${tf.updated ? ` · ${esc(fmtWhen(tf.updated))}` : ""}` : "Preise: <b>aus</b>");
  if (isNum(tf.current_ct)) parts.push(`jetzt <b>${esc(fmtCt(tf.current_ct))}</b>`);
  if (tf.error) parts.push(`<span class="err">⚠ ${esc(tf.error)}</span>`);
  parts.push(fc.enabled ? `PV-Prognose: <b>${esc(fmtKwh(fc.today_kwh))}</b> heute, <b>${esc(fmtKwh(fc.tomorrow_kwh))}</b> morgen` : "PV-Prognose: <b>aus</b>");
  if (fc.enabled && fc.error) parts.push(`<span class="err">⚠ ${esc(fc.error)}</span>`);
  $("#plan-meta").innerHTML = parts.map((x) => `<span>${x}</span>`).join("");
}

function renderWeek() {
  const box = $("#week-plan");
  if (!plan) { box.innerHTML = ""; return; }
  const now = new Date();
  const day0 = new Date(now); day0.setHours(0, 0, 0, 0);
  const prices = plan.prices.map((p) => ({ a: Date.parse(p.start), b: Date.parse(p.end), ct: p.ct }));
  const cts = prices.map((p) => p.ct);
  const lo = Math.min(...cts), hi = Math.max(...cts);
  const pct = (a, d0) => ((a - d0) / 864e5) * 100;
  let html = "";
  for (let i = 0; i < 7; i++) {
    const d0 = new Date(day0); d0.setDate(day0.getDate() + i);
    const t0 = d0.getTime(), t1 = new Date(d0).setDate(d0.getDate() + 1);
    const iso = `${d0.getFullYear()}-${String(d0.getMonth() + 1).padStart(2, "0")}-${String(d0.getDate()).padStart(2, "0")}`;
    let track = "";
    for (let h = 3; h < 24; h += 3) track += `<span class="hr" style="left:${(h / 24) * 100}%${h % 6 ? ";opacity:.45" : ""}"></span>`;
    for (const p of prices) {
      if (p.b <= t0 || p.a >= t1) continue;
      const a = Math.max(p.a, t0), b = Math.min(p.b, t1);
      const k = hi > lo ? (p.ct - lo) / (hi - lo) : 0.5;
      track += `<span class="price-cell" style="left:${pct(a, t0)}%;width:${pct(b, t0) - pct(a, t0)}%;background:color-mix(in srgb, var(--price) ${Math.round(12 + k * 78)}%, transparent)"></span>`;
    }
    for (const it of plan.items) {
      const ws = Date.parse(it.start), we = Date.parse(it.end);
      if (we <= t0 || ws >= t1) continue;
      const a = Math.max(ws, t0), b = Math.min(we, t1);
      const when = `${TimeChart.hm(new Date(ws))}–${TimeChart.hm(new Date(we))}`;
      const tip = `${it.name} · ${when}${it.action === "charge" ? ` · Ziel ${it.target_soc} %` : ""}${it.note ? ` · ${it.note}` : ""}${it.enabled ? "" : " · ausgeschaltet"}`;
      if (it.action !== "hold") {
        track += `<span class="blk window${it.enabled ? "" : " off"}${it.note.startsWith("entfällt") ? " skip" : ""}" style="left:${pct(a, t0)}%;width:${pct(b, t0) - pct(a, t0)}%" title="${esc(tip)}"></span>`;
      }
      for (const bl of it.blocks) {
        const ba = Math.max(Date.parse(bl.start), t0), bb = Math.min(Date.parse(bl.end), t1);
        if (bb <= ba) continue;
        const btip = bl.kind === "hold" ? `Entladesperre „${it.name}“ · ${TimeChart.hm(new Date(Date.parse(bl.start)))}–${TimeChart.hm(new Date(Date.parse(bl.end)))}`
          : `Laden „${it.name}“ · ${TimeChart.hm(new Date(Date.parse(bl.start)))}–${TimeChart.hm(new Date(Date.parse(bl.end)))}${isNum(bl.ct) ? ` · ${fmtCt(bl.ct)}` : ""}`;
        track += `<span class="blk ${bl.kind}${it.enabled ? "" : " off"}" style="left:${pct(ba, t0)}%;width:${Math.max(0.4, pct(bb, t0) - pct(ba, t0))}%" title="${esc(btip)}"></span>`;
      }
    }
    if (i === 0) track += `<span class="now" style="left:${pct(now.getTime(), t0)}%" title="Jetzt"></span>`;
    const pv = plan.pv_kwh ? plan.pv_kwh[iso] : undefined;
    html += `<div class="week-day${i === 0 ? " today" : ""}">${i === 0 ? "Heute" : i === 1 ? "Morgen" : TimeChart.dayLabel(d0).split(" ")[0]}<span>${TimeChart.dayLabel(d0).split(" ")[1]}</span></div>
      <div class="week-track">${track}</div>
      <div class="week-pv">${isNum(pv) ? `<b>${nf1.format(pv)}</b> kWh` : ""}</div>`;
  }
  html += `<div></div><div class="week-axis">${[0, 6, 12, 18, 24].map((h) => `<span style="left:${(h / 24) * 100}%">${String(h).padStart(2, "0")}:00</span>`).join("")}</div><div class="week-pv">PV</div>`;
  box.innerHTML = `<div class="week">${html}</div>`;

  const notes = [];
  const seen = new Set();
  for (const it of plan.items) {
    if (!it.enabled || !it.note || Date.parse(it.end) < Date.now()) continue;
    const key = `${it.id}|${it.note}`;
    if (seen.has(key)) continue;
    seen.add(key);
    notes.push(`<li><b>${esc(it.name)}</b> ${esc(fmtWhen(it.start))}: ${esc(it.note)}</li>`);
  }
  $("#week-notes").innerHTML = notes.slice(0, 6).join("");
}

$("#plan-refresh").onclick = (e) => guarded(e.target, async () => {
  const r = await api("POST", "api/extras/refresh");
  await refreshState();
  await loadPlan(true);
  const errs = [r.tariff && r.tariff.error, r.forecast && r.forecast.error].filter(Boolean);
  toast(errs.length ? errs.join(" · ") : "Preise und Prognose aktualisiert", errs.length > 0);
});

/* ---------------------------------------------------------------- Strompreis-Quelle */
let tariffSource = "none";
function showTariffSource(v) {
  tariffSource = v;
  $$("#tariff-source button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.v === v)));
  $("#tariff-tibber").hidden = v !== "tibber";
  $("#tariff-ec").hidden = v !== "energy-charts";
}
$$("#tariff-source button").forEach((b) => b.addEventListener("click", () => showTariffSource(b.dataset.v)));

function statusLine(el, info, okText) {
  el.className = `status-line${info.error ? " err" : info.updated ? " ok" : ""}`;
  el.textContent = info.error ? info.error : info.updated ? `${okText} · ${fmtWhen(info.updated)}` : "Noch nicht abgerufen";
}

async function loadTariff() {
  try {
    const t = await api("GET", "api/tariff");
    showTariffSource(t.source);
    $("#ec-zone").value = t.bidding_zone;
    $("#ec-vat").value = t.vat_pct;
    $("#ec-surcharge").value = t.surcharge_ct;
    $("#tibber-token").value = "";
    $("#tibber-token").placeholder = t.has_token ? "•••••••• (gespeichert – leer lassen zum Behalten)" : "Token einfügen";
    $("#tibber-has-token").textContent = t.has_token ? "Ein Token ist gespeichert." : "";
    $("#tariff-status").hidden = t.source === "none";
    statusLine($("#tariff-status"), t, "Preise abgerufen");
  } catch (e) { toast(e.message, true); }
}

$("#tariff-save").onclick = (e) => guarded(e.target, async () => {
  const body = { source: tariffSource, bidding_zone: $("#ec-zone").value, vat_pct: Number($("#ec-vat").value || 0),
                 surcharge_ct: Number($("#ec-surcharge").value || 0) };
  const tok = $("#tibber-token").value.trim();
  if (tok) body.tibber_token = tok;
  if (tariffSource === "tibber" && !tok && !$("#tibber-has-token").textContent) throw new Error("Bitte den Tibber-Token eintragen");
  await api("PUT", "api/tariff", body);
  toast("Strompreis-Quelle gespeichert – Preise werden abgerufen …");
  await api("POST", "api/extras/refresh");
  await Promise.all([loadTariff(), refreshState()]);
  await loadPlan(true);
  if (state.tariff && state.tariff.error) toast(state.tariff.error, true);
});

/* ---------------------------------------------------------------- PV-Prognose */
let planes = [];
function renderPlanes() {
  const box = $("#fc-planes");
  box.innerHTML = "";
  planes.forEach((pl, i) => {
    const row = document.createElement("div");
    row.className = "plane";
    row.innerHTML = `
      <label>Leistung <span class="input-unit"><input type="number" class="narrow" data-k="kwp" min="0.1" max="1000" step="0.1"><span>kWp</span></span></label>
      <label>Neigung <span class="input-unit"><input type="number" class="narrow" data-k="tilt" min="0" max="90" step="1"><span>°</span></span></label>
      <label>Ausrichtung <span class="input-unit"><input type="number" class="narrow" data-k="azimuth" min="-180" max="180" step="5"><span>°</span></span></label>
      <button class="icon-btn" type="button" title="Dachfläche entfernen" aria-label="Dachfläche entfernen">✕</button>`;
    $$("input", row).forEach((inp) => {
      inp.value = pl[inp.dataset.k];
      inp.addEventListener("input", () => { pl[inp.dataset.k] = Number(inp.value); });
    });
    $("button", row).onclick = () => { planes.splice(i, 1); renderPlanes(); };
    box.append(row);
  });
  $("#fc-add-plane").disabled = planes.length >= 4;
}

async function loadForecast() {
  try {
    const f = await api("GET", "api/forecast");
    $("#fc-enabled").checked = f.enabled;
    $("#fc-lat").value = f.latitude ?? "";
    $("#fc-lon").value = f.longitude ?? "";
    planes = (f.planes || []).map((p) => ({ ...p }));
    if (!planes.length) planes = [{ kwp: 10, tilt: 30, azimuth: 0 }];
    renderPlanes();
    $("#fc-status").hidden = !f.enabled;
    statusLine($("#fc-status"), f, "Prognose abgerufen");
  } catch (e) { toast(e.message, true); }
}

$("#fc-add-plane").onclick = () => { planes.push({ kwp: 5, tilt: 30, azimuth: 0 }); renderPlanes(); };
$("#fc-locate").onclick = (e) => {
  if (!navigator.geolocation) { toast("Der Browser kann den Standort nicht ermitteln", true); return; }
  e.target.disabled = true;
  navigator.geolocation.getCurrentPosition((pos) => {
    $("#fc-lat").value = pos.coords.latitude.toFixed(2);
    $("#fc-lon").value = pos.coords.longitude.toFixed(2);
    e.target.disabled = false;
  }, (err) => { toast(`Standort nicht verfügbar: ${err.message}`, true); e.target.disabled = false; }, { timeout: 10000 });
};
$("#fc-save").onclick = (e) => guarded(e.target, async () => {
  const lat = $("#fc-lat").value, lon = $("#fc-lon").value;
  const enabled = $("#fc-enabled").checked;
  if (enabled && (lat === "" || lon === "" || !planes.length)) throw new Error("Für die Prognose Standort und mindestens eine Dachfläche angeben");
  await api("PUT", "api/forecast", { enabled, latitude: lat === "" ? null : Number(lat), longitude: lon === "" ? null : Number(lon), planes });
  toast(enabled ? "PV-Prognose gespeichert – wird abgerufen …" : "PV-Prognose ausgeschaltet");
  if (enabled) await api("POST", "api/extras/refresh");
  await Promise.all([loadForecast(), refreshState()]);
  await loadPlan(true);
});

/* ---------------------------------------------------------------- Anmeldung & Sicherheit */
let authStatus = null;
async function loadAuthStatus() {
  try { authStatus = await api("GET", "api/auth/status"); } catch { authStatus = null; }
  // Als Home-Assistant-App meldet Home Assistant an; die Gerätesuche sähe nur das interne App-Netz
  const ingress = Boolean(authStatus && authStatus.ingress);
  $("#logout").hidden = ingress || !(authStatus && authStatus.enabled);
  $("#security-card").hidden = ingress;
  $("#cfg-discover").hidden = ingress;
  $("#ha-hint").hidden = !ingress;
  return authStatus;
}

async function loadSecurity() {
  const a = await loadAuthStatus();
  if (!a || a.ingress) return;
  $("#pw-title").textContent = a.enabled ? "Passwort ändern" : "Passwort festlegen";
  $("#pw-current-wrap").hidden = !a.enabled;
  $("#sec-status").textContent = a.enabled
    ? "Die Oberfläche ist mit Passwort geschützt. Sitzungen laufen nach 12 Stunden ab, mit „angemeldet bleiben“ nach 30 Tagen."
    : "Ohne Passwort – das ist nur erlaubt, solange die Oberfläche ausschließlich auf diesem Rechner (127.0.0.1) erreichbar ist.";
  const can = a.passkeys_possible && Passkey.supported();
  $("#pk-hint").innerHTML = can
    ? "Mit einem Passkey meldest du dich per Fingerabdruck, Gesichtserkennung oder Geräte-PIN an – ohne Passwort."
    : "Passkeys verlangen von den Browsern eine sichere Verbindung (HTTPS) mit einem Hostnamen, z. B. <code>https://rct.deine-domain.de</code> " +
      "über einen Reverse Proxy – per IP-Adresse im Heimnetz geht es technisch nicht. Bis dahin funktioniert die Anmeldung mit Passwort.";
  $("#pk-add-row").hidden = !can || !a.enabled;
  if (can && !a.enabled) $("#pk-hint").innerHTML += " Lege dafür zuerst ein Passwort fest.";
  try {
    const list = await api("GET", "api/auth/passkeys");
    $("#pk-list").innerHTML = list.length ? list.map((p) => `<li><span class="pk-name">🔑 ${esc(p.name)}</span>
      <span class="pk-meta">angelegt ${esc(fmtWhen(new Date(p.created * 1000).toISOString()))}${p.last_used ? ` · zuletzt ${esc(fmtWhen(new Date(p.last_used * 1000).toISOString()))}` : ""}</span>
      <button class="icon-btn" data-pk="${esc(p.id)}" title="Passkey löschen" aria-label="Passkey löschen">✕</button></li>`).join("")
      : (can ? '<li class="muted small">Noch kein Passkey angelegt.</li>' : "");
    $$("#pk-list [data-pk]").forEach((b) => b.addEventListener("click", () => guarded(b, async () => {
      if (!(await confirmDialog("Passkey löschen?", "Mit diesem Passkey kann man sich danach nicht mehr anmelden.", "Löschen"))) return;
      await api("DELETE", `api/auth/passkeys/${encodeURIComponent(b.dataset.pk)}`);
      await loadSecurity();
      toast("Passkey gelöscht");
    })));
  } catch { /* egal */ }
}

$("#pw-form").addEventListener("submit", (e) => {
  e.preventDefault();
  guarded($("#pw-save"), async () => {
    const nw = $("#pw-new").value, rep = $("#pw-repeat").value;
    if (nw !== rep) throw new Error("Die neuen Passwörter stimmen nicht überein");
    if (nw.length < 8) throw new Error("Mindestens 8 Zeichen");
    const r = await api("POST", "api/auth/password", { current: $("#pw-current").value, new: nw });
    ["#pw-current", "#pw-new", "#pw-repeat"].forEach((s) => { $(s).value = ""; });
    await loadSecurity();
    toast(r.first ? "Passwort festgelegt – die Oberfläche ist jetzt geschützt" : "Passwort geändert, andere Geräte abgemeldet");
  });
});

$("#pk-add").onclick = (e) => guarded(e.target, async () => {
  await Passkey.register($("#pk-name").value.trim() || "Passkey");
  $("#pk-name").value = "";
  await loadSecurity();
  toast("Passkey angelegt");
});

$("#logout").onclick = (e) => guarded(e.target, async () => {
  await api("POST", "api/auth/logout");
  location.replace("login");
});

$("#auto-enabled").onchange = (e) => guarded(null, async () => {
  await api("PUT", "api/automation", { automation_enabled: e.target.checked });
  await refreshState();
  toast(e.target.checked ? "Zeitpläne eingeschaltet" : "Zeitpläne ausgeschaltet");
});

$("#max-power").addEventListener("input", (e) => { e.target.dataset.touched = "1"; });
$("#max-power-save").onclick = (e) => guarded(e.target, async () => {
  const v = Number($("#max-power").value);
  await api("PUT", "api/automation", { max_charge_power_w: v });
  delete $("#max-power").dataset.touched;
  await refreshState();
  toast(`Maximale Ladeleistung: ${fmtW(v)}`);
});

function untilFrom(checkboxSel, timeSel) {
  if (!$(checkboxSel).checked) return null;
  const [h, m] = $(timeSel).value.split(":").map(Number);
  const d = new Date();
  d.setHours(h, m, 0, 0);
  if (d <= new Date()) d.setDate(d.getDate() + 1);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(h)}:${pad(m)}:00`;
}

$("#m-charge").onclick = (e) => guarded(e.target, async () => {
  const power = Number($("#m-power").value), target = Number($("#m-target").value);
  const until = untilFrom("#m-until-on", "#m-until");
  const ok = await confirmDialog("Aus dem Netz laden?",
    `Die Batterie wird jetzt mit ${fmtW(power)} aus dem Netz geladen, bis ${target} % erreicht sind` +
    (until ? ` oder spätestens ${fmtWhen(until)}.` : ".") +
    "\n\nDanach übernimmt wieder die Automatik des Wechselrichters.", "Laden starten");
  if (!ok) return;
  await api("POST", "api/manual", { mode: "charge", power_w: power, target_soc: target, until });
  await refreshState();
  toast("Laden gestartet");
});

$("#m-hold").onclick = (e) => guarded(e.target, async () => {
  const until = untilFrom("#h-until-on", "#h-until");
  await api("POST", "api/manual", { mode: "hold", until });
  await refreshState();
  toast("Entladesperre aktiv");
});

/* ================================================================ Einstellungen */
let settings = [];
async function loadSettings() {
  try {
    settings = await api("GET", "api/settings");
    renderSettings();
  } catch (e) { toast(e.message, true); }
}

function settingDisplay(s, v) {
  if (v === null || v === undefined) return "–";
  if (s.kind === "percent") return `${nf0.format(v * 100)} %`;
  if (s.kind === "watts") return fmtW(v);
  if (s.kind === "bool") return v ? "an" : "aus";
  return String(v);
}

function renderSettings() {
  const box = $("#settings-list");
  box.innerHTML = "";
  for (const s of settings) {
    const row = document.createElement("div");
    row.className = "setting";
    row.dataset.name = s.name;
    const pct = s.kind === "percent";
    const factor = pct ? 100 : 1;
    let control;
    if (s.kind === "bool") {
      control = `<label class="switch"><input type="checkbox" data-input ${s.value ? "checked" : ""}><span class="slider"></span></label>`;
    } else {
      control = `<span class="input-unit"><input type="number" data-input min="${s.minimum * factor}" max="${s.maximum * factor}"
        step="${pct ? 1 : s.step}" value="${s.value === null ? "" : Math.round(s.value * factor)}"><span>${pct ? "%" : "W"}</span></span>`;
    }
    row.innerHTML = `
      <div>
        <div class="setting-label">${esc(s.label)}${s.locked ? '<span class="badge lock">vom Netzladen gesteuert</span>' : ""}
          <span class="badge" title="Objekt-Name im Wechselrichter">${esc(s.name)}</span></div>
        <div class="setting-help">${esc(s.help)}</div>
        ${s.warning ? `<div class="setting-warn">⚠ ${esc(s.warning)}</div>` : ""}
      </div>
      <div class="setting-ctl">
        <span class="setting-current">aktuell <b data-current>${settingDisplay(s, s.value)}</b>${s.saved != null ? `<br><span class="small">danach wieder: ${settingDisplay(s, s.saved)}</span>` : ""}${s.default !== null ? `<br><span class="small">Werk: ${settingDisplay(s, s.default)}</span>` : ""}</span>
        ${control}
        <button class="btn small primary" data-apply ${s.locked ? "disabled" : ""}>Übernehmen</button>
      </div>`;
    const btn = $("[data-apply]", row);
    btn.onclick = () => applySetting(s, row, btn);
    box.append(row);
  }
}

function updateSettingValues() {
  for (const s of settings) {
    const v = state.status[s.name];
    if (v === undefined) continue;
    s.value = v;
    const row = $(`.setting[data-name="${CSS.escape(s.name)}"]`);
    if (row) $("[data-current]", row).textContent = settingDisplay(s, v);
  }
}

async function applySetting(s, row, btn) {
  const inp = $("[data-input]", row);
  let value;
  if (s.kind === "bool") value = inp.checked;
  else {
    if (inp.value === "") { toast("Bitte einen Wert eingeben", true); return; }
    value = Number(inp.value) / (s.kind === "percent" ? 100 : 1);
  }
  const ok = await confirmDialog("Einstellung ändern?",
    `${s.label}\n\n${settingDisplay(s, s.value)}  →  ${settingDisplay(s, value)}` +
    (s.warning ? `\n\n⚠ ${s.warning}` : ""));
  if (!ok) return;
  await guarded(btn, async () => {
    const res = await api("PUT", "api/settings", { name: s.name, value });
    s.value = res.value;
    $("[data-current]", row).textContent = settingDisplay(s, res.value);
    toast(`${s.label}: ${settingDisplay(s, res.value)} übernommen`);
  });
}

/* ================================================================ Alle Parameter */
let catalog = null;
const paramValues = {};

async function loadCatalog() {
  if (catalog) return;
  try {
    catalog = await api("GET", "api/catalog");
  } catch (e) { toast(e.message, true); return; }
  const groups = [...new Map(catalog.map((c) => [c.group, c.group_label])).entries()].sort((a, b) => a[1].localeCompare(b[1], "de"));
  const sel = $("#param-group");
  sel.innerHTML = '<option value="">Alle Gruppen</option>' + groups.map(([g, l]) => `<option value="${esc(g)}">${esc(l)}</option>`).join("");
  sel.value = "POWER_MNG";
  renderParams();
}

function filteredParams() {
  const q = $("#param-search").value.trim().toLowerCase();
  const g = $("#param-group").value;
  return catalog.filter((c) => c.readable && (!g || c.group === g) &&
    (!q || c.name.toLowerCase().includes(q) || c.description.toLowerCase().includes(q)));
}

function paramDisplay(c, v) {
  if (v === undefined) return "";
  if (v === null) return "–";
  if (c.type === "ENUM" && c.enum[String(v)]) return `${c.enum[String(v)]} (${v})`;
  if (c.type === "BOOL") return v ? "ja" : "nein";
  if (typeof v === "number" && /date|time_stamp/.test(c.name) && v > 946684800 && v < 4102444800) {
    return new Date(v * 1000).toLocaleString("de-DE", { dateStyle: "short", timeStyle: "short" });
  }
  if (typeof v === "number" && c.type === "FLOAT") return Math.abs(v) >= 100 ? nf1.format(v) : v.toLocaleString("de-DE", { maximumFractionDigits: 4 });
  return String(v);
}

function renderParams() {
  const list = filteredParams();
  $("#param-count").textContent = `${list.length} von ${catalog.filter((c) => c.readable).length}`;
  const body = $("#param-body");
  body.innerHTML = list.slice(0, 400).map((c) => `
    <tr class="${c.writable ? "writable" : ""}" title="${esc(c.oid)} · ${esc(c.type)}">
      <td>${esc(c.name)}</td><td>${esc(c.description)}</td>
      <td class="num">${esc(paramDisplay(c, paramValues[c.name]))}</td><td>${esc(c.unit)}</td>
    </tr>`).join("") + (list.length > 400 ? `<tr><td colspan="4" class="muted">… ${list.length - 400} weitere – bitte Suche eingrenzen</td></tr>` : "");
}

let searchTimer;
$("#param-search").addEventListener("input", () => { clearTimeout(searchTimer); searchTimer = setTimeout(renderParams, 150); });
$("#param-group").addEventListener("change", renderParams);
$("#param-read").onclick = (e) => guarded(e.target, async () => {
  const list = filteredParams();
  if (list.length > 80) throw new Error(`${list.length} Werte ausgewählt – bitte auf höchstens 80 eingrenzen`);
  e.target.textContent = "Lese …";
  try {
    Object.assign(paramValues, await api("POST", "api/params/read", { names: list.map((c) => c.name) }));
  } finally { e.target.textContent = "Angezeigte Werte lesen"; }
  renderParams();
});

/* ================================================================ Protokoll */
async function loadEvents() {
  try {
    const ev = await api("GET", "api/events");
    $("#events").innerHTML = ev.length ? ev.map((e) => `
      <li class="${esc(e.level)}"><time>${esc(new Date(e.t).toLocaleString("de-DE", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" }))}</time>
      <span>${esc(e.text)}</span></li>`).join("") : '<li><span class="muted">Noch keine Einträge.</span></li>';
  } catch (e) { toast(e.message, true); }
}

/* ================================================================ Verbindung */
async function loadConfig() {
  try {
    const c = await api("GET", "api/config");
    $("#cfg-host").value = c.host;
    $("#cfg-port").value = c.port;
    $("#cfg-poll").value = c.poll_seconds;
  } catch (e) { toast(e.message, true); }
}

$("#cfg-save").onclick = (e) => guarded(e.target, async () => {
  await api("PUT", "api/config", { host: $("#cfg-host").value.trim(), port: Number($("#cfg-port").value), poll_seconds: Number($("#cfg-poll").value) });
  toast("Verbindung gespeichert");
  setTimeout(refreshState, 1500);
});

$("#cfg-discover").onclick = (e) => guarded(e.target, async () => {
  $("#discover-result").textContent = "Suche läuft (ca. 5 Sekunden) …";
  const res = await api("POST", "api/discover");
  const box = $("#discover-result");
  box.innerHTML = "";
  if (!res.found.length) { box.textContent = "Kein Gerät mit offenem RCT-Port (8899) gefunden."; return; }
  box.append("Gefunden: ");
  res.found.forEach((ip) => {
    const b = document.createElement("button");
    b.className = "btn small"; b.textContent = ip;
    b.onclick = () => { $("#cfg-host").value = ip; $("#cfg-port").value = 8899; };
    box.append(b, " ");
  });
});

$("#emergency").onclick = (e) => guarded(e.target, async () => {
  const ok = await confirmDialog("Normalbetrieb herstellen?",
    "Setzt SOC-Strategie auf „Intern“ und die Batterie-Sollleistung auf 0 W. Laufendes Netzladen und manuelle Steuerung werden beendet.",
    "Jetzt herstellen");
  if (!ok) return;
  await api("POST", "api/emergency");
  await refreshState();
  toast("Normalbetrieb hergestellt");
});

/* ================================================================ Start */
const TABS = $$(".tabs button").map((b) => b.dataset.tab);
const initialTab = location.hash.slice(1);
showTab(TABS.includes(initialTab) ? initialTab : "overview");
refreshState();
loadAuthStatus();
setInterval(refreshState, 5000);
setInterval(() => { if (currentTab === "charging" && !document.hidden) { loadPlan(); renderPlanMeta(); } }, 60000);
setInterval(() => { if (currentTab === "overview") loadHistory(); }, 60000);
setInterval(() => { if (currentTab === "overview" && !document.hidden) loadModules(); }, 30000);
setInterval(() => { if (currentTab === "events") loadEvents(); }, 10000);
