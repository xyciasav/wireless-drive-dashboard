(() => {
  const teamPanel = byId("team");
  const status = byId("team-status");
  let token = "";
  let busy = false;

  async function call(path, data) {
    const headers = { Authorization: "Bearer " + token };
    if (data === undefined) return request("/api/team-admin/" + path, { headers });
    headers["Content-Type"] = "application/json";
    return request("/api/team-admin/" + path, { method: "POST", headers, body: JSON.stringify(data) });
  }

  const teamMap = createReceptionMap(byId("team-map"), false, true, () => call("events"));

  async function members() {
    const data = await call("members");
    const list = byId("team-members");
    list.replaceChildren();
    make("p", `${data.members.length} members · ${data.rules} published rules`, list);
    for (const person of data.members) {
      const row = make("div", undefined, list);
      row.className = "rule-entry";
      make("span", person.name, row);
      const revoke = make("button", "Revoke access", row);
      revoke.className = "name-link";
      revoke.type = "button";
      revoke.addEventListener("click", () => action(revoke, async () => {
        if (!window.confirm(`Revoke access for ${person.name}?`)) return;
        await call("revoke", { id: person.id });
        await members();
      }));
    }
  }

  async function action(button, work) {
    button.disabled = true;
    status.textContent = "";
    try { await work(); }
    catch (error) { status.textContent = error.message; }
    finally { button.disabled = false; }
  }

  byId("team-unlock").addEventListener("submit", (event) => {
    event.preventDefault();
    action(event.submitter, async () => {
      token = byId("team-token").value.trim();
      try { await members(); }
      catch (error) { token = ""; throw error; }
      byId("team-token").value = "";
      byId("team-unlock").hidden = true;
      byId("team-controls").hidden = false;
      await teamMap.load({ scope: "team" });
    });
  });
  byId("team-lock").addEventListener("click", () => {
    token = "";
    byId("team-unlock").hidden = false;
    byId("team-controls").hidden = true;
    byId("team-code").textContent = "";
    status.textContent = "";
    teamMap.clear();
  });
  byId("team-publish").addEventListener("click", (event) => action(event.currentTarget, async () => {
    const result = await call("publish", {});
    status.textContent = `Published ${result.count} rules from your imported phone rules and queued rules.`;
    await members();
  }));
  byId("team-invite").addEventListener("submit", (event) => {
    event.preventDefault();
    action(event.submitter, async () => {
      const invite = await call("invite", { name: byId("team-name").value });
      byId("team-code").textContent = `One-time invitation (24 hours) · ${invite.code}`;
      byId("team-name").value = "";
    });
  });
  document.querySelector('nav a[href="#team"]').addEventListener("click", () => { teamPanel.open = true; });
  teamPanel.addEventListener("toggle", () => { if (teamPanel.open) teamMap.resize(); });
  setInterval(async () => {
    if (!token || !teamPanel.open || document.hidden || busy) return;
    busy = true;
    try { await teamMap.load({ scope: "team" }); }
    finally { busy = false; }
  }, 5_000);
})();
