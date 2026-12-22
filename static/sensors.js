(() => {
  const unlock = byId("sensor-unlock");
  const form = byId("sensor-form");
  const select = byId("sensor-select");
  const actions = byId("sensor-actions");
  const message = byId("sensor-message");
  const overview = byId("sensor-overview");
  const settings = byId("sensor-settings");
  const settingsButton = byId("sensor-settings-button");
  const history = byId("sensor-signal-history");
  const historyChart = byId("sensor-history-chart");
  let historyPoints = [];
  let token = "";
  let sensors = [];
  let latest = null;

  const defaults = { name: "RF-Sensor-01", type: "mikrotik", host: "10.0.0.140",
    protocol: "api", port: 8728, username: "rf-collector", interface: "wlan1", duration: 5, interval: 60 };

  async function refreshOverview() {
    try {
      const entries = await request("/api/sensor-status");
      overview.replaceChildren();
      if (!entries.length) make("p", "No sensors configured.", overview);
      for (const sensor of entries) {
        const detail = [sensor.collection_status];
        if (sensor.last_scan) detail.push(`Last scan ${new Date(sensor.last_scan).toLocaleString()}`);
        const row = make("article", undefined, overview);
        row.className = "sensor-card";
        const title = make("div", undefined, row);
        title.className = "sensor-head";
        make("strong", sensor.name, title);
        const state = make("small", sensor.state, title);
        state.className = sensor.state === "Connection verified" ? "sensor-state-ok" :
          sensor.state === "Connection test failed" ? "sensor-state-error" : "";
        if (sensor.model) make("small", sensor.model, row);
        make("small", detail.filter(Boolean).join(" · "), row);
      }
    } catch {
      overview.textContent = "Sensor status is temporarily unavailable.";
    }
  }

  refreshOverview();
  window.setInterval(() => { if (!document.hidden) refreshOverview(); }, 15000);

  function call(data) {
    const headers = { Authorization: "Bearer " + token };
    if (!data) return request("/api/sensor-admin", { headers });
    headers["Content-Type"] = "application/json";
    return request("/api/sensor-admin", { method: "POST", headers, body: JSON.stringify(data) });
  }

  function show(report) {
    const result = report || {};
    const row = (key) => result.checks?.[key]?.rows?.[0] || {};
    const resource = row("resource");
    const summary = byId("sensor-summary");
    summary.replaceChildren();
    const localTime = (value) => value ? new Date(value).toLocaleString() : null;
    const mib = (value) => value == null ? null : `${Math.round(Number(value) / 1048576)} MiB`;
    for (const [label, value] of [
      ["Connection", result.error || (result.last_connection ? "Verified" : "Awaiting test")],
      ["RouterOS", resource.version], ["Firmware", row("firmware")["current-firmware"]],
      ["Uptime", resource.uptime], ["Free storage", mib(resource["free-hdd-space"])],
      ["Free memory", mib(resource["free-memory"])],
      ["CPU", resource["cpu-load"] == null ? null : `${resource["cpu-load"]}%`],
      ["Last connection", localTime(result.last_connection)], ["Last scan", localTime(result.last_scan)],
      ["Scan replies", result.observations], ["Repeated replies", result.repeated_rows]
    ]) {
      if (value == null) continue;
      const metric = make("div", undefined, summary);
      make("dt", label, metric);
      make("dd", String(value), metric);
    }
    const panel = byId("sensor-report");
    panel.textContent = Object.keys(result).length ? JSON.stringify(result, null, 2) : "No diagnostics yet.";
    panel.className = "sensor-report";
  }

  function showSettings(open) {
    settings.hidden = !open;
    settingsButton.setAttribute("aria-expanded", String(open));
    settingsButton.textContent = open ? "Hide settings" : "Edit settings";
  }

  async function selectSensor() {
    const sensor = sensors.find((item) => item.id === select.value);
    for (const field of form.elements) {
      if (field.type === "checkbox") field.checked = (sensor || defaults)[field.name] === true;
      else if (field.name) field.value = (sensor || defaults)[field.name] ?? "";
    }
    form.elements.password.placeholder = sensor ? "Leave blank to keep saved password" : "";
    actions.hidden = !sensor;
    show(sensor?.status);
    showLatest(null);
    settingsButton.hidden = !sensor;
    showSettings(!sensor);
    if (!sensor) return;
    byId("sensor-schedule-note").textContent = sensor.protocol === "api"
      ? "Scheduled collection requires a verified API-SSL connection."
      : `${sensor.collection_status} · Scan interval ${sensor.interval} seconds`;
    const result = await call({ action: "latest", id: sensor.id });
    if (select.value === sensor.id) showLatest(result);
  }

  function showLatest(result) {
    latest = result;
    history.hidden = true;
    historyPoints = [];
    actions.querySelector('[data-action="archive"]').disabled =
      !latest?.capture?.readings.length || Boolean(latest.snapshot_id);
    const panel = byId("sensor-latest");
    panel.replaceChildren();
    const capture = result?.capture;
    if (!capture) {
      make("p", "Run a test scan to see nearby Wi‑Fi readings here.", panel);
      return;
    }
    const mode = capture.collection_mode === "manual-diagnostic" ? "Test scan" : "Collector scan";
    make("p", `${capture.readings.length} observations · ${mode} · ${new Date(capture.ended_at).toLocaleString()}`, panel);
    if (result.snapshot_id) make("p", `Archived as snapshot #${result.snapshot_id}. Refresh Snapshots to view it.`, panel);
    const channels = new Map();
    for (const reading of capture.readings) {
      if (reading.frequency_mhz != null) {
        channels.set(reading.frequency_mhz, (channels.get(reading.frequency_mhz) || 0) + 1);
      }
    }
    if (channels.size) {
      const busy = [...channels].sort((a, b) => b[1] - a[1] || a[0] - b[0]).slice(0, 5);
      make("p", "Most networks seen by frequency · " + busy.map(([frequency, count]) =>
        `${frequency} MHz (${count})`).join(" · "), panel).className = "note";
    }
    const wrap = make("div", undefined, panel);
    wrap.className = "table-wrap";
    wrap.tabIndex = 0;
    wrap.setAttribute("aria-label", "Wi-Fi observations");
    const table = make("table", undefined, wrap);
    const heading = make("tr", undefined, make("thead", undefined, table));
    for (const title of ["SSID", "BSSID", "Channel", "RSSI", "Noise", "SNR", "History"]) make("th", title, heading);
    const body = make("tbody", undefined, table);
    for (const reading of capture.readings) {
      const row = make("tr", undefined, body);
      for (const value of [reading.ssid || "Blank SSID", reading.address, reading.channel, reading.sig, reading.nf, reading.snr]) {
        make("td", value ?? "Unavailable", row);
      }
      const cell = make("td", undefined, row);
      if (reading.frequency_mhz == null) {
        cell.textContent = "Frequency unavailable";
        continue;
      }
      const button = make("button", "View", cell);
      button.type = "button";
      button.setAttribute("aria-label", `View history for ${reading.ssid || reading.address} at ${reading.frequency_mhz} MHz`);
      button.addEventListener("click", () => work(async () => {
        const id = select.value;
        const { points } = await call({ action: "history", id, address: reading.address, frequency: reading.frequency_mhz });
        if (id === select.value) showHistory(reading, points);
        return "";
      }));
    }
  }

  function drawHistory() {
    if (history.hidden || historyChart.hidden || !historyPoints.length) return;
    const width = historyChart.clientWidth;
    const height = historyChart.clientHeight;
    if (!width || !height) return;
    const scale = window.devicePixelRatio || 1;
    historyChart.width = width * scale;
    historyChart.height = height * scale;
    const ctx = historyChart.getContext("2d");
    ctx.scale(scale, scale);
    const data = historyPoints;
    const values = data.flatMap((point) => [point.rssi, point.noise]).filter(Number.isFinite);
    const low = Math.floor(Math.min(...values) / 10) * 10 - 5;
    const high = Math.ceil(Math.max(...values) / 10) * 10 + 5;
    const first = Date.parse(data[0].captured_at);
    const span = Date.parse(data.at(-1).captured_at) - first;
    const x = (point) => span ? 50 + (width - 65) * (Date.parse(point.captured_at) - first) / span : width / 2;
    const y = (value) => 14 + (height - 36) * (high - value) / (high - low);
    ctx.font = "12px system-ui";
    ctx.fillStyle = "#b8c4d6";
    ctx.strokeStyle = "#354256";
    for (let i = 0; i <= 4; i++) {
      const value = high - (high - low) * i / 4;
      ctx.fillText(String(Math.round(value)), 4, y(value) + 4);
      ctx.beginPath(); ctx.moveTo(50, y(value)); ctx.lineTo(width - 15, y(value)); ctx.stroke();
    }
    const dateLabel = (point) => new Date(point.captured_at).toLocaleString([], {
      month: "short", day: "numeric", hour: "2-digit", minute: "2-digit"
    });
    ctx.fillText(dateLabel(data[0]), 50, height - 4);
    if (span && width >= 350) {
      ctx.textAlign = "right";
      ctx.fillText(dateLabel(data.at(-1)), width - 15, height - 4);
    }
    for (const [field, color] of [["rssi", "#8ab8ff"], ["noise", "#e9b587"]]) {
      ctx.fillStyle = color;
      for (const point of data) {
        if (!Number.isFinite(point[field])) continue;
        ctx.beginPath(); ctx.arc(x(point), y(point[field]), 3, 0, Math.PI * 2); ctx.fill();
      }
    }
  }

  function showHistory(reading, points) {
    history.hidden = false;
    historyPoints = points;
    const summary = byId("sensor-history-summary");
    summary.textContent = `${reading.ssid || reading.address} · ${reading.frequency_mhz} MHz · ` +
      (points.length ? `${points.length} archived scans · RSSI (blue), noise (amber), both in dBm` :
        "No archived readings at this frequency. Archive this scan to start a history.");
    const rows = byId("sensor-history-rows");
    rows.replaceChildren();
    historyChart.hidden = !points.some((point) => Number.isFinite(point.rssi) || Number.isFinite(point.noise));
    history.scrollIntoView({ block: "nearest" });
    if (!points.length) return;
    drawHistory();
    const table = make("table", undefined, rows);
    const head = make("tr", undefined, make("thead", undefined, table));
    for (const label of ["Scan time", "RSSI (dBm)", "Noise (dBm)", "SNR (dB)"]) make("th", label, head);
    const body = make("tbody", undefined, table);
    for (const point of [...points].reverse()) {
      const row = make("tr", undefined, body);
      for (const value of [new Date(point.captured_at).toLocaleString(), point.rssi, point.noise, point.snr]) {
        make("td", value ?? "Unavailable", row);
      }
    }
  }

  new ResizeObserver(drawHistory).observe(history);

  async function refresh(id) {
    sensors = await call();
    select.replaceChildren(new Option("Add sensor", ""), ...sensors.map((item) => new Option(item.name, item.id)));
    select.value = id === undefined ? sensors[0]?.id || "" : id;
    await selectSensor();
  }

  async function work(task) {
    const controls = [...document.querySelectorAll("#sensors button")];
    controls.forEach((button) => { button.disabled = true; });
    message.dataset.error = "false";
    message.textContent = "Working…";
    try {
      message.textContent = await task();
      await refreshOverview();
    } catch (error) {
      message.dataset.error = "true";
      message.textContent = error.message;
    } finally {
      controls.forEach((button) => { button.disabled = false; });
      actions.querySelector('[data-action="archive"]').disabled =
        !latest?.capture?.readings.length || Boolean(latest.snapshot_id);
      const sensor = sensors.find((item) => item.id === select.value);
      for (const action of ["collect", "start"]) {
        actions.querySelector(`[data-action="${action}"]`).disabled = sensor?.protocol !== "api-ssl";
      }
    }
  }

  unlock.addEventListener("submit", (event) => {
    event.preventDefault();
    token = unlock.elements.token.value;
    unlock.reset();
    work(async () => {
      await refresh();
      byId("sensor-controls").hidden = false;
      byId("sensor-access").hidden = true;
      return "";
    });
  });
  select.addEventListener("change", () => work(async () => { await selectSensor(); return ""; }));
  settingsButton.addEventListener("click", () => showSettings(settings.hidden));
  form.elements.protocol.addEventListener("change", () => {
    if ([8728, 8729].includes(Number(form.elements.port.value))) {
      form.elements.port.value = form.elements.protocol.value === "api" ? 8728 : 8729;
    }
  });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const payload = Object.fromEntries(new FormData(form));
    for (const key of ["port", "duration", "interval", "latitude", "longitude"]) {
      payload[key] = payload[key] === "" ? null : Number(payload[key]);
    }
    payload.id = select.value;
    payload.action = "save";
    payload.archive = form.elements.archive.checked;
    payload.automatic = sensors.find((item) => item.id === select.value)?.automatic ?? false;
    form.elements.password.value = "";
    work(async () => {
      const result = await call(payload);
      await refresh(result.id);
      return "Sensor saved.";
    });
  });
  actions.addEventListener("click", (event) => {
    const action = event.target.dataset.action;
    const id = select.value;
    if (!action || !id) return;
    if (action === "remove" && !window.confirm("Remove this sensor and its saved credentials?")) return;
    const filename = byId("sensor-filename").value;
    work(async () => {
      const result = await call({ action, id, filename, capture_id: latest?.capture?.id });
      if (action === "remove") {
        await refresh();
        return "Sensor removed.";
      }
      if (action === "latest") {
        showLatest(result);
        return "Latest collection loaded.";
      }
      if (action === "archive") {
        if (select.value === id) showLatest(await call({ action: "latest", id }));
        return `Saved to Snapshots as #${result.snapshot_id}.`;
      }
      if (["collect", "start", "pause"].includes(action)) {
        await refresh(id);
        return action === "pause" ? "Scheduled collection paused." : "Request saved for the collector.";
      }
      const sensor = sensors.find((item) => item.id === id);
      if (sensor) sensor.status = result;
      if (select.value === id) show(result);
      if (select.value === id && result.capture_id) {
        showLatest(await call({ action: "latest", id }));
        return "Test scan complete. The readings are ready to review or archive.";
      }
      return result.error || "Diagnostic complete. Open View diagnostics for the replies.";
    });
  });
})();
