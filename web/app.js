/* Roof Lead Finder dashboard. Plain JS + Leaflet. */
(() => {
  const $ = (sel) => document.querySelector(sel);
  const css = (name) => getComputedStyle($(".viz-root")).getPropertyValue(name).trim();

  const TIERS = [
    { id: "hot", label: "Hot", note: "5+ yrs past old" },
    { id: "warm", label: "Old roof", note: "" },
    { id: "watch", label: "Getting close", note: "within 3 yrs" },
    { id: "newer", label: "Newer roof", note: "" },
    { id: "unknown", label: "Unknown", note: "" },
  ];
  const tierColor = (t) => css(`--tier-${t}`);
  const tierLabel = (t) => TIERS.find((x) => x.id === t)?.label ?? t;
  const fmt = new Intl.NumberFormat();
  const money = (v) => (v == null ? "—" : `$${v.toFixed(2)}`);
  const pct = (v) => `${Math.round(v * 100)}%`;
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

  const state = {
    groupBy: "grid",
    oldYears: 18,
    minHomes: 25,
    eddmCost: 0.25,
    addrCost: 0.45,
    area: null,
    tiers: new Set(["hot", "warm"]),
    includeNew: false,
    areas: [],
  };

  // ---------- map ----------
  const map = L.map("map", { preferCanvas: true }).setView([39.5, -98.35], 4);
  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    attribution: "&copy; OpenStreetMap contributors",
  }).addTo(map);
  const areaLayer = L.layerGroup().addTo(map);
  const homeLayer = L.layerGroup().addTo(map);
  const selectLayer = L.layerGroup().addTo(map);
  const renderer = L.canvas({ padding: 0.3 });
  let fittedOnce = false;

  function api(path, params = {}) {
    const q = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) if (v !== null && v !== undefined && v !== "") q.set(k, v);
    return `${path}?${q}`;
  }
  async function getJSON(url, opts) {
    const r = await fetch(url, opts);
    if (!r.ok) throw new Error(`${r.status} ${await r.text()}`);
    return r.json();
  }
  const baseParams = () => ({ old_years: state.oldYears });
  const areaParams = () => ({
    ...baseParams(), group_by: state.groupBy, min_homes: state.minHomes,
    eddm_cost: state.eddmCost, addressed_cost: state.addrCost,
  });
  const leadParams = () => ({
    ...baseParams(),
    group_by: state.area ? state.groupBy : null,
    area: state.area,
    tiers: [...state.tiers].join(","),
    include_new_builds: state.includeNew,
  });

  // ---------- rendering ----------
  function renderKpis(s) {
    const since = s.coverage_start ? s.coverage_start.slice(0, 4) : null;
    $("#dataStatus").textContent = s.homes
      ? `${fmt.format(s.homes)} homes · ${fmt.format(s.permits)} permits${since ? ` since ${since}` : ""} · ages as of ${s.params.today}`
      : "No data yet";
    const t = s.tiers;
    const tiles = [
      ["Homes tracked", fmt.format(s.homes), `${fmt.format(s.homes_from_assessor)} from property records`],
      [`Old roofs (${state.oldYears}+ yrs)`, fmt.format(s.old_roofs), `${pct(s.old_share)} of homes`],
      ["Hot leads", fmt.format(t.hot), `roof ${state.oldYears + 5}+ yrs old`],
      ["New builds skipped", fmt.format(s.new_builds), "built in the last 10 yrs"],
      ["Roof permits found", fmt.format((s.permit_categories.roof_replacement || 0)),
        since ? `records start ${since}` : "no permits imported"],
    ];
    $("#kpis").innerHTML = tiles.map(([l, v, n]) =>
      `<div class="kpi"><div class="label">${esc(l)}</div><div class="value">${v}</div><div class="note">${esc(n)}</div></div>`).join("");
  }

  function renderLegend() {
    const dots = TIERS.map((t) => t.id === "unknown"
      ? `<span><i class="dot hollow"></i>${t.label}</span>`
      : `<span><i class="dot" style="background:${tierColor(t.id)}"></i>${t.label}${t.note ? ` <span class="muted">(${t.note})</span>` : ""}</span>`);
    const shade = state.groupBy === "grid"
      ? `<span><i class="swatch" style="background:${css("--area-hue")};opacity:.15"></i><i class="swatch" style="background:${css("--area-hue")};opacity:.55"></i>Grid shading: share of homes with old roofs</span>`
      : "";
    $("#legend").innerHTML = dots.join("") + shade;
  }

  function planClass(rec) {
    return rec === "EDDM" ? "eddm" : rec === "Addressed list" ? "list" : "low";
  }

  function renderAreas() {
    const areas = state.areas;
    const tbody = $("#areasTable tbody");
    const be = state.eddmCost / state.addrCost;
    $("#areasHint").innerHTML = areas.length
      ? `Ranked by share of homes with old roofs. <b>EDDM</b> (mail every door on the route) beats an addressed list once ${pct(be)}+ of homes have old roofs at your rates. Click an area to see it on the map.`
      : "";
    if (!areas.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="empty">No areas with at least ${state.minHomes} homes. Lower “Min homes per area”${state.groupBy !== "grid" ? " or group by map grid" : ""}.</td></tr>`;
      return;
    }
    tbody.innerHTML = areas.slice(0, 300).map((a) => {
      const sub = state.groupBy === "grid"
        ? [a.neighborhoods[0], a.zips.join(", ")].filter(Boolean).join(" · ")
        : a.zips.join(", ");
      return `<tr data-id="${esc(a.id)}" class="${a.id === state.area ? "selected" : ""}">
        <td class="muted">${a.rank}</td>
        <td><div>${esc(a.label)}</div><div class="muted">${esc(sub)}</div></td>
        <td class="num">${fmt.format(a.homes)}</td>
        <td class="num"><div>${fmt.format(a.old_roofs)} <span class="muted">(${pct(a.old_share)})</span></div>
          <div class="bar" title="${pct(a.old_share)} old roofs"><i style="width:${a.old_share * 100}%"></i></div></td>
        <td class="num">${fmt.format(a.new_builds)}</td>
        <td class="num">${money(a.eddm_cost_per_old_roof)}</td>
        <td><span class="plan ${planClass(a.recommendation)}">${esc(a.recommendation)}</span></td>
      </tr>`;
    }).join("");
  }

  function renderAreaShapes() {
    areaLayer.clearLayers();
    if (state.groupBy !== "grid") return;
    const hue = css("--area-hue");
    for (const a of state.areas) {
      if (!a.bounds) continue;
      L.rectangle(a.bounds, {
        renderer, color: hue, weight: 0.5, opacity: 0.35,
        fillColor: hue, fillOpacity: 0.05 + a.old_share * 0.5,
      })
        .bindTooltip(`<b>${esc(a.label)}</b><br>${fmt.format(a.old_roofs)} of ${fmt.format(a.homes)} homes have old roofs (${pct(a.old_share)})<br>${esc(a.recommendation)}`, { sticky: true })
        .on("click", () => selectArea(a.id, true))
        .addTo(areaLayer);
    }
  }

  function homeTooltip(h) {
    const age = h.roof_age == null ? "unknown" : `${h.age_is_minimum ? "≥ " : ""}${h.roof_age} yrs`;
    return `<b>${esc(h.address)}</b><br>Roof age: ${age} · ${esc(tierLabel(h.tier))}<br><span>${esc(h.basis || "")}</span>`;
  }

  function renderHomes(homes) {
    homeLayer.clearLayers();
    const pts = [];
    // Lowest scores first, so old roofs are drawn on top where dots overlap.
    for (const h of [...homes].reverse()) {
      if (h.lat == null) continue;
      pts.push([h.lat, h.lon]);
      const unknown = h.tier === "unknown";
      L.circleMarker([h.lat, h.lon], {
        renderer, radius: 4.5, weight: unknown ? 1.5 : 1,
        color: unknown ? tierColor("unknown") : css("--surface-1"),
        fillColor: tierColor(h.tier), fillOpacity: unknown ? 0 : 0.95,
      }).bindTooltip(homeTooltip(h)).addTo(homeLayer);
    }
    if (!fittedOnce && pts.length) {
      map.fitBounds(L.latLngBounds(pts).pad(0.05));
      fittedOnce = true;
    }
  }

  function renderLeads(data) {
    const tbody = $("#leadsTable tbody");
    const a = state.areas.find((x) => x.id === state.area);
    $("#leadsTitle").textContent = a ? `Leads in ${a.label}` : "Leads in all areas";
    $("#clearArea").hidden = !state.area;
    const shown = data.homes.length;
    $("#leadsHint").textContent = `${fmt.format(data.total)} homes match` +
      (data.total > shown ? ` (showing the top ${fmt.format(shown)}; the CSV has all of them)` : "") +
      ". Sorted by lead score: older roof and stronger evidence score higher.";
    if (!shown) {
      tbody.innerHTML = `<tr><td colspan="8" class="empty">No homes match these filters.</td></tr>`;
      return;
    }
    const areaName = (h) => h.neighborhood || h.carrier_route || "";
    tbody.innerHTML = data.homes.map((h) => `<tr>
      <td>${esc(h.address)}</td><td>${esc(h.zip)}</td>
      <td class="num">${h.roof_age == null ? "—" : `${h.age_is_minimum ? "≥ " : ""}${h.roof_age}`}</td>
      <td><span class="tier"><i class="dot ${h.tier === "unknown" ? "hollow" : ""}" style="background:${tierColor(h.tier)}"></i>${esc(tierLabel(h.tier))}</span></td>
      <td class="num">${h.score}</td>
      <td class="muted">${esc(h.basis || "")}${h.confidence ? ` · ${esc(h.confidence)} confidence` : ""}</td>
      <td class="num">${h.year_built ?? "—"}</td>
      <td class="muted">${esc(areaName(h))}</td></tr>`).join("");
  }

  function updateLinks() {
    $("#leadsCsv").href = api("/api/export/leads.csv", leadParams());
    $("#areasCsv").href = api("/api/export/areas.csv", areaParams());
  }

  function renderTierFilter() {
    $("#tierFilter").innerHTML += TIERS.map((t) => `<label class="check">
      <input type="checkbox" value="${t.id}" ${state.tiers.has(t.id) ? "checked" : ""}>
      <i class="dot ${t.id === "unknown" ? "hollow" : ""}" style="background:${tierColor(t.id)}"></i>${t.label}</label>`).join("");
    $("#tierFilter").addEventListener("change", (e) => {
      if (e.target.checked) state.tiers.add(e.target.value); else state.tiers.delete(e.target.value);
      loadLeads();
    });
  }

  // ---------- data loading ----------
  async function loadAll() {
    const [summary, areas, homes] = await Promise.all([
      getJSON(api("/api/summary", baseParams())),
      getJSON(api("/api/areas", areaParams())),
      getJSON(api("/api/homes", { ...baseParams(), include_new_builds: true })),
    ]);
    renderKpis(summary);
    if (!summary.homes) {
      $("#areasTable tbody").innerHTML = `<tr><td colspan="7" class="empty"><b>No data yet.</b><br>
        Click <b>Load demo data</b> to explore a sample city, or <b>Import data</b> to upload your county's
        property records and your city's building permits.</td></tr>`;
      $("#leadsTable tbody").innerHTML = "";
      homeLayer.clearLayers(); areaLayer.clearLayers();
      return;
    }
    state.areas = areas;
    if (state.area && !areas.some((a) => a.id === state.area)) state.area = null;
    renderLegend();
    renderAreas();
    renderAreaShapes();
    renderHomes(homes.homes);
    highlightArea();
    await loadLeads();
  }

  async function loadLeads() {
    updateLinks();
    const data = await getJSON(api("/api/homes", { ...leadParams(), limit: 500 }));
    renderLeads(data);
  }

  function highlightArea() {
    selectLayer.clearLayers();
    const a = state.areas.find((x) => x.id === state.area);
    if (!a?.bounds) return;
    L.rectangle(a.bounds, { color: css("--text-primary"), weight: 2, fill: false, dashArray: "4 3", interactive: false })
      .addTo(selectLayer);
  }

  function selectArea(id, fromMap = false) {
    state.area = state.area === id && fromMap ? null : id;
    document.querySelectorAll("#areasTable tbody tr").forEach((tr) =>
      tr.classList.toggle("selected", tr.dataset.id === state.area));
    const a = state.areas.find((x) => x.id === state.area);
    if (a?.bounds && !fromMap) map.fitBounds(L.latLngBounds(a.bounds).pad(0.3), { maxZoom: 17 });
    if (a && fromMap) document.querySelector(`#areasTable tr[data-id="${CSS.escape(a.id)}"]`)?.scrollIntoView({ block: "nearest" });
    highlightArea();
    loadLeads();
  }

  // ---------- events ----------
  function bindControl(id, key, parse) {
    $(id).addEventListener("change", (e) => {
      const v = parse(e.target.value);
      if (Number.isNaN(v)) return;
      state[key] = v;
      if (key === "groupBy") state.area = null;
      loadAll().catch(showError);
    });
  }
  bindControl("#groupBy", "groupBy", String);
  bindControl("#oldYears", "oldYears", (v) => parseInt(v, 10));
  bindControl("#minHomes", "minHomes", (v) => parseInt(v, 10));
  bindControl("#eddmCost", "eddmCost", parseFloat);
  bindControl("#addrCost", "addrCost", parseFloat);
  $("#inclNew").addEventListener("change", (e) => { state.includeNew = e.target.checked; loadLeads(); });
  $("#clearArea").addEventListener("click", () => { state.area = null; selectArea(null); });
  $("#areasTable tbody").addEventListener("click", (e) => {
    const tr = e.target.closest("tr[data-id]");
    if (tr) selectArea(tr.dataset.id);
  });

  $("#demoBtn").addEventListener("click", async (e) => {
    if (!confirm("Load the demo city? This replaces any data you have imported.")) return;
    e.target.disabled = true;
    try {
      await getJSON("/api/demo", { method: "POST" });
      fittedOnce = false; state.area = null;
      await loadAll();
    } catch (err) { showError(err); } finally { e.target.disabled = false; }
  });

  const dialog = $("#importDialog");
  $("#importBtn").addEventListener("click", () => { $("#importResult").hidden = true; dialog.showModal(); });
  $("#importClose").addEventListener("click", () => dialog.close());
  $("#importForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = $("#importSubmit");
    const out = $("#importResult");
    btn.disabled = true; out.hidden = false; out.textContent = "Importing… large files can take a minute.";
    try {
      const res = await getJSON("/api/import", { method: "POST", body: new FormData(e.target) });
      const mapped = Object.entries(res.mapping).filter(([, v]) => v && (!Array.isArray(v) || v.length))
        .map(([k, v]) => `  ${k}: ${Array.isArray(v) ? v.join(", ") : v}`).join("\n");
      out.textContent = `Imported ${fmt.format(res.stats.imported || 0)} of ${fmt.format(res.stats.rows || 0)} rows.\n` +
        (res.stats.skipped_no_address ? `Skipped ${fmt.format(res.stats.skipped_no_address)} rows with no usable address.\n` : "") +
        `\nColumns used:\n${mapped}\n\nPermit types: ${JSON.stringify(Object.fromEntries(Object.entries(res.stats)
          .filter(([k]) => ["roof_replacement", "roof_repair", "new_construction", "other"].includes(k))))}\n` +
        `Matched permits to homes: ${res.analysis.matched}, homes created from permits: ${res.analysis.created}` +
        (res.analysis.ambiguous ? `, ambiguous: ${res.analysis.ambiguous}` : "");
      fittedOnce = false;
      await loadAll();
    } catch (err) { out.textContent = `Import failed: ${err.message}`; } finally { btn.disabled = false; }
  });

  function showError(err) {
    console.error(err);
    $("#dataStatus").textContent = `Error: ${err.message}`;
  }

  renderTierFilter();
  fetch("/api/summary").then((r) => r.json()).then((s) => {
    $("#oldYears").value = state.oldYears = s.params.old_roof_years;
    $("#eddmCost").value = state.eddmCost = s.params.eddm_cost_per_piece;
    $("#addrCost").value = state.addrCost = s.params.addressed_cost_per_piece;
  }).finally(() => loadAll().catch(showError));
})();
