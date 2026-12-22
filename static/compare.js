(() => {
  const panel = byId("visual-compare");
  const left = byId("compare-left");
  const right = byId("compare-right");
  const status = byId("compare-status");
  const results = byId("compare-results");
  let generation = 0;

  function label(snapshot) {
    return (snapshot.source_name || snapshot.filename) + " · " + date(snapshot.captured_at);
  }

  function render(data) {
    results.replaceChildren();
    results.hidden = false;
    const { left: a, right: b, overlap } = data;
    const onlyA = a.addresses - overlap;
    const onlyB = b.addresses - overlap;
    const union = onlyA + overlap + onlyB;
    const section = make("section", undefined, results);
    section.className = "compare-section";
    make("h3", "Recorded address overlap", section);
    const strip = make("div", undefined, section);
    strip.className = "compare-overlap";
    const legend = make("div", undefined, section);
    legend.className = "compare-legend";
    for (const [name, total, tone] of [["Only A", onlyA, "a"], ["Both", overlap, "both"], ["Only B", onlyB, "b"]]) {
      if (total) {
        const segment = make("span", undefined, strip);
        segment.className = "compare-" + tone;
        segment.style.flexGrow = total;
        segment.setAttribute("aria-hidden", "true");
      }
      const item = make("span", undefined, legend);
      const dot = make("i", undefined, item);
      dot.className = "compare-" + tone;
      item.append(name + " · ", String(total));
    }
    if (!union) make("p", "Neither snapshot contains usable addresses.", section);
    else {
      const percent = (100 * overlap / union).toLocaleString(undefined, { maximumFractionDigits: 1 });
      make("p", `${percent}% of the combined radio/address pairs were recorded in both.`, section);
    }
    if (a.without_address || b.without_address) {
      make("p", `${number(a.without_address)} rows in A and ${number(b.without_address)} in B had no usable address.`, section).className = "note";
    }
    make("p", "Matches use the radio and address. A repeated address does not establish a device’s identity or movement.", section).className = "note";
    const links = make("div", undefined, section);
    links.className = "pager";
    for (const [side, summary] of [["A", a], ["B", b]]) {
      const link = make("a", `Open snapshot ${side}`, links);
      link.href = "#workspace";
      link.addEventListener("click", () => {
        const snapshot = snapshots.find((item) => item.id === summary.snapshot.id);
        if (snapshot) selectSnapshot(snapshot).catch(report);
      });
    }

    const cards = make("div", undefined, results);
    cards.className = "compare-panels";
    function bars(container, title, metrics) {
      const card = make("section", undefined, container);
      card.className = "compare-section";
      make("h3", title, card);
      for (const [name, countA, countB] of metrics) {
        const row = make("div", undefined, card);
        row.className = "compare-metric";
        make("strong", name, row);
        const max = Math.max(1, countA, countB);
        for (const [badge, count, tone] of [["A", countA, "a"], ["B", countB, "b"]]) {
          const line = make("div", undefined, row);
          line.className = "compare-bar-row";
          make("span", badge, line);
          const track = make("div", undefined, line);
          track.className = "compare-track";
          track.setAttribute("aria-hidden", "true");
          const fill = make("span", undefined, track);
          fill.className = "compare-" + tone;
          fill.style.width = 100 * count / max + "%";
          make("span", number(count), line);
        }
      }
    }
    const radios = Object.keys(radioName).map((radio) => [radioName[radio], a.radios[radio] || 0, b.radios[radio] || 0]);
    bars(cards, "Observation rows by radio", radios);
    const keys = new Set([...Object.keys(a.categories), ...Object.keys(b.categories)]);
    const categories = Array.from(keys, (key) => [key, a.categories[key] || 0, b.categories[key] || 0])
      .sort((x, y) => y[1] + y[2] - x[1] - x[2] || x[0].localeCompare(y[0]));
    bars(cards, "Saved equipment categories", categories);
    bars(cards, "Sampling and map coverage", [
      ["Reported samples", a.samples, b.samples],
      ["Reception points", a.location_points, b.location_points],
    ]);
    if (!data.strongest_shared.length) return;
    const shared = make("section", undefined, results);
    shared.className = "compare-section";
    make("h3", "Strongest shared readings", shared);
    make("p", "RSSI comes from each receiver and capture time. Changes can reflect receiver placement, environment, or the signal.", shared).className = "note";
    const wrap = make("div", undefined, shared);
    wrap.className = "table-wrap";
    wrap.tabIndex = 0;
    wrap.setAttribute("aria-label", "Shared readings");
    const table = make("table", undefined, wrap);
    const head = make("tr", undefined, make("thead", undefined, table));
    for (const name of ["Broadcast", "Radio", "A RSSI", "B RSSI"]) make("th", name, head);
    const body = make("tbody", undefined, table);
    for (const item of data.strongest_shared) {
      const row = make("tr", undefined, body);
      const names = [...new Set([item.left_name, item.right_name].filter(Boolean))].join(" / ");
      const name = make("td", names || "Unnamed or redacted", row);
      make("small", item.address, name);
      make("td", radioName[item.radio], row);
      for (const value of [item.left_rssi, item.right_rssi]) make("td", value == null ? "Unavailable" : value + " dBm", row);
    }
  }

  async function compare() {
    const requestId = ++generation;
    if (left.value === right.value || !left.value || !right.value) {
      status.textContent = "Choose two different snapshots to compare.";
      results.hidden = true;
      return;
    }
    results.hidden = true;
    status.textContent = "Loading comparison…";
    try {
      const query = new URLSearchParams({left: left.value, right: right.value});
      const comparison = await request("/api/snapshot-compare?" + query);
      if (requestId !== generation) return;
      render(comparison);
      status.textContent = "";
    } catch (error) {
      if (requestId === generation) status.textContent = error.message;
    }
  }

  function update() {
    const before = [left.value, right.value];
    const sources = (snapshot) => snapshot.sensor_id || snapshot.source_name || "";
    for (const field of [left, right]) field.replaceChildren(
      ...snapshots.map((snapshot) => new Option(label(snapshot), String(snapshot.id)))
    );
    if (!snapshots.length) {
      results.hidden = true;
      status.textContent = "Import two snapshots or archive two sensor scans to compare them.";
      return;
    }
    left.value = snapshots.some((item) => String(item.id) === before[0]) ? before[0] : snapshots[0].id;
    const a = snapshots.find((item) => String(item.id) === left.value);
    const next = snapshots.find((item) => item.id !== a.id && sources(item) !== sources(a)) ||
      snapshots.find((item) => item.id !== a.id);
    right.value = snapshots.some((item) => String(item.id) === before[1]) ? before[1] : next?.id || "";
    compare();
  }

  panel.addEventListener("toggle", () => { if (panel.open) update(); });
  document.addEventListener("archive-snapshots-changed", () => { if (panel.open) update(); });
  for (const field of [left, right]) field.addEventListener("change", compare);
  document.querySelector('nav a[href="#visual-compare"]').addEventListener("click", () => { panel.open = true; });
})();
