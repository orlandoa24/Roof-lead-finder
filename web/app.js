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
  const HOMES_MIN_ZOOM = 14;
  const tierColor = (t) => css(`--tier-${t}`);
  const tierLabel = (t) => TIERS.find((x) => x.id === t)?.label ?? t;
  const fmt = new Intl.NumberFormat();
  const money = (v) => (v == null ? "—" : `$${v.toFixed(2)}`);
  const pct = (v) => `${Math.round(v * 100)}%`;
  const title = (s) => String(s ?? "").toLowerCase().replace(/\b\w/g, (c) => c.toUpperCase());
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

  const state = {
    county: "",
    groupBy: "grid",
    oldYears: 18,
    minHomes: 25,
    eddmCost: 0.25,
    addrCost: 0.45,
    area: null,
    tiers: new Set(["hot", "warm"]),
    includeNew: false,
    minChance: "0.25",
    owners: "owner,absentee",
    inclTownhomes: false,
    areas: [],
    summary: null,
  };

  // ---------- map ----------
  const map = L.map("map", { preferCanvas: true }).setView([27.2, -82.3], 9);
  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    attribution: "&copy; OpenStreetMap contributors",
  }).addTo(map);
  const areaLayer = L.layerGroup().addTo(map);
  const homeLayer = L.layerGroup().addTo(map);
  const selectLayer = L.layerGroup().addTo(map);
  const renderer = L.canvas({ padding: 0.3 });
  let fitPending = true;
  let homesRequest = 0;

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
  const baseParams = () => ({ old_years: state.oldYears, county: state.county });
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
    min_likelihood: state.minChance,
    owners: state.owners,
    include_townhomes: state.inclTownhomes,
  });
  const OWNER_LABELS = { owner: "Lives there", absentee: "Lives elsewhere", company: "Company / large landlord", unknown: "" };
  const PLAN_NOTES = {
    "EDDM": "Most homes here have an old roof and an owner who lives there: mail every door.",
    "Addressed list": "Mail only the old-roof homes, addressed to each owner at their own mailing address.",
    "HOA": "Mostly townhomes / villas: roofs are usually replaced by the HOA. Pitch the association instead of mailing owners.",
    "Landlord-owned": "Mostly owned by rental companies: contact the company, not the residents.",
    "Low priority": "Few old roofs whose owner you can reach.",
  };

  // ---------- rendering ----------
  function renderKpis(s) {
    const est = s.estimated_homes > 0 ? "~" : "";
    $("#dataStatus").textContent = s.homes
      ? `${fmt.format(s.homes)} homes · ${fmt.format(s.permits)} permits · ages as of ${s.params.today}`
      : "No data yet";
    const tiles = [
      ["Homes tracked", fmt.format(s.homes), `${fmt.format(s.homes_from_assessor)} from property records`],
      [`Old roofs`, est + fmt.format(s.old_roofs), `${est}${pct(s.old_share)} of homes` +
        (s.estimated_homes ? " (partly estimated)" : "")],
      ["Old roofs to mail", est + fmt.format(s.old_mailable ?? s.old_roofs),
        "owner reachable: skips rental companies and HOA townhomes"],
      ["Hot leads, permit-verified", fmt.format(s.hot_verified ?? s.tiers.hot),
        `roof ${state.oldYears + 5}+ yrs old, no reroof on record`],
      ["New builds skipped", fmt.format(s.new_builds), `built in the last ${s.params.new_construction_years} yrs`],
      ["Reroof permits found", fmt.format(s.permit_categories.roof_replacement || 0), permitNote(s)],
    ];
    $("#kpis").innerHTML = tiles.map(([l, v, n]) =>
      `<div class="kpi"><div class="label">${esc(l)}</div><div class="value">${v}</div><div class="note">${esc(n)}</div></div>`).join("");
  }

  function permitNote(s) {
    const covered = Object.keys(s.coverage || {});
    if (state.county) {
      return covered.includes(state.county) ? `in ${title(state.county)}` : `no permit data for ${title(state.county)}`;
    }
    return covered.length ? `in ${covered.map(title).join(", ")}` : "no permits imported";
  }

  function renderCoverage(s) {
    const box = $("#coverage");
    const counties = s.counties || [];
    if (!counties.length) { box.hidden = true; return; }
    const covered = counties.filter((c) => c.permits_since).map((c) => title(c.id));
    const items = counties.map((c) => c.permits_since
      ? `<li class="ok"><b>${esc(title(c.id))}</b> (${fmt.format(c.homes)} homes): reroof permits on record since ${c.permits_since.slice(0, 4)}, so roof ages are verified.</li>`
      : `<li class="warn"><b>${esc(title(c.id))}</b> (${fmt.format(c.homes)} homes): no permit data. Old-roof counts are estimated${covered.length ? ` from how often homes of the same age were reroofed in ${esc(covered.join(", "))}` : ""}; individual homes show a “chance old”.</li>`);
    box.innerHTML = `<b>Permit data by county</b><ul>${items.join("")}</ul>`;
    box.hidden = false;
    const sel = $("#county");
    if (sel.options.length !== counties.length + 1) {
      sel.innerHTML = `<option value="">All counties</option>` +
        counties.map((c) => `<option value="${esc(c.id)}">${esc(title(c.id))}</option>`).join("");
      sel.value = state.county;
    }
  }

  function renderLegend() {
    const dots = TIERS.map((t) => t.id === "unknown"
      ? `<span><i class="dot hollow"></i>${t.label}</span>`
      : `<span><i class="dot" style="background:${tierColor(t.id)}"></i>${t.label}${t.note ? ` <span class="muted">(${t.note})</span>` : ""}</span>`);
    const shade = state.groupBy === "grid"
      ? `<span><i class="swatch" style="background:${css("--area-hue")};opacity:.15"></i><i class="swatch" style="background:${css("--area-hue")};opacity:.55"></i>Grid shading: share of homes with an old roof to mail</span>`
      : "";
    $("#legend").innerHTML = dots.join("") + shade;
  }

  function planClass(rec) {
    return rec === "EDDM" ? "eddm" : rec === "Addressed list" ? "list" : rec === "HOA" || rec === "Landlord-owned" ? "skip" : "low";
  }

  function renderAreas() {
    const areas = state.areas;
    const tbody = $("#areasTable tbody");
    const be = state.eddmCost / state.addrCost;
    $("#areasHint").innerHTML = areas.length
      ? `${fmt.format(areas.length)} areas, ranked by how many homes have an old roof <i>and</i> an owner your mail can reach. <b>EDDM</b> (every door on the route, so tenants get it too) beats an addressed list once ${pct(be)}+ of homes have an old roof and an owner who lives there. Addressed letters go to each owner's own mailing address. Click an area to see it on the map.`
      : "";
    if (!areas.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="empty">No areas with at least ${state.minHomes} homes. Lower “Min homes per area”${state.groupBy !== "grid" ? " or group by map grid" : ""}.</td></tr>`;
      return;
    }
    tbody.innerHTML = areas.slice(0, 300).map((a) => {
      const sub = [state.groupBy !== "zip" ? a.zips.slice(0, 3).join(", ") : "",
        state.groupBy === "grid" || state.groupBy === "neighborhood" ? title(a.cities[0]) : "",
        state.county ? "" : a.counties.map(title).join(", "),
        a.new_builds ? `${fmt.format(a.new_builds)} new builds` : "",
        a.townhomes ? `${fmt.format(a.townhomes)} townhomes/villas` : ""].filter(Boolean).join(" · ");
      const est = a.estimated_homes > 0;
      return `<tr data-id="${esc(a.id)}" class="${a.id === state.area ? "selected" : ""}">
        <td class="muted">${a.rank}</td>
        <td><div>${esc(title(a.label))}</div><div class="muted">${esc(sub)}</div></td>
        <td class="num">${fmt.format(a.homes)}</td>
        <td class="num"><div>${est ? '<span class="est" title="Estimated: no permit data">~</span>' : ""}${fmt.format(a.old_roofs)} <span class="muted">(${pct(a.old_share)})</span></div>
          <div class="bar" title="${pct(a.old_share)} old roofs"><i style="width:${a.old_share * 100}%"></i></div></td>
        <td class="num" title="${fmt.format(a.absentee_owned)} owners live elsewhere, ${fmt.format(a.company_owned)} company-owned">${a.owner_occupied_share == null ? "—" : pct(a.owner_occupied_share)}</td>
        <td class="num">${money(a.eddm_cost_per_old_roof)}</td>
        <td><span class="plan ${planClass(a.recommendation)}" title="${esc(PLAN_NOTES[a.recommendation] || "")}">${esc(a.recommendation)}</span></td>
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
        renderer, color: hue, weight: 0.4, opacity: 0.3,
        fillColor: hue, fillOpacity: 0.04 + (a.mail_list / a.homes) * 0.6,
      })
        .bindTooltip(`<b>${esc(title(a.label))}</b><br>${a.estimated_homes ? "~" : ""}${fmt.format(a.old_roofs)} of ${fmt.format(a.homes)} homes have old roofs (${pct(a.old_share)})<br>${a.estimated_homes ? "~" : ""}${fmt.format(a.mail_list)} to mail to their owners · ${a.owner_occupied_share == null ? "" : `${pct(a.owner_occupied_share)} owner-occupied`}<br>${esc(a.recommendation)}`, { sticky: true })
        .on("click", () => selectArea(a.id, true))
        .addTo(areaLayer);
    }
  }

  function ageText(h) {
    return h.roof_age == null ? "unknown" : `${h.age_is_minimum ? "≥ " : ""}${h.roof_age} yrs`;
  }

  function homeTooltip(h) {
    const chance = h.p_old == null ? "" : `<br>Chance roof is old: ${pct(h.p_old)} (no permit data here)`;
    const owner = h.occupancy && h.occupancy !== "unknown" ? `<br>Owner: ${esc(ownerText(h))}` : "";
    return `<b>${esc(h.address)}</b><br>Roof age: ${ageText(h)} · ${esc(tierLabel(h.tier))}` +
      `${h.roof_material ? ` · ${esc(h.roof_material)}` : ""}${chance}${owner}<br><span>${esc(h.basis || "")}</span>`;
  }

  function ownerText(h) {
    let t = OWNER_LABELS[h.occupancy] || "";
    if (h.occupancy === "absentee" && (h.owner_city || h.owner_state)) {
      t += ` (${[title(h.owner_city), h.owner_state].filter(Boolean).join(", ")})`;
    }
    if (h.attached) t += (t ? " · " : "") + "townhome/villa";
    return t;
  }

  async function loadMapHomes() {
    const req = ++homesRequest;
    if (map.getZoom() < HOMES_MIN_ZOOM) {
      homeLayer.clearLayers();
      $("#mapNote").textContent = state.summary?.homes
        ? "Zoom in further to see individual homes. Click a grid square or an area in the table to jump there." : "";
      return;
    }
    const b = map.getBounds();
    const data = await getJSON(api("/api/homes", {
      ...baseParams(), include_new_builds: true, limit: 8000,
      bbox: [b.getSouth(), b.getWest(), b.getNorth(), b.getEast()].map((v) => v.toFixed(5)).join(","),
    }));
    if (req !== homesRequest) return;
    homeLayer.clearLayers();
    // Lowest scores first, so old roofs are drawn on top where dots overlap.
    for (const h of [...data.homes].reverse()) {
      if (h.lat == null) continue;
      const unknown = h.tier === "unknown";
      const unverified = h.p_old != null;
      L.circleMarker([h.lat, h.lon], {
        renderer, radius: 5, weight: unknown || unverified ? 1.5 : 1,
        color: unknown ? tierColor("unknown") : unverified ? tierColor(h.tier) : css("--surface-1"),
        fillColor: tierColor(h.tier),
        fillOpacity: unknown ? 0 : unverified ? 0.35 : 0.95,
      }).bindTooltip(homeTooltip(h)).addTo(homeLayer);
    }
    $("#mapNote").textContent = `${fmt.format(data.homes.length)} of ${fmt.format(data.total)} homes in view` +
      (data.total > data.homes.length ? " (zoom in to see all)" : "") +
      ". Faded dots: counties without permit data, where the roof age assumes the original roof.";
  }

  function renderLeads(data) {
    const tbody = $("#leadsTable tbody");
    const a = state.areas.find((x) => x.id === state.area);
    const where = a ? title(a.label) : state.county ? `${title(state.county)} County` : "all counties";
    $("#leadsTitle").textContent = `Leads in ${where}`;
    $("#clearArea").hidden = !state.area;
    const shown = data.homes.length;
    $("#leadsHint").textContent = `${fmt.format(data.total)} homes match` +
      (data.total > shown ? ` (showing the top ${fmt.format(shown)}; the CSV has all of them)` : "") +
      ". Sorted by lead score: older roof, stronger evidence and (where there is no permit data) a higher chance the roof is really old score higher. The CSV addresses each letter to the owner at their own mailing address, so rentals reach the landlord, not the tenant.";
    if (!shown) {
      tbody.innerHTML = `<tr><td colspan="11" class="empty">No homes match these filters.</td></tr>`;
      return;
    }
    tbody.innerHTML = data.homes.map((h) => `<tr>
      <td>${esc(title(h.address))}<div class="muted">${esc(title(h.city))}</div></td><td>${esc(h.zip)}</td>
      <td class="num">${h.roof_age == null ? "—" : `${h.age_is_minimum ? "≥ " : ""}${h.roof_age}`}</td>
      <td><span class="tier"><i class="dot ${h.tier === "unknown" ? "hollow" : ""}" style="background:${tierColor(h.tier)}"></i>${esc(tierLabel(h.tier))}</span></td>
      <td class="num">${h.p_old == null ? '<span class="muted" title="Permit data available">verified</span>' : pct(h.p_old)}</td>
      <td class="num">${h.score}</td>
      <td class="muted">${esc(h.basis || "")}${h.confidence ? ` · ${esc(h.confidence)} confidence` : ""}</td>
      <td class="num">${h.year_built ?? "—"}</td>
      <td class="muted">${esc(h.roof_material || "")}</td>
      <td>${esc(ownerText(h))}</td>
      <td class="muted">${esc(title(h.neighborhood || ""))}</td></tr>`).join("");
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
      loadLeads().catch(showError);
    });
  }

  // ---------- data loading ----------
  async function loadAll() {
    $("#dataStatus").textContent = "Loading…";
    const [summary, areas] = await Promise.all([
      getJSON(api("/api/summary", baseParams())),
      getJSON(api("/api/areas", areaParams())),
    ]);
    state.summary = summary;
    renderKpis(summary);
    renderCoverage(summary);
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
    if (fitPending) {
      const boxes = areas.filter((a) => a.bounds).map((a) => a.bounds);
      if (boxes.length) {
        map.fitBounds(L.latLngBounds(boxes.flat()).pad(0.02));
        fitPending = false;
      }
    }
    highlightArea();
    await Promise.all([loadLeads(), loadMapHomes()]);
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
    if (a?.bounds) map.fitBounds(L.latLngBounds(a.bounds).pad(0.2), { maxZoom: 16 });
    if (a && fromMap) document.querySelector(`#areasTable tr[data-id="${CSS.escape(a.id)}"]`)?.scrollIntoView({ block: "nearest" });
    highlightArea();
    loadLeads().catch(showError);
  }

  // ---------- events ----------
  map.on("moveend", () => loadMapHomes().catch(showError));

  function bindControl(id, key, parse) {
    $(id).addEventListener("change", (e) => {
      const v = parse(e.target.value);
      if (typeof v === "number" && Number.isNaN(v)) return;
      state[key] = v;
      if (key === "groupBy" || key === "county") state.area = null;
      if (key === "county") fitPending = true;
      loadAll().catch(showError);
    });
  }
  bindControl("#county", "county", String);
  bindControl("#groupBy", "groupBy", String);
  bindControl("#oldYears", "oldYears", (v) => parseInt(v, 10));
  bindControl("#minHomes", "minHomes", (v) => parseInt(v, 10));
  bindControl("#eddmCost", "eddmCost", parseFloat);
  bindControl("#addrCost", "addrCost", parseFloat);
  $("#inclNew").addEventListener("change", (e) => { state.includeNew = e.target.checked; loadLeads().catch(showError); });
  $("#minChance").addEventListener("change", (e) => { state.minChance = e.target.value; loadLeads().catch(showError); });
  $("#owners").addEventListener("change", (e) => { state.owners = e.target.value; loadLeads().catch(showError); });
  $("#inclTownhomes").addEventListener("change", (e) => { state.inclTownhomes = e.target.checked; loadLeads().catch(showError); });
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
      fitPending = true; state.area = null; state.county = "";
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
      fitPending = true;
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
