function createReceptionMap(root, describeSpread, showOnLoad = true) {
  const canvas = root.querySelector("[data-map]");
  const kind = root.querySelector("[data-kind]");
  const basemap = root.querySelector("[data-basemap]");
  const showMuted = root.querySelector("[data-muted]");
  const summary = root.querySelector("[data-summary]");
  const labels = { FIRST_MATCH: "Watch match", RETURNED: "Signal returned", STRONGER: "Signal stronger" };
  const sources = { GPS: "Satellite GPS", FUSED: "Android fused location", NETWORK: "Network location", PASSIVE: "Shared Android location" };
  let map;
  let tiles;
  let markers;
  let accuracyCircle;
  let selection;
  let generation = 0;
  try { basemap.checked = localStorage.getItem("wireless-basemap") === "on"; } catch {}

  function updateTiles() {
    if (!map || canvas.hidden || !root.getClientRects().length) return;
    if (basemap.checked && !tiles) {
      tiles = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 19,
        attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
      }).addTo(map);
    } else if (!basemap.checked && tiles) {
      tiles.remove();
      tiles = null;
    }
  }

  function popup(point) {
    const content = document.createElement("div");
    for (const value of [
      labels[point.event] || "Sighting",
      [point.name || "Unnamed or redacted", point.radio, point.address].filter(Boolean).join(" · "),
      new Date(point.time_ms).toLocaleString(),
      `${point.latitude.toFixed(5)}, ${point.longitude.toFixed(5)}`,
      [point.rssi === null ? "" : `${point.rssi} dBm`, sources[point.source], `Phone location accuracy ±${point.accuracy} m`]
        .filter(Boolean).join(" · ")
    ]) {
      const line = document.createElement("p");
      line.textContent = value;
      content.append(line);
    }
    return content;
  }

  function spread(points) {
    if (points.length < 2) return "";
    const first = points[0];
    const start = L.latLng(first.latitude, first.longitude);
    let farthest = 0;
    let separated = false;
    for (const point of points) {
      const distance = start.distanceTo([point.latitude, point.longitude]);
      farthest = Math.max(farthest, distance);
      if (distance - first.accuracy - point.accuracy > 200) separated = true;
    }
    const exportsSeen = new Set(points.map((point) => point.snapshot_id)).size;
    let text = `Farthest from first plotted point ${Math.round(farthest).toLocaleString()} m.`;
    if (separated) text += " Heard across separate areas.";
    else if (exportsSeen > 1 && farthest <= 150) text += " Heard in the same area across multiple exports.";
    return text;
  }

  function draw(data) {
    if (markers) markers.clearLayers();
    if (accuracyCircle) accuracyCircle.remove();
    accuracyCircle = null;
    const points = data.points;
    const isArchive = selection.scope === "archive";
    canvas.hidden = !points.length && !isArchive;
    if (canvas.hidden) {
      if (tiles) tiles.remove();
      tiles = null;
    }
    if (!canvas.hidden && !map) {
      map = L.map(canvas, { preferCanvas: true, maxZoom: 19 }).setView([0, 0], 2);
      markers = L.featureGroup().addTo(map);
      map.on("popupclose", () => {
        if (accuracyCircle) accuracyCircle.remove();
        accuracyCircle = null;
      });
    }
    if (!points.length) {
      resize();
      summary.textContent = kind.value === "beeps" ? "No beeps with a location in this selection." :
        "No location points in this selection. Record and include sighting locations in an Android export.";
      return;
    }
    for (const point of points) {
      const color = point.event ? "#ffbd67" : "#62c6ed";
      const latLng = [point.latitude, point.longitude];
      L.circleMarker(latLng, { radius: point.event ? 6 : 4, color, fillOpacity: 0.8 })
        .bindPopup(() => popup(point))
        .on("popupopen", () => {
          if (accuracyCircle) accuracyCircle.remove();
          accuracyCircle = L.circle(latLng, {
            radius: point.accuracy, color, fillOpacity: 0.12, interactive: false
          }).addTo(map).bringToBack();
        }).addTo(markers);
    }
    resize();
    const beeps = points.filter((point) => point.event).length;
    const sightings = points.length - beeps;
    summary.textContent = [
      `${sightings} ${sightings === 1 ? "sighting" : "sightings"} · ${beeps} watch ${beeps === 1 ? "beep" : "beeps"}.`,
      data.limited ? (selection.scope === "archive" ? "Showing up to 1,200 points sampled across uploads." :
        "Showing the most recent 1,200 points.") : "",
      describeSpread || selection.address ? spread(points) : ""
    ].filter(Boolean).join(" ");
  }

  function resize() {
    if (!map || !root.getClientRects().length || canvas.hidden) return;
    map.invalidateSize();
    const bounds = markers.getBounds();
    if (bounds.isValid()) map.fitBounds(bounds, { maxZoom: 17, padding: [20, 20] });
    updateTiles();
  }

  async function load(params = selection) {
    if (!params) return;
    selection = params;
    const requestId = ++generation;
    if (showOnLoad) root.hidden = false;
    summary.textContent = "Loading reception points…";
    const query = new URLSearchParams({ ...params, kind: kind.value });
    if (showMuted) query.set("muted", showMuted.checked ? "1" : "0");
    try {
      const response = await fetch("/api/reception-map?" + query);
      const data = await response.json();
      if (requestId !== generation) return;
      if (!response.ok) throw new Error(data.error);
      draw(data);
    } catch (error) {
      if (requestId === generation) {
        canvas.hidden = true;
        summary.textContent = error.message || "Could not load reception points.";
      }
    }
  }

  kind.addEventListener("change", () => load());
  showMuted?.addEventListener("change", () => load());
  basemap.addEventListener("change", () => {
    try { localStorage.setItem("wireless-basemap", basemap.checked ? "on" : "off"); } catch {}
    window.dispatchEvent(new CustomEvent("wireless-basemap-change", { detail: basemap.checked }));
  });
  window.addEventListener("wireless-basemap-change", (event) => {
    basemap.checked = event.detail;
    updateTiles();
  });
  return { load, resize };
}
