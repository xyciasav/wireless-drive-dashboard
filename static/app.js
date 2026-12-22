const byId = (id) => document.getElementById(id);
const number = (value) => Number(value).toLocaleString();
const date = (value) => new Date(value).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
const radioName = { WIFI: "Wi-Fi", BLE: "Bluetooth LE", CLASSIC: "Classic" };
const colors = { wifi: "#78aaff", ble: "#79d9c8", classic: "#f0ba90" };
const snapshotReception = createReceptionMap(byId("snapshot-reception"), false);
const signalReception = createReceptionMap(byId("signal-reception"), true);
const archiveReception = createReceptionMap(byId("map"), false, false);
let snapshots = [];
let readings = [];
let selected = null;
let detailRequest = 0;
let page = 0;
const pageSize = 50;
let activeReading = null;
let nameHistory = [];
let historyRequest = 0;
let inventoryPage = 0;
let activeSignal = null;
const signalSelection = new Map();
let selectAllMatching = false;
let inventoryItems = [];
let inventoryTotal = 0;
let inventoryFilter = null;
let bulkSaving = false;
let phoneExport = null;

async function request(path, options) {
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Request failed.");
  return data;
}

function make(tag, content, parent) {
  const element = document.createElement(tag);
  if (content !== undefined) element.textContent = content;
  if (parent) parent.append(element);
  return element;
}

function tableRows(id, rows, empty) {
  const target = byId(id);
  target.replaceChildren();
  for (const cells of rows) {
    const row = make("tr", undefined, target);
    const headers = target.closest("table").querySelectorAll("thead th");
    cells.forEach((cell, index) => {
      const field = make("td", undefined, row);
      if (headers[index]) field.dataset.label = headers[index].textContent;
      if (cell instanceof HTMLElement) field.append(cell);
      else if (Array.isArray(cell)) {
        field.textContent = cell[0];
        if (cell[1]) make("small", cell[1], field);
      } else field.textContent = cell;
    });
  }
  if (!rows.length) {
    const row = make("tr", undefined, target);
    const cell = make("td", empty, row);
    cell.colSpan = id === "names" ? 7 : 6;
  }
}

function plot(id, bars, empty, baseline = 0) {
  const canvas = byId(id);
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (!width || !height) return;
  const scale = window.devicePixelRatio || 1;
  canvas.width = width * scale;
  canvas.height = height * scale;
  const ctx = canvas.getContext("2d");
  ctx.scale(scale, scale);
  ctx.fillStyle = "#b8c4d6";
  ctx.font = "11px system-ui";
  if (!bars.length) {
    ctx.fillText(empty, 10, height / 2);
    return;
  }
  const left = 44, top = 10, bottom = height - 28, available = width - left - 8;
  const peak = Math.max(...bars.map((bar) => bar.values.reduce((sum, value) => sum + value.count, 0)), 1);
  const max = Math.ceil(peak / 4) * 4;
  const slot = available / bars.length;
  const labelEvery = Math.max(1, Math.ceil(55 / slot));
  for (let tick = 0; tick <= 4; tick++) {
    const y = bottom - (bottom - top) * tick / 4;
    ctx.strokeStyle = "#344157";
    ctx.beginPath();
    ctx.moveTo(left, y);
    ctx.lineTo(width - 8, y);
    ctx.stroke();
    ctx.fillStyle = "#b8c4d6";
    ctx.fillText(number(baseline + max * tick / 4), 3, y + 4);
  }
  bars.forEach((bar, index) => {
    const x = left + slot * (index + .2);
    let y = bottom;
    for (const value of bar.values) {
      const segment = (bottom - top) * value.count / max;
      y -= segment;
      ctx.fillStyle = value.color;
      ctx.fillRect(x, y, slot * .6, segment);
    }
    if (index % labelEvery === 0) {
      ctx.fillStyle = "#b8c4d6";
      ctx.fillText(bar.label, x, bottom + 17);
    }
  });
}

function draw() {
  const recent = snapshots.slice(0, 18).reverse();
  plot("timeline", recent.map((snapshot, index) => ({
    label: "#" + (snapshots.length - recent.length + index + 1),
    values: ["wifi", "ble", "classic"].map((radio) => ({ count: snapshot[radio], color: colors[radio] }))
  })), "Import a snapshot to see radio counts.");
  const strengths = readings.map((row) => row.rssi).filter((rssi) => rssi !== null);
  const bands = [ -110, -100, -90, -80, -70, -60, -50, -40, -30 ];
  plot("signal-chart", strengths.length ? bands.map((band, index) => ({
    label: index === 0 ? "≤-101" : index === bands.length - 1 ? "≥-30" : String(band),
    values: [{ color: "#a5c8ff", count: strengths.filter((value) =>
      index === 0 ? value < -100 : index === bands.length - 1 ? value >= -30 : value >= band && value < band + 10
    ).length }]
  })) : [], "No measured RSSI in this snapshot.");
  const observed = nameHistory.filter((point) => point.strongest !== null);
  const baseline = observed.length ? Math.floor((Math.min(...observed.map((point) => point.strongest)) - 1) / 10) * 10 : -110;
  plot("name-history-chart", observed.map((point) => ({
    label: "#" + point.ordinal,
    values: [{ count: point.strongest - baseline, color: "#a5c8ff" }]
  })), "No measured RSSI for this name.", baseline);
}

function renderReadings() {
  const query = byId("reading-search").value.trim().toLowerCase();
  const radio = byId("reading-radio").value;
  const selectedType = byId("reading-type").value;
  const selectedCategory = byId("reading-category").value;
  const confidence = byId("reading-confidence").value;
  const rule = byId("reading-rule").value;
  const sort = byId("reading-sort").value;
  const showMuted = byId("show-phone-muted").checked || rule === "ignored";
  const typesPresent = new Set();
  const categoriesPresent = new Set();
  const filtered = readings.filter((row) => {
    if ((!showMuted && row.phone_state === "ignored") || (radio && row.radio !== radio)) return false;
    if (rule && (rule === "unruled" ? row.phone_state : row.phone_state !== rule)) return false;
    if (confidence && row.classification?.confidence !== confidence) return false;
    if (![row.name, row.address, row.radio, row.hint, row.type,
      row.classification?.manufacturer, row.classification?.category]
      .some((field) => (field || "").toLowerCase().includes(query))) return false;
    typesPresent.add(row.type);
    if (row.classification?.category) categoriesPresent.add(row.classification.category);
    return (!selectedType || row.type === selectedType) &&
      (!selectedCategory || row.classification?.category === selectedCategory);
  });
  for (const [id, label, values, selectedValue] of [
    ["reading-type", "All types", typesPresent, selectedType],
    ["reading-category", "All categories", categoriesPresent, selectedCategory]
  ]) {
    const control = byId(id);
    control.replaceChildren();
    make("option", label, control).value = "";
    if (selectedValue) values.add(selectedValue);
    for (const value of [...values].sort()) make("option", value, control).value = value;
    control.value = selectedValue;
  }
  const strongest = (a, b) => (b.rssi ?? -Infinity) - (a.rssi ?? -Infinity);
  filtered.sort({
    strongest, recent: (a, b) => a.age - b.age || strongest(a, b),
    name: (a, b) => a.name.localeCompare(b.name) || strongest(a, b),
    samples: (a, b) => b.samples - a.samples || strongest(a, b)
  }[sort] || strongest);
  page = Math.min(page, Math.max(0, Math.ceil(filtered.length / pageSize) - 1));
  const start = page * pageSize;
  byId("previous").disabled = page === 0;
  byId("next").disabled = start + pageSize >= filtered.length;
  byId("reading-count").textContent = filtered.length ?
    `Rows ${number(start + 1)}–${number(Math.min(start + pageSize, filtered.length))} of ${number(filtered.length)}` :
    `${number(readings.length)} observations in this snapshot`;
  tableRows("readings", filtered.slice(start, start + pageSize).map((row) => [
    [row.name || "Unnamed or redacted", [row.address, row.type, row.hint,
      { ignored: "Muted", saved: "Watched" }[row.phone_state]].filter(Boolean).join(" · ")],
    radioName[row.radio], row.rssi === null ? "—" : row.rssi + " dBm",
    row.age + " s", number(row.samples), snapshotRowActions(row)
  ]), "No matching readings.");
}

function snapshotRowActions(row) {
  const actions = make("div");
  actions.className = "snapshot-row-actions";
  const scope = row.name ? "name" : "address";
  const value = row.name || row.address;
  if (value) {
    const existing = row.rule_actions?.[scope];
    for (const mute of [false, true]) {
      const label = mute ? "Mute" : "Watch";
      const button = make("button", label, actions);
      button.type = "button";
      button.className = "name-link";
      button.title = `${label} exact ${scope}`;
      button.setAttribute("aria-label", `${label} exact ${scope} ${value}`);
      button.disabled = existing?.action === (mute ? "mute" : "watch");
      const field = scope === "name" ? "NAME" : row.radio === "WIFI" ? "WIFI_ADDRESS" : "BLUETOOTH_ADDRESS";
      button.addEventListener("click", () => savePhoneExport({ radio: row.radio, field, value, label: value, mute },
        byId("reading-rule-status"), button));
    }
  }
  const button = make("button", "Details", actions);
  button.type = "button";
  button.className = "name-link drill-button";
  button.setAttribute("aria-label", "Details for " + (row.name || row.address || "unnamed signal"));
  button.addEventListener("click", () => {
    byId("reading-detail-status").textContent = "";
    showReading(row, true);
  });
  return actions;
}

function renderSnapshots() {
  const list = byId("snapshots");
  list.replaceChildren();
  const query = byId("snapshot-search").value.trim().toLowerCase();
  const matches = (row) => [row.filename, row.source_name || "Historical / imported", date(row.captured_at)]
    .some((part) => part.toLowerCase().includes(query));
  const visible = snapshots.some(matches);
  if (!visible) make("p", snapshots.length ? "No matching snapshots." : "Your imported drives will appear here.", list);
  snapshots.forEach((row, index) => {
    if (!matches(row)) return;
    const button = make("button", "#" + (snapshots.length - index) + " · " + date(row.captured_at)
      + (row.source_name ? " · " + row.source_name : ""), list);
    button.type = "button";
    button.setAttribute("aria-pressed", String(row.id === selected));
    make("small", `${number(row.total)} rows · ${row.time_source === "upload" ? "Upload time" : "Export time"}`, button);
    button.addEventListener("click", () => selectSnapshot(row).catch(report));
  });
}

async function selectSnapshot(snapshot) {
  const generation = ++detailRequest;
  selected = snapshot.id;
  if (byId("signal-scope").value === "snapshot") resetInventory();
  inventoryPage = 0;
  renderSnapshots();
  const rows = await request("/api/snapshots/" + snapshot.id);
  if (generation !== detailRequest) return;
  readings = rows;
  page = 0;
  byId("snapshot-title").textContent = date(snapshot.captured_at);
  byId("snapshot-meta").textContent = snapshot.filename + " · Last readings by signal strength";
  byId("reset-snapshot-map").hidden = true;
  snapshotReception.load({ snapshot: snapshot.id, muted: byId("show-phone-muted").checked ? "1" : "0" });
  renderReadings();
  draw();
  if (byId("inventory").open) await loadNames();
}

let nameRequest = 0;
async function showName(item) {
  const generation = ++historyRequest;
  const query = new URLSearchParams({ name: item.name, radio: item.radio });
  const points = await request("/api/name-history?" + query);
  if (generation !== historyRequest) return;
  activeSignal = item;
  nameHistory = points.reverse().map((point) => ({
    ...point, ordinal: snapshots.length - snapshots.findIndex((snapshot) => snapshot.id === point.id)
  }));
  byId("name-detail").hidden = false;
  signalReception.load({ name: item.name, radio: item.radio });
  byId("name-history-title").textContent = (item.alias || item.name) + " · " + radioName[item.radio];
  byId("name-evidence").textContent = [item.alias ? item.name : "", item.type, item.evidence].filter(Boolean).join(" · ");
  byId("signal-alias").value = item.alias;
  byId("signal-state").value = item.state;
  byId("signal-status").textContent = "";
  const heard = new Map(points.map((point) => [point.id, point]));
  const map = byId("presence-map");
  map.replaceChildren();
  snapshots.slice(0, 24).reverse().forEach((snapshot) => {
    const index = snapshots.length - snapshots.findIndex((entry) => entry.id === snapshot.id);
    const reading = heard.get(snapshot.id);
    const button = make("button", "#" + index, map);
    button.type = "button";
    button.classList.toggle("heard", !!reading);
    const detail = reading ? `heard · ${reading.rows} rows` : "no matching row";
    button.title = date(snapshot.captured_at) + " · " + detail;
    button.setAttribute("aria-label", `Snapshot ${index}, ${button.title}`);
    button.addEventListener("click", () => selectSnapshot(snapshot).catch(report));
  });
  byId("name-history-note").textContent = "Strongest saved RSSI in each matching snapshot (dBm). The app exports the latest reading for each row.";
  draw();
}

async function loadNames() {
  const generation = ++nameRequest;
  const type = byId("signal-type").value;
  const params = new URLSearchParams({
    q: byId("name-search").value.trim(), view: byId("signal-view").value,
    type, snapshot: selected ?? "", scope: byId("signal-scope").value
  });
  const filter = Object.fromEntries(params);
  params.set("page", inventoryPage);
  const result = await request("/api/inventory?" + params);
  if (generation !== nameRequest) return;
  inventoryPage = result.page;
  inventoryItems = result.items;
  inventoryTotal = result.total;
  inventoryFilter = filter;
  const select = byId("signal-type");
  select.replaceChildren();
  make("option", "All types", select).value = "";
  const categories = new Set(Object.keys(result.types));
  if (type) categories.add(type);
  for (const category of [...categories].sort()) {
    make("option", `${category} (${result.types[category] || 0})`, select).value = category;
  }
  select.value = type;
  byId("inventory-count").textContent = result.total ? `${number(result.total)} matching names` : "";
  byId("inventory-previous").disabled = inventoryPage === 0;
  byId("inventory-next").disabled = (inventoryPage + 1) * 100 >= result.total;
  renderInventoryRows();
}

const signalKey = (item) => JSON.stringify([item.radio, item.name_key]);

function updateBulkControls() {
  const count = selectAllMatching ? inventoryTotal : signalSelection.size;
  const pageSelected = inventoryItems.filter((item) => signalSelection.has(signalKey(item))).length;
  const pageToggle = byId("select-page");
  pageToggle.checked = selectAllMatching || (inventoryItems.length > 0 && pageSelected === inventoryItems.length);
  pageToggle.indeterminate = !selectAllMatching && pageSelected > 0 && pageSelected < inventoryItems.length;
  pageToggle.disabled = bulkSaving || selectAllMatching || !inventoryItems.length;
  byId("select-matching").disabled = bulkSaving || !inventoryTotal || selectAllMatching || !inventoryFilter;
  for (const id of ["clear-selection", "bulk-known", "bulk-ignore"]) byId(id).disabled = bulkSaving || !count;
  byId("selection-count").textContent = selectAllMatching
    ? `All ${number(count)} matching names selected`
    : count ? `${number(count)} selected` : "";
}

function renderInventoryRows() {
  tableRows("names", inventoryItems.map((item) => {
    const check = make("input");
    check.type = "checkbox";
    check.checked = selectAllMatching || signalSelection.has(signalKey(item));
    check.disabled = selectAllMatching || bulkSaving;
    check.setAttribute("aria-label", "Select " + (item.alias || item.name) + " on " + radioName[item.radio]);
    check.addEventListener("change", () => {
      if (check.checked) signalSelection.set(signalKey(item), { name: item.name, radio: item.radio });
      else signalSelection.delete(signalKey(item));
      updateBulkControls();
    });
    const button = make("button", item.alias || item.name);
    button.type = "button";
    button.className = "name-link";
    button.addEventListener("click", () => showName(item).catch(report));
    return [check, button, [item.type, item.new ? "New in selected snapshot" : ""], radioName[item.radio], number(item.snapshots),
      item.strongest === null ? "—" : item.strongest + " dBm", date(item.latest_snapshot)];
  }), "No named broadcasts match this search.");
  updateBulkControls();
}

function clearSelection() {
  selectAllMatching = false;
  signalSelection.clear();
}

function resetInventory() {
  nameRequest++;
  inventoryPage = 0;
  clearSelection();
  inventoryFilter = null;
  inventoryItems = [];
  inventoryTotal = 0;
  renderInventoryRows();
}

async function saveBulk(state) {
  if (bulkSaving) return;
  const count = selectAllMatching ? inventoryTotal : signalSelection.size;
  if (!count) return;
  if (selectAllMatching && !window.confirm(`Mark all ${number(count)} matching names as ${state}?`)) return;
  const selection = selectAllMatching
    ? { filters: inventoryFilter }
    : { signals: Array.from(signalSelection.values()) };
  bulkSaving = true;
  renderInventoryRows();
  try {
    const result = await request("/api/signal-bulk", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ state, ...selection })
    });
    clearSelection();
    byId("bulk-status").textContent = `${number(result.updated)} updated.`;
    await loadNames();
  } catch (error) {
    byId("bulk-status").textContent = error.message;
  } finally {
    bulkSaving = false;
    renderInventoryRows();
  }
}

function report(error) { byId("import-status").textContent = error.message; }

async function refresh(preferred) {
  const [items, stats] = await Promise.all([request("/api/snapshots"), request("/api/archive-stats")]);
  snapshots = items;
  document.dispatchEvent(new Event("archive-snapshots-changed"));
  const receiver = byId("archive-map-sensor");
  const previous = receiver.value;
  const sources = new Map(snapshots.map((item) => [
    item.sensor_id || (item.source_name === "Android export" ? "android" : "legacy"),
    item.source_name || "Earlier imports"
  ]));
  receiver.replaceChildren(new Option("All receivers", ""), ...Array.from(sources, ([key, label]) => new Option(label, key)));
  receiver.value = sources.has(previous) ? previous : "";
  archiveReception.load({ scope: "archive", sensor: receiver.value });
  for (const [id, value] of [
    ["snapshot-count", snapshots.length],
    ["row-count", stats.observations], ["address-count", stats.addresses], ["sample-count", stats.samples]
  ]) byId(id).textContent = number(value);
  const coverage = stats.observations ? Math.round(100 * stats.classified / stats.observations) : 0;
  byId("archive-coverage").textContent = `${number(stats.classified)} classified (${coverage}%) · ${number(stats.observations - stats.classified)} unknown · ${number(stats.address_missing)} rows without a usable address`;
  byId("archive-visibility").textContent = `At export · ${number(stats.visible)} visible · ${number(stats.hidden)} hidden · ${number(stats.followed_hidden)} followed but hidden · ${number(stats.visibility_unknown)} without visibility metadata`;
  const snapshot = snapshots.find((item) => item.id === preferred) || snapshots[0];
  if (snapshot) await selectSnapshot(snapshot);
  else if (byId("inventory").open) await loadNames();
  renderSnapshots();
  draw();
}

byId("files").addEventListener("change", async (event) => {
  const input = event.currentTarget;
  const files = Array.from(input.files);
  if (!files.length) return;
  input.disabled = true;
  byId("import-status").textContent = "Importing…";
  let imported = 0, duplicates = 0, triaged = 0, latest;
  const errors = [];
  for (const file of files) {
    try {
      const result = await request("/api/snapshots", {
        method: "POST", body: file,
        headers: { "Content-Type": "text/csv", "X-Filename": file.name.replace(/[^ -~]/g, "_") }
      });
      if (result.duplicate) duplicates++;
      else { imported++; latest = result.id; triaged += result.triaged || 0; }
    } catch (error) { errors.push(file.name + " — " + error.message); }
  }
  input.value = "";
  input.disabled = false;
  byId("import-status").textContent = [
    `${imported} imported`, `${duplicates} duplicates`, `${triaged} signals handled by rules`, ...errors
  ].join(" · ");
  refresh(latest).catch(report);
});
byId("snapshot-search").addEventListener("input", renderSnapshots);
byId("archive-map-sensor").addEventListener("change", (event) => archiveReception.load({ scope: "archive", sensor: event.target.value }));
for (const id of ["reading-radio", "reading-type", "reading-category", "reading-confidence", "reading-rule", "reading-sort"]) {
  byId(id).addEventListener("change", () => { page = 0; renderReadings(); });
}
byId("reading-search").addEventListener("input", () => { page = 0; renderReadings(); });
byId("reset-reading-filters").addEventListener("click", () => {
  for (const id of ["reading-search", "reading-radio", "reading-type", "reading-category", "reading-confidence", "reading-rule"]) byId(id).value = "";
  byId("reading-sort").value = "strongest";
  const muted = byId("show-phone-muted");
  muted.checked = false;
  muted.dispatchEvent(new Event("change"));
});
for (const element of document.querySelectorAll(".details-panel, .timeline-panel, #inventory")) {
  element.addEventListener("toggle", () => {
    if (!element.open) return;
    draw();
    if (element.id === "inventory") loadNames().catch(report);
  });
}
for (const link of document.querySelectorAll('nav a[href="#inventory"], nav a[href="#rule-center"]')) {
  link.addEventListener("click", () => { document.querySelector(link.getAttribute("href")).open = true; });
}
byId("show-phone-muted").addEventListener("change", () => {
  page = 0;
  renderReadings();
  if (selected !== null) {
    byId("reset-snapshot-map").hidden = true;
    snapshotReception.load({ snapshot: selected, muted: byId("show-phone-muted").checked ? "1" : "0" });
  }
});
byId("reset-snapshot-map").addEventListener("click", () => {
  byId("reset-snapshot-map").hidden = true;
  snapshotReception.load({ snapshot: selected, muted: byId("show-phone-muted").checked ? "1" : "0" });
});
byId("previous").addEventListener("click", () => { page--; renderReadings(); });
byId("next").addEventListener("click", () => { page++; renderReadings(); });
let searchTimer;
byId("name-search").addEventListener("input", () => {
  clearTimeout(searchTimer);
  resetInventory();
  searchTimer = setTimeout(() => loadNames().catch(report), 180);
});
for (const id of ["signal-view", "signal-type"]) {
  byId(id).addEventListener("change", () => { resetInventory(); loadNames().catch(report); });
}
byId("signal-scope").addEventListener("change", () => {
  const isArchive = byId("signal-scope").value === "archive";
  const view = byId("signal-view");
  view.querySelector('option[value="new"]').disabled = isArchive;
  if (isArchive && view.value === "new") view.value = "review";
  resetInventory();
  loadNames().catch(report);
});
byId("select-page").addEventListener("change", (event) => {
  for (const item of inventoryItems) {
    if (event.currentTarget.checked) signalSelection.set(signalKey(item), { name: item.name, radio: item.radio });
    else signalSelection.delete(signalKey(item));
  }
  renderInventoryRows();
});
byId("select-matching").addEventListener("click", () => {
  signalSelection.clear();
  selectAllMatching = true;
  renderInventoryRows();
});
byId("clear-selection").addEventListener("click", () => { clearSelection(); renderInventoryRows(); });
byId("bulk-known").addEventListener("click", () => saveBulk("known"));
byId("bulk-ignore").addEventListener("click", () => saveBulk("ignored"));
byId("inventory-previous").addEventListener("click", () => { inventoryPage--; loadNames().catch(report); });
byId("inventory-next").addEventListener("click", () => { inventoryPage++; loadNames().catch(report); });
byId("signal-edit").addEventListener("submit", async (event) => {
  event.preventDefault();
  const item = activeSignal;
  if (!item) return;
  const button = event.submitter;
  if (button) button.disabled = true;
  try {
    const result = await request("/api/signal-label", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: item.name, radio: item.radio, alias: byId("signal-alias").value, state: byId("signal-state").value
      })
    });
    if (item === activeSignal) {
      Object.assign(item, result);
      byId("name-history-title").textContent = (item.alias || item.name) + " · " + radioName[item.radio];
      byId("signal-status").textContent = "Saved.";
    }
    await loadNames();
  } catch (error) {
    byId("signal-status").textContent = error.message;
  } finally {
    if (button) button.disabled = false;
  }
});
window.addEventListener("resize", draw);

function postRule(path, payload) {
  return request(path, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload)
  });
}

async function loadRules() {
  const data = await request("/api/triage-rules");
  const type = byId("rule-type");
  const selectedType = type.value;
  type.replaceChildren();
  for (const category of data.types) make("option", category, type).value = category;
  if (data.types.includes(selectedType)) type.value = selectedType;
  else if (data.types.includes("Printer")) type.value = "Printer";
  const list = byId("rule-list");
  list.replaceChildren();
  byId("rules-apply").disabled = !data.rules.length;
  for (const rule of data.rules) {
    const row = make("div", undefined, list);
    row.className = "rule-entry";
    const match = rule.field === "type" ? rule.value :
      `${rule.field === "regex" ? "Name matches" : "Name contains"} “${rule.value}”`;
    make("span", `${match} → ${rule.state === "ignored" ? "Ignore" : "Mark Known"}`, row);
    const remove = make("button", "Remove", row);
    remove.className = "name-link";
    remove.type = "button";
    remove.addEventListener("click", async () => {
      remove.disabled = true;
      try {
        await postRule("/api/triage-rules", { remove: rule.id });
        await loadRules();
        byId("rule-status").textContent = "Rule removed. Previous labels remain in the inventory.";
      } catch (error) {
        byId("rule-status").textContent = error.message;
        remove.disabled = false;
      }
    });
  }
}

byId("rule-field").addEventListener("change", () => {
  const field = byId("rule-field").value;
  for (const option of ["name", "type", "regex"]) {
    byId(`rule-${option}-field`).hidden = field !== option;
  }
});

byId("rule-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const field = byId("rule-field").value;
  const input = byId(`rule-${field}`);
  const value = input.value.trim();
  if (!value) {
    byId("rule-status").textContent = "Enter text to match or choose a device type.";
    return;
  }
  if (event.submitter) event.submitter.disabled = true;
  try {
    const result = await postRule("/api/triage-rules", { field, value, state: byId("rule-action").value });
    if (field !== "type" && result.created) input.value = "";
    await loadRules();
    byId("rule-status").textContent = result.created ? "Rule saved for future imports." : "That rule already exists.";
  } catch (error) {
    byId("rule-status").textContent = error.message;
  } finally {
    if (event.submitter) event.submitter.disabled = false;
  }
});

byId("rules-apply").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    const result = await postRule("/api/triage-rules/apply", {});
    resetInventory();
    await loadNames();
    byId("rule-status").textContent = `${number(result.updated)} existing signals labeled.`;
  } catch (error) {
    byId("rule-status").textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

async function loadPhoneRules() {
  const rules = await request("/api/phone-rules");
  byId("phone-rule-summary").textContent = `Phone rules (${number(rules.length)})`;
  const list = byId("phone-rule-list");
  list.replaceChildren();
  for (const rule of rules) {
    const field = {
      NAME: rule.exact ? "Exact name" : "Name contains", NAME_REGEX: "Name matches regex",
      UNNAMED_BLE: "No BLE broadcast name", UNNAMED_WIFI: "No Wi-Fi network name", WIFI_ADDRESS: "Wi-Fi address",
      BLUETOOTH_ADDRESS: "Bluetooth address", BLE_COMPANY: "BLE company ID", BLE_SERVICE: "BLE service UUID"
    }[rule.field];
    make("p", [rule.mute ? "Mute" : "Watch", rule.label, radioName[rule.radio] || "Any radio",
      field, rule.value].filter(Boolean).join(" · "), list);
  }
}

function showReading(row, open = false) {
  activeReading = row;
  const dialog = byId("reading-detail");
  byId("reading-detail-title").textContent = row.name || "Unnamed signal";
  const meta = byId("reading-detail-meta");
  meta.replaceChildren();
  for (const [label, value] of [
    ["Address", row.address], ["Radio", radioName[row.radio]],
    ["Signal", row.rssi === null ? "Unavailable" : row.rssi + " dBm"], ["Sample count", number(row.samples)],
    ["Device type", row.type], ["Equipment hint", row.hint],
    ["Manufacturer", row.classification?.manufacturer], ["Category", row.classification?.category],
    ["Subcategory", row.classification?.subcategory], ["Confidence", row.classification?.confidence],
    ["Visibility at export", [row.export_visibility, row.export_visibility_reason].filter(Boolean).join(" · ")],
    ["Followed at export", row.export_followed === "true" ? "Yes" : row.export_followed === "false" ? "No" : ""],
    ["Matched rule", row.classification ? `${row.classification.rule} · ${row.classification.source}` : ""]
  ]) {
    if (!value) continue;
    make("dt", label, meta);
    make("dd", value, meta);
  }
  const rules = byId("reading-detail-rules");
  rules.replaceChildren();
  for (const [scope, value] of [["name", row.name], ["address", row.address]]) {
    if (!value) continue;
    const box = make("div", undefined, rules);
    const exact = row.rule_actions?.[scope];
    make("strong", scope === "name" ? "Exact name" : "Exact address", box);
    if (exact) make("small", `${exact.action === "mute" ? "Muted" : "Watched"} · ${exact.origin === "dashboard" ? "Dashboard rule" : "Imported phone rule"}`, box);
    const actions = make("div", undefined, box);
    actions.className = "pager";
    for (const mute of [false, true]) {
      const action = mute ? "mute" : "watch";
      const button = make("button", `${mute ? "Mute" : "Watch"} ${scope}`, actions);
      button.type = "button";
      button.disabled = exact?.action === action;
      const field = scope === "name" ? "NAME" : row.radio === "WIFI" ? "WIFI_ADDRESS" : "BLUETOOTH_ADDRESS";
      button.addEventListener("click", () => savePhoneExport(
        { radio: row.radio, field, value, label: row.name || value, mute }, byId("reading-detail-status"), button
      ));
    }
  }
  const links = byId("reading-detail-links");
  links.replaceChildren();
  if (row.address) {
    const button = make("button", "Map this address", links);
    button.type = "button";
    button.addEventListener("click", () => {
      dialog.close();
      byId("reset-snapshot-map").hidden = false;
      snapshotReception.load({ address: row.address, radio: row.radio,
        muted: byId("show-phone-muted").checked || row.phone_state === "ignored" ? "1" : "0" });
      byId("snapshot-reception").scrollIntoView({ block: "start" });
    });
    if (row.radio === "WIFI") {
      const lookup = make("button", "Look up in WiGLE", links);
      lookup.type = "button";
      lookup.addEventListener("click", () => showWiGLELookup(row.address, lookup));
    }
  }
  if (row.name) {
    const button = make("button", "Compare across uploads", links);
    button.type = "button";
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        const payload = await request("/api/inventory?" + new URLSearchParams({ q: row.name, view: "all" }));
        const matching = payload.items.find((item) => item.radio === row.radio && item.name.toLowerCase() === row.name.toLowerCase());
        byId("inventory").open = true;
        await showName(matching || { name: row.name, radio: row.radio, alias: "", type: row.type,
          evidence: row.hint, state: row.phone_state || "review" });
        dialog.close();
        byId("name-detail").scrollIntoView({ block: "start" });
      } catch (error) {
        byId("reading-detail-status").textContent = error.message;
      } finally {
        button.disabled = false;
      }
    });
  }
  if (open && !dialog.open) dialog.showModal();
}

async function showWiGLELookup(address, button) {
  const status = byId("reading-detail-status");
  button.disabled = true;
  status.textContent = "Looking up this Wi-Fi address in WiGLE…";
  try {
    const result = await postRule("/api/wigle/lookup", { address });
    if (activeReading?.address !== address || !byId("reading-detail").open) return;
    if (!result.found) {
      status.textContent = "WiGLE has no exact match for this address.";
      return;
    }
    const details = ["WiGLE historical estimate", result.ssid, result.last_seen && "Last seen " + result.last_seen];
    status.textContent = details.filter(Boolean).join(" · ");
    if (result.latitude !== null && result.longitude !== null) {
      const { latitude, longitude } = result;
      const link = make("a", "Open historical location", status);
      link.href = `https://www.openstreetmap.org/?mlat=${latitude}&mlon=${longitude}#map=16/${latitude}/${longitude}`;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      status.insertBefore(document.createTextNode(" · "), link);
    }
  } catch (error) {
    if (activeReading?.address === address) status.textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

async function refreshRuleState() {
  archiveReception.load();
  const snapshotId = selected;
  if (snapshotId !== null) {
    const rows = await request("/api/snapshots/" + snapshotId);
    if (selected !== snapshotId) return;
    readings = rows;
    renderReadings();
    if (byId("reading-detail").open && activeReading) {
      const current = rows.find((row) => row.radio === activeReading.radio &&
        (activeReading.address ? row.address === activeReading.address : row.name === activeReading.name));
      if (current) showReading(current);
    }
    snapshotReception.load();
  }
  if (byId("inventory").open) await loadNames();
}

async function savePhoneExport(rule, status, button) {
  button.disabled = true;
  try {
    const result = await postRule("/api/phone-export", rule);
    status.textContent = {
      removed: "Rule removed from future downloads.",
      already_dashboard: "This exact rule is already queued.",
      already_phone: "This exact rule is already in the imported phone rules.",
      queued: `${rule.mute ? "Mute" : "Watch"} saved. It will be included in the next rules download.`
    }[result.status];
    resetInventory();
    await Promise.all([loadPhoneExport(), refreshRuleState()]);
  } catch (error) {
    status.textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

async function loadPhoneExport() {
  phoneExport = await request("/api/phone-export");
  const rules = phoneExport.rules;
  byId("phone-export-summary").textContent = `Rules to send to your phone (${number(rules.length)})`;
  byId("phone-export-download").disabled = !rules.length;
  const list = byId("phone-export-list");
  list.replaceChildren();
  for (const rule of rules) {
    const row = make("div", undefined, list);
    row.className = "rule-entry";
    make("span", `${rule.mute ? "Mute" : "Watch"} · ${radioName[rule.radio]} · ${rule.value}`, row);
    const button = make("button", "Remove", row);
    button.className = "name-link";
    button.type = "button";
    button.addEventListener("click", () => savePhoneExport({ ...rule, remove: true },
      byId("phone-export-status"), button));
  }
}

for (const mute of [false, true]) {
  const button = byId(mute ? "mute-name-on-phone" : "watch-name-on-phone");
  button.addEventListener("click", () => {
    if (!activeSignal) return;
    const { radio, name, alias } = activeSignal;
    savePhoneExport({ radio, field: "NAME", value: name, label: alias || name, mute },
      byId("signal-status"), button);
  });
}

byId("phone-export-download").addEventListener("click", () => {
  if (!phoneExport?.rules.length) return;
  const file = new Blob([JSON.stringify(phoneExport, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(file);
  const download = make("a");
  download.href = url;
  download.download = "wireless-dashboard-rules.json";
  download.click();
  setTimeout(() => URL.revokeObjectURL(url), 1_000);
});

byId("phone-rules-file").addEventListener("change", async (event) => {
  const input = event.currentTarget;
  const [file] = input.files;
  if (!file) return;
  const status = byId("import-status");
  input.disabled = true;
  status.textContent = "Importing phone rules…";
  try {
    const result = await request("/api/phone-rules", {
      method: "POST", body: file, headers: { "Content-Type": "application/json" }
    });
    status.textContent = `Imported ${number(result.muted)} mutes and ${number(result.watched)} watches.`;
    resetInventory();
    await Promise.all([loadPhoneRules(), refresh(selected)]);
  } catch (error) {
    status.textContent = error.message;
  } finally {
    input.value = "";
    input.disabled = false;
  }
});

function showDashboardPage() {
  const mapPage = location.hash === "#map";
  document.body.classList.toggle("map-view", mapPage);
  byId("map").hidden = !mapPage;
  if (mapPage) {
    window.scrollTo(0, 0);
    archiveReception.resize();
  } else {
    snapshotReception.resize();
    signalReception.resize();
    draw();
  }
}

window.addEventListener("hashchange", showDashboardPage);
showDashboardPage();
renderReadings();
refresh().catch(report);
loadRules().catch((error) => { byId("rule-status").textContent = error.message; });
loadPhoneRules().catch((error) => { byId("phone-rule-status").textContent = error.message; });
loadPhoneExport().catch((error) => { byId("phone-export-status").textContent = error.message; });
