/* Marquee web remote: vanilla JS, no build step. */
(() => {
  "use strict";

  const $ = (s) => document.querySelector(s);
  const S = { activities: [], devices: {}, order: [], engine: {}, title: "Marquee", sheetPinned: false };
  let token = safeGet("marquee.token");
  let ws = null, wsBackoff = 1000, sheetTimer = null;
  const helloListeners = [];

  // Argument prompts for commands that need a value.
  const ARG_PROMPTS = {
    set_volume: ["level", "Volume level"], brightness: ["level", "Brightness 0–100"],
    scene: ["scene", "Scene name"], launch_app: ["app", "App name or id"],
    sound_mode: ["mode", "Sound mode (e.g. MOVIE)"], raw: ["command", "Raw command"],
    keypress: ["key", "Key name"], color: ["color", "Color #RRGGBB"], color_temp: ["kelvin", "Color temperature (K)"],
  };
  // set_input has its own picker and sync_state its own button; power_on/off are shown first, explicitly.
  const HIDDEN_CMDS = new Set(["power_on", "power_off", "set_input", "sync_state"]);

  function safeGet(k) { try { return localStorage.getItem(k); } catch { return null; } }
  function safeSet(k, v) { try { localStorage.setItem(k, v); } catch { /* storage unavailable */ } }

  function h(tag, attrs = {}, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v == null || v === false) continue;
      if (k === "class") el.className = v;
      else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else if (k === "html") el.innerHTML = v; // only used with static strings
      else el.setAttribute(k, v === true ? "" : v);
    }
    for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid.nodeType ? kid : String(kid));
    return el;
  }
  /** Built-in icon name, or "custom:<file>" for an uploaded image (falls back if the file is gone). */
  function iconEl(name, fallback = "play") {
    if (name && name.startsWith("custom:")) {
      return h("img", { class: "ico-img", src: "/icons/" + encodeURIComponent(name.slice(7)), alt: "",
        onerror: (e) => e.target.replaceWith(icon("a-" + fallback)) });
    }
    return icon("a-" + (name || fallback));
  }
  const icon = (id) => { const s = document.createElementNS("http://www.w3.org/2000/svg", "svg"); s.setAttribute("viewBox", "0 0 24 24"); const u = document.createElementNS("http://www.w3.org/2000/svg", "use"); u.setAttribute("href", "#" + id); s.append(u); return s; };

  // Phones have no developer console: show script errors instead of failing silently.
  const reportError = (what, err) => {
    const msg = (err && (err.message || err.reason || err)) || "unknown error";
    console.error(what, err);
    try { toast(`${what}: ${msg}`, true, 8000); } catch { /* toast not ready yet */ }
  };
  window.addEventListener("error", (e) => reportError("Display error", e.error || e.message));
  window.addEventListener("unhandledrejection", (e) => reportError("Display error", e.reason));

  function toast(msg, isError = false, ms = 2600) {
    const t = $("#toast");
    t.textContent = msg;
    t.className = "toast show" + (isError ? " error" : "");
    clearTimeout(toast._t);
    toast._t = setTimeout(() => (t.className = "toast"), ms);
  }

  async function api(path, method = "GET", body) {
    const headers = { "Content-Type": "application/json" };
    if (token) headers.Authorization = "Bearer " + token;
    const r = await fetch(path, { method, headers, body: body ? JSON.stringify(body) : undefined });
    if (r.status === 401) { askToken(); throw new Error("Authentication required"); }
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.detail || r.statusText);
    return data;
  }
  const run = (p) => p.catch((e) => toast(e.message, true));

  // ---------------------------------------------------------------- auth
  function askToken() {
    $("#tokenModal").classList.remove("hidden");
    $("#tokenInput").focus();
  }
  $("#tokenForm").addEventListener("submit", (e) => {
    e.preventDefault();
    token = $("#tokenInput").value.trim();
    safeSet("marquee.token", token);
    $("#tokenModal").classList.add("hidden");
    connect();
  });

  // ---------------------------------------------------------------- websocket
  function connect() {
    if (ws) { ws.onclose = null; ws.close(); }
    const proto = location.protocol === "https:" ? "wss" : "ws";
    ws = new WebSocket(`${proto}://${location.host}/ws${token ? "?token=" + encodeURIComponent(token) : ""}`);
    ws.onopen = () => { wsBackoff = 1000; setConn(true); };
    ws.onmessage = (m) => handle(JSON.parse(m.data));
    ws.onclose = (e) => {
      setConn(false);
      if (e.code === 4401) { askToken(); return; }
      setTimeout(connect, wsBackoff);
      wsBackoff = Math.min(wsBackoff * 2, 15000);
    };
  }
  function setConn(ok) {
    $("#conn").className = "dot" + (ok ? " ok" : "");
    $("#conn").title = ok ? "Connected" : "Disconnected";
    if (!ok) $("#nowText").textContent = "Reconnecting…";
  }

  function handle(ev) {
    switch (ev.type) {
      case "hello":
        S.title = ev.title; S.activities = ev.activities; S.engine = ev.activity;
        S.devices = {}; S.order = [];
        for (const d of ev.devices) { S.devices[d.id] = d; S.order.push(d.id); }
        document.title = S.title; $("#title").textContent = S.title;
        renderAll();
        loadHistory();
        helloListeners.forEach((fn) => { try { fn(); } catch (e) { console.error(e); } });
        break;
      case "device_state": {
        const d = S.devices[ev.device];
        if (d) { d.state = ev.state; renderDevice(d); renderRemoteState(); }
        break;
      }
      case "activity_status":
        S.engine = { ...S.engine, ...ev };
        renderActivities(); renderHeader(); renderRemote(); renderSheet();
        break;
      case "step": {
        if (ev.run !== S.engine.run) { S.engine.run = ev.run; S.engine.steps = []; }
        const steps = S.engine.steps || (S.engine.steps = []);
        const i = steps.findIndex((s) => s.index === ev.index);
        if (i >= 0) steps[i] = ev; else steps.push(ev);
        renderSheet();
        break;
      }
      case "log":
      case "activity_log":
        addLog(ev);
        break;
    }
  }

  // ---------------------------------------------------------------- render
  function renderAll() { renderHeader(); renderActivities(); renderRemote(); renderDevices(); }

  const actById = (id) => S.activities.find((a) => a.id === id);

  function renderHeader() {
    const e = S.engine, a = actById(e.current);
    const txt = { starting: `Starting ${a?.name ?? ""}…`, stopping: "Powering off…", error: `${a?.name ?? "Activity"}: needs attention` }[e.status]
      ?? (a ? a.name : "Idle");
    $("#nowText").textContent = txt;
    $("#offLabel").textContent = a ? `Turn off ${a.name}` : "Turn everything off";
  }

  function renderActivities() {
    const grid = $("#activityGrid");
    grid.replaceChildren(...S.activities.map((a) => {
      const isCur = S.engine.current === a.id;
      const busy = isCur && S.engine.status === "starting";
      const err = isCur && S.engine.status === "error";
      return h("button", {
        class: "card" + (isCur && !err ? " active" : "") + (busy ? " busy" : "") + (err ? " error" : ""),
        onclick: () => startActivity(a),
      },
        h("div", { class: "ico" }, iconEl(a.icon)),
        h("div", { class: "name" }, a.name),
        a.description ? h("div", { class: "desc" }, a.description) : null,
        isCur ? h("span", { class: "badge" }, busy ? "STARTING" : err ? "ERROR" : "ON") : null,
      );
    }));
  }

  function startActivity(a) {
    S.sheetPinned = true;
    if (S.engine.current === a.id && S.engine.status === "starting") { openSheet(); return; }
    S.engine = { ...S.engine, current: a.id, status: "starting", phase: "start", steps: [], error: null };
    openSheet(); renderSheet(); renderActivities();
    run(api(`/api/activities/${encodeURIComponent(a.id)}/start`, "POST"));
  }

  $("#offBtn").addEventListener("click", () => {
    S.sheetPinned = true;
    S.engine = { ...S.engine, steps: [], status: "stopping" };
    openSheet(); renderSheet();
    run(api(S.engine.current ? "/api/activity/stop" : "/api/all-off", "POST"));
  });

  // -- progress sheet
  function openSheet() { clearTimeout(sheetTimer); $("#sheetWrap").classList.add("open"); $("#sheetWrap").setAttribute("aria-hidden", "false"); }
  function closeSheet() { S.sheetPinned = false; $("#sheetWrap").classList.remove("open"); $("#sheetWrap").setAttribute("aria-hidden", "true"); }
  $("#sheetClose").addEventListener("click", closeSheet);
  $("#sheetWrap").addEventListener("click", (e) => { if (e.target.id === "sheetWrap") closeSheet(); });
  $("#sheetCancel").addEventListener("click", () => run(api("/api/activity/cancel", "POST")));

  function renderSheet() {
    const e = S.engine, a = actById(e.current);
    const phase = { start: "Starting", stop: "Stopping", all_off: "Power off" }[e.phase] || "Activity";
    $("#sheetPhase").textContent = phase;
    $("#sheetTitle").textContent = e.phase === "all_off" ? "Everything" : (a?.name ?? "Everything");
    const st = $("#sheetStatus");
    const busy = e.status === "starting" || e.status === "stopping";
    st.textContent = busy ? "Working…" : e.status === "error" ? "Problem" : e.status === "active" ? "Ready" : "Done";
    st.className = "sheet-status" + (e.status === "error" ? " error" : busy ? "" : " ok");
    $("#sheetCancel").classList.toggle("hidden", !busy);

    const steps = (e.steps || []).slice().sort((x, y) => cmpIndex(x.index, y.index));
    $("#steps").replaceChildren(...steps.map((s) => h("li", { class: s.index.includes(".") ? "child" : "" },
      h("span", { class: "st " + s.status }),
      h("span", {}, s.label),
      s.error ? h("span", { class: "err" }, s.error) : null,
      s.status === "skipped" && s.reason ? h("span", { class: "muted" }, s.reason) : null,
    )));
    if (e.error && !steps.some((s) => s.error)) $("#steps").append(h("li", {}, h("span", { class: "st failed" }), h("span", { class: "err" }, e.error)));

    if (!busy && S.sheetPinned && e.status !== "error") {
      clearTimeout(sheetTimer);
      sheetTimer = setTimeout(closeSheet, 1400);
    }
    if (e.status === "error" && S.sheetPinned) openSheet();
  }
  function cmpIndex(a, b) {
    const pa = a.split(".").map(Number), pb = b.split(".").map(Number);
    for (let i = 0; i < Math.max(pa.length, pb.length); i++) {
      const d = (pa[i] ?? -1) - (pb[i] ?? -1);
      if (d) return d;
    }
    return 0;
  }

  // -- remote (implemented in remote.js)
  function renderRemote() { window.Marquee.remote && window.Marquee.remote.render(); }
  function renderRemoteState() { window.Marquee.remote && window.Marquee.remote.update(); }

  // -- devices
  function renderDevices() {
    $("#deviceList").replaceChildren(...S.order.map((id) => deviceCard(S.devices[id])));
  }
  function renderDevice(d) {
    const old = document.getElementById("dev-" + d.id);
    const open = old?.querySelector("details")?.open;
    const fresh = deviceCard(d);
    if (open) fresh.querySelector("details").open = true;
    if (old) old.replaceWith(fresh); else $("#deviceList").append(fresh);
  }
  function deviceCard(d) {
    const s = d.state || {};
    const power = s.power || "unknown";
    const hasPower = d.commands.includes("power_on") || d.commands.includes("power_off");
    const send = (command, args) => run(api(`/api/devices/${encodeURIComponent(d.id)}/commands/${encodeURIComponent(command)}`, "POST", args));

    const chips = [];
    if (d.error) chips.push(h("span", { class: "chip warn" }, d.error));
    if (s.online === false) chips.push(h("span", { class: "chip warn" }, "offline"));
    chips.push(h("span", { class: "chip" + (s.assumed ? " assumed" : "") }, power + (s.assumed ? " (assumed)" : "")));
    if (s.input) chips.push(h("span", { class: "chip" }, "input: " + s.input));
    if (s.volume != null) chips.push(h("span", { class: "chip" }, "vol " + s.volume));
    if (s.muted) chips.push(h("span", { class: "chip warn" }, "muted"));
    if (s.app) chips.push(h("span", { class: "chip" }, s.app));
    if (s.scene) chips.push(h("span", { class: "chip" }, "scene: " + s.scene));
    if (s.brightness != null) chips.push(h("span", { class: "chip" }, s.brightness + "%"));
    if (s.lamp_hours != null) chips.push(h("span", { class: "chip" }, s.lamp_hours + " lamp h"));
    if (s.sound_mode) chips.push(h("span", { class: "chip" }, s.sound_mode));
    if (s.player_status && s.player_status !== power) chips.push(h("span", { class: "chip" }, s.player_status.replace(/_/g, " ")));

    const cmdButtons = d.commands.filter((c) => !HIDDEN_CMDS.has(c)).map((c) =>
      h("button", {
        onclick: () => {
          const p = ARG_PROMPTS[c];
          if (!p) return send(c);
          const v = prompt(p[1]);
          if (v == null || v === "") return;
          send(c, { [p[0]]: isNaN(Number(v)) ? v : Number(v) });
        },
      }, c.replace(/_/g, " ")));

    // Explicit on/off. The round power button picks one from the believed state, which can be
    // wrong; these always send, even if Marquee thinks the device is already in that state.
    const powerButtons = ["power_on", "power_off"].filter((c) => d.commands.includes(c)).map((c) =>
      h("button", { class: "pwr-cmd", onclick: () => send(c, { force: true }) }, c === "power_on" ? "Power on" : "Power off"));
    // Straight to this device's remote, with or without an activity running.
    if (["navigation", "transport", "touchpad", "volume"].some((c) => (d.capabilities || []).includes(c)))
      powerButtons.unshift(h("button", { class: "pwr-cmd", onclick: () => window.Marquee.remote && window.Marquee.remote.open(d.id) }, "Remote"));

    let inputSel = null;
    if (d.inputs && d.inputs.length) {
      inputSel = h("select", { onchange: (e) => e.target.value && send("set_input", { input: e.target.value }) },
        h("option", { value: "" }, "Input…"),
        ...d.inputs.map((i) => h("option", { value: i, selected: s.input === i }, i)));
    }
    const sync = d.commands.includes("sync_state")
      ? h("button", { onclick: () => send("sync_state", { power: power === "on" ? "off" : "on" }) }, `mark as ${power === "on" ? "off" : "on"}`)
      : null;

    return h("div", { class: "dev", id: "dev-" + d.id },
      h("div", { class: "dev-top" },
        h("div", { class: "dev-ico" }, iconEl(d.icon, "remote")),
        h("div", { class: "dev-main" },
          h("div", { class: "dev-name" }, d.name),
          h("div", { class: "dev-type" }, d.type + (d.room ? " · " + d.room : ""))),
        hasPower ? h("button", {
          class: "pwr " + power, "aria-label": `Power ${d.name}`,
          onclick: () => send(power === "on" || power === "warming" ? "power_off" : "power_on"),
        }, icon("i-power")) : null,
      ),
      h("div", { class: "chips" }, chips),
      (powerButtons.length || cmdButtons.length || inputSel || sync) ? h("details", { class: "dev-more" },
        h("summary", {}, "Controls"),
        h("div", { class: "cmds" }, ...powerButtons, inputSel, ...cmdButtons, sync,
          d.can_read_state ? h("button", { onclick: () => run(api(`/api/devices/${encodeURIComponent(d.id)}/refresh`, "POST")) }, "↻ refresh") : null),
      ) : null,
    );
  }

  // -- log
  const fmtTime = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  function addLog(ev, prepend = true) {
    const li = h("li", {}, h("time", {}, fmtTime(ev.ts)), h("span", { class: ev.level || "" }, ev.message));
    const log = $("#log");
    prepend ? log.prepend(li) : log.append(li);
    while (log.children.length > 300) log.lastChild.remove();
  }
  async function loadHistory() {
    try {
      const items = await api("/api/events/history");
      $("#log").replaceChildren();
      items.filter((e) => e.type === "log").reverse().forEach((e) => addLog(e, false));
    } catch { /* ignore */ }
  }

  // ---------------------------------------------------------------- tabs
  const viewListeners = [];
  function showView(name) {
    document.querySelectorAll(".tabs button").forEach((x) => x.classList.toggle("on", x.dataset.view === name));
    document.querySelectorAll(".view").forEach((v) => v.classList.toggle("active", v.id === "view-" + name));
    window.scrollTo({ top: 0 });
    viewListeners.forEach((fn) => fn(name));
  }
  document.querySelectorAll(".tabs button").forEach((b) => b.addEventListener("click", () => {
    if (window.Marquee.beforeLeave && !window.Marquee.beforeLeave(b.dataset.view)) return;
    showView(b.dataset.view);
  }));

  // Shared helpers for settings.js
  window.Marquee = {
    api, h, icon, iconEl, toast, run, S,
    authHeaders: () => (token ? { Authorization: "Bearer " + token } : {}),
    setToken: (t) => { token = t || null; if (t) safeSet("marquee.token", t); else try { localStorage.removeItem("marquee.token"); } catch { /* ignore */ } connect(); },
    offButton: () => $("#offBtn").click(),
    onHello: (fn) => helloListeners.push(fn),
    onView: (fn) => viewListeners.push(fn),
    showView,
    beforeLeave: null,
  };

  // ---------------------------------------------------------------- boot
  if ("serviceWorker" in navigator && location.protocol !== "file:") {
    navigator.serviceWorker.register("sw.js").catch(() => {});
  }
  fetch("/api/info").then((r) => r.json()).then((info) => {
    if (!info.config_editing) document.querySelector('.tabs button[data-view="settings"]')?.remove();
    else document.querySelector(".tabs").classList.add("five");
    if (info.auth_required && !token) askToken(); else connect();
  }).catch(() => connect());
})();
