function createReceptionMap(root, describeSpread) {
  const canvas = root.querySelector("[data-map]");
  const kind = root.querySelector("[data-kind]");
  const basemap = root.querySelector("[data-basemap]");
  const summary = root.querySelector("[data-summary]");
  const labels = { FIRST_MATCH: "Watch match", RETURNED: "Signal returned", STRONGER: "Signal stronger" };
  let map;
  let tiles;
  let markers;
  let accuracyCircle;
  let selection;
  let generation = 0;

  function updateTiles() {
    if (!map || canvas.hidden) return;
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
      [point.rssi === null ? "" : `${point.rssi} dBm`, `Phone GPS accuracy ±${point.accuracy} m`]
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
    canvas.hidden = !points.length;
    if (!points.length) {
      if (tiles) tiles.remove();
      tiles = null;
      summary.textContent = kind.value === "beeps" ? "No beeps with GPS in this selection." :
        "No GPS points in this selection. Record and include sighting locations in an Android export.";
      return;
    }
    if (!map) {
      map = L.map(canvas, { preferCanvas: true, maxZoom: 19 });
      markers = L.featureGroup().addTo(map);
      map.on("popupclose", () => {
        if (accuracyCircle) accuracyCircle.remove();
        accuracyCircle = null;
      });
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
    map.invalidateSize();
    map.fitBounds(markers.getBounds(), { maxZoom: 17, padding: [20, 20] });
    updateTiles();
    const beeps = points.filter((point) => point.event).length;
    const sightings = points.length - beeps;
    summary.textContent = [
      `${sightings} ${sightings === 1 ? "sighting" : "sightings"} · ${beeps} watch ${beeps === 1 ? "beep" : "beeps"}.`,
      data.limited ? "Showing the most recent 1,200 points." : "",
      describeSpread || selection.address ? spread(points) : ""
    ].filter(Boolean).join(" ");
  }

  async function load(params = selection) {
    if (!params) return;
    selection = params;
    const requestId = ++generation;
    root.hidden = false;
    summary.textContent = "Loading reception points…";
    const query = new URLSearchParams({ ...params, kind: kind.value });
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
  basemap.addEventListener("change", updateTiles);
  return { load };
}
