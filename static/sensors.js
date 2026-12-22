(() => {
  const unlock = byId("sensor-unlock");
  const form = byId("sensor-form");
  const select = byId("sensor-select");
  const actions = byId("sensor-actions");
  const message = byId("sensor-message");
  const overview = byId("sensor-overview");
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
        const detail = [sensor.model, sensor.state, sensor.collection_status];
        if (sensor.last_scan) detail.push(`Last scan ${new Date(sensor.last_scan).toLocaleString()}`);
        if (sensor.observations != null) detail.push(`${sensor.observations} observation rows`);
        const row = make("p", undefined, overview);
        make("strong", sensor.name, row);
        row.append(" · " + detail.filter(Boolean).join(" · "));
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
    const format = (value) => value ?? "Unavailable";
    byId("sensor-summary").textContent = [
      result.error || (result.last_connection ? "Last connection successful" : "Awaiting connection test"),
      `Identity ${format(row("identity").name)}`, `Model ${format(row("firmware").model ?? resource["board-name"])}`,
      `RouterOS ${format(resource.version)}`, `Firmware ${format(row("firmware")["current-firmware"])}`,
      `Interfaces ${format(result.checks?.interfaces?.rows.map((item) => item.name).join(", "))}`,
      `Uptime ${format(resource.uptime)}`, `Free storage ${format(resource["free-hdd-space"])}`,
      `Free memory ${format(resource["free-memory"])}`, `CPU % ${format(resource["cpu-load"])}`,
      `Last connection ${format(result.last_connection)}`, `Last scan ${format(result.last_scan)}`,
      `Scan duration (ms) ${format(result.checks?.scan?.elapsed_ms)}`,
      `Observation rows ${format(result.observations)}`, `Repeated rows ${format(result.repeated_rows)}`
    ].join(" · ");
    const panel = byId("sensor-report");
    panel.textContent = Object.keys(result).length ? JSON.stringify(result, null, 2) : "No diagnostics yet.";
    panel.className = "sensor-report";
  }

  function selectSensor() {
    const sensor = sensors.find((item) => item.id === select.value);
    for (const field of form.elements) {
      if (field.type === "checkbox") field.checked = (sensor || defaults)[field.name] === true;
      else if (field.name) field.value = (sensor || defaults)[field.name] ?? "";
    }
    form.elements.password.placeholder = sensor ? "Leave blank to keep saved password" : "";
    actions.hidden = !sensor;
    show(sensor?.status);
    showLatest(null);
    if (sensor) byId("sensor-summary").append(" · " + sensor.collection_status);
  }

  function showLatest(result) {
    latest = result;
    actions.querySelector('[data-action="archive"]').disabled =
      !latest?.capture?.readings.length || Boolean(latest.snapshot_id);
    const panel = byId("sensor-latest");
    panel.replaceChildren();
    if (!result) return;
    const capture = result.capture;
    if (!capture) {
      make("p", "No completed collection yet.", panel);
      return;
    }
    const mode = capture.collection_mode === "manual-diagnostic" ? "Test scan" : "Collector scan";
    make("p", `${capture.source_name} · ${mode} · ${capture.ended_at} · ${capture.readings.length} observations`, panel);
    if (result.snapshot_id) make("p", `Archived as snapshot #${result.snapshot_id}. Refresh Snapshots to view it.`, panel);
    const table = make("table", undefined, panel);
    const heading = make("tr", undefined, make("thead", undefined, table));
    for (const title of ["SSID", "BSSID", "Channel", "RSSI", "Noise", "SNR"]) make("th", title, heading);
    const body = make("tbody", undefined, table);
    for (const reading of capture.readings) {
      const row = make("tr", undefined, body);
      for (const value of [reading.ssid || "Blank SSID", reading.address, reading.channel, reading.sig, reading.nf, reading.snr]) {
        make("td", value ?? "Unavailable", row);
      }
    }
  }

  async function refresh(id) {
    sensors = await call();
    select.replaceChildren(new Option("Add sensor", ""), ...sensors.map((item) => new Option(item.name, item.id)));
    select.value = id || "";
    selectSensor();
  }

  async function work(task) {
    const controls = [...document.querySelectorAll("#sensors button")];
    controls.forEach((button) => { button.disabled = true; });
    message.textContent = "Working…";
    try {
      message.textContent = await task();
      await refreshOverview();
    } catch (error) {
      message.textContent = error.message;
    } finally {
      controls.forEach((button) => { button.disabled = false; });
      actions.querySelector('[data-action="archive"]').disabled =
        !latest?.capture?.readings.length || Boolean(latest.snapshot_id);
    }
  }

  unlock.addEventListener("submit", (event) => {
    event.preventDefault();
    token = unlock.elements.token.value;
    unlock.reset();
    work(async () => {
      await refresh();
      byId("sensor-controls").hidden = false;
      unlock.hidden = true;
      return "Sensors unlocked for this page.";
    });
  });
  select.addEventListener("change", selectSensor);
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
