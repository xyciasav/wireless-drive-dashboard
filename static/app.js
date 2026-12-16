const byId = (id) => document.getElementById(id);
const number = (value) => Number(value).toLocaleString();
const date = (value) => new Date(value).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
const radioName = { WIFI: "Wi-Fi", BLE: "Bluetooth LE", CLASSIC: "Classic" };
const colors = { wifi: "#78aaff", ble: "#79d9c8", classic: "#f0ba90" };
let snapshots = [];
let readings = [];
let selected = null;
let detailRequest = 0;
let page = 0;
const pageSize = 100;
let nameHistory = [];
let historyRequest = 0;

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
    cells.forEach((cell) => {
      if (cell instanceof HTMLElement) {
        make("td", undefined, row).append(cell);
      } else if (Array.isArray(cell)) {
        const field = make("td", cell[0], row);
        if (cell[1]) make("small", cell[1], field);
      } else make("td", cell, row);
    });
  }
  if (!rows.length) {
    const row = make("tr", undefined, target);
    const cell = make("td", empty, row);
    cell.colSpan = 6;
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
  const filtered = readings.filter((row) => [row.name, row.radio, radioName[row.radio], row.hint]
    .some((field) => field.toLowerCase().includes(query)));
  const start = page * pageSize;
  byId("previous").disabled = page === 0;
  byId("next").disabled = start + pageSize >= filtered.length;
  byId("reading-count").textContent = filtered.length ? `Rows ${number(start + 1)}–${number(Math.min(start + pageSize, filtered.length))} of ${number(filtered.length)} · RSSI in dBm` : "";
  tableRows("readings", filtered.slice(start, start + pageSize).map((row) => [
    [row.name || "Unnamed or redacted", row.hint], radioName[row.radio], row.rssi ?? "—",
    row.age + " s", number(row.samples)
  ]), "No matching readings.");
}

function renderSnapshots() {
  const list = byId("snapshots");
  list.replaceChildren();
  if (!snapshots.length) make("p", "Your imported drives will appear here.", list);
  snapshots.forEach((row, index) => {
    const button = make("button", "#" + (snapshots.length - index) + " · " + date(row.captured_at), list);
    button.type = "button";
    button.setAttribute("aria-pressed", String(row.id === selected));
    make("small", `${number(row.total)} rows · ${row.time_source === "upload" ? "Upload time" : "Export time"}`, button);
    button.addEventListener("click", () => selectSnapshot(row).catch(report));
  });
}

async function selectSnapshot(snapshot) {
  const generation = ++detailRequest;
  selected = snapshot.id;
  renderSnapshots();
  const rows = await request("/api/snapshots/" + snapshot.id);
  if (generation !== detailRequest) return;
  readings = rows;
  page = 0;
  byId("snapshot-title").textContent = date(snapshot.captured_at);
  byId("snapshot-meta").textContent = snapshot.filename + " · Last readings by signal strength";
  renderReadings();
  draw();
}

let nameRequest = 0;
async function showName(item) {
  const generation = ++historyRequest;
  const query = new URLSearchParams({ name: item.name, radio: item.radio });
  const points = await request("/api/name-history?" + query);
  if (generation !== historyRequest) return;
  nameHistory = points.reverse().map((point) => ({
    ...point, ordinal: snapshots.length - snapshots.findIndex((snapshot) => snapshot.id === point.id)
  }));
  byId("name-detail").hidden = false;
  byId("name-history-title").textContent = item.name + " · " + radioName[item.radio];
  byId("name-history-note").textContent = "Strongest saved RSSI in each matching snapshot (dBm). The app exports the latest reading for each row.";
  draw();
}

async function loadNames() {
  const generation = ++nameRequest;
  const query = byId("name-search").value.trim();
  const names = await request("/api/names?q=" + encodeURIComponent(query));
  if (generation !== nameRequest) return;
  tableRows("names", names.map((item) => {
    const button = make("button", item.name);
    button.type = "button";
    button.className = "name-link";
    button.addEventListener("click", () => showName(item).catch(report));
    return [button, radioName[item.radio], number(item.snapshots), number(item.rows),
      item.strongest === null ? "—" : item.strongest + " dBm", date(item.latest_snapshot)];
  }), "No named broadcasts match this search.");
}

function report(error) { byId("import-status").textContent = error.message; }

async function refresh(preferred) {
  snapshots = await request("/api/snapshots");
  for (const [id, value] of [
    ["snapshot-count", snapshots.length],
    ["row-count", snapshots.reduce((sum, item) => sum + item.total, 0)],
    ["hint-count", snapshots.reduce((sum, item) => sum + item.hints, 0)]
  ]) byId(id).textContent = number(value);
  const snapshot = snapshots.find((item) => item.id === preferred) || snapshots[0];
  await Promise.all([snapshot ? selectSnapshot(snapshot) : Promise.resolve(), loadNames()]);
  renderSnapshots();
  draw();
}

byId("files").addEventListener("change", async (event) => {
  const input = event.currentTarget;
  const files = Array.from(input.files);
  if (!files.length) return;
  input.disabled = true;
  byId("import-status").textContent = "Importing…";
  let imported = 0, duplicates = 0, latest;
  const errors = [];
  for (const file of files) {
    try {
      const result = await request("/api/snapshots", {
        method: "POST", body: file,
        headers: { "Content-Type": "text/csv", "X-Filename": file.name.replace(/[^ -~]/g, "_") }
      });
      if (result.duplicate) duplicates++;
      else { imported++; latest = result.id; }
    } catch (error) { errors.push(file.name + " — " + error.message); }
  }
  input.value = "";
  input.disabled = false;
  byId("import-status").textContent = [
    `${imported} imported`, `${duplicates} duplicates`, ...errors
  ].join(" · ");
  refresh(latest).catch(report);
});
byId("reading-search").addEventListener("input", () => { page = 0; renderReadings(); });
byId("previous").addEventListener("click", () => { page--; renderReadings(); });
byId("next").addEventListener("click", () => { page++; renderReadings(); });
let searchTimer;
byId("name-search").addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => loadNames().catch(report), 180);
});
window.addEventListener("resize", draw);
renderReadings();
refresh().catch(report);
