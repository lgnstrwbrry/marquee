/* Marquee web remote: vanilla JS, no build step. */
(() => {
  "use strict";

  const $ = (s) => document.querySelector(s);
  // engines: room -> that room's activity status. room: this device's room ("" = no rooms set up,
  // ALL = every room). sheetRoom: whose progress the sheet is showing.
  const ALL = "*";
  const S = { activities: [], devices: {}, order: [], engines: {}, rooms: [], room: "", sheetRoom: "",
              title: "Marquee", sheetPinned: false, view: "activities", opened: false, goHome: false };
  Object.defineProperty(S, "engine", { get: () => eng(S.room === ALL ? S.sheetRoom : S.room), set: (v) => setEng(v.room ?? S.room, v) });
  let token = safeGet("marquee.token");
  let ws = null, wsBackoff = 1000, wsTimer = null, sheetTimer = null, hiddenAt = 0;
  const helloListeners = [];

  // Argument prompts for commands that need a value.
  // set_input has its own picker and sync_state its own button; power_on/off are shown first, explicitly.
  const HIDDEN_CMDS = new Set(["power_on", "power_off", "set_input", "sync_state"]);

  function safeGet(k) { try { return localStorage.getItem(k); } catch { return null; } }
  const eng = (room) => S.engines[room ?? ""] || (S.engines[room ?? ""] = { room: room ?? "", current: null, status: "idle", steps: [] });
  function setEng(room, snap) { S.engines[room] = { ...eng(room), ...snap, room }; }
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
  window.addEventListener("error", (e) => /ResizeObserver loop/.test(e.message || "") || reportError("Display error", e.error || e.message));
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
    let r;
    try { r = await fetch(path, { method, headers, body: body ? JSON.stringify(body) : undefined }); }
    catch { throw new Error("Can't reach Marquee. Check your Wi-Fi and that the Pi is on."); }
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
    clearTimeout(wsTimer);
    if (ws) { ws.onclose = null; ws.close(); }
    const proto = location.protocol === "https:" ? "wss" : "ws";
    ws = new WebSocket(`${proto}://${location.host}/ws${token ? "?token=" + encodeURIComponent(token) : ""}`);
    ws.onopen = () => { wsBackoff = 1000; setConn(true); };
    ws.onmessage = (m) => handle(JSON.parse(m.data));
    ws.onclose = (e) => {
      setConn(false);
      if (e.code === 4401) { askToken(); return; }
      wsTimer = setTimeout(connect, wsBackoff);
      wsBackoff = Math.min(wsBackoff * 2, 15000);
    };
  }
  // Phones suspend the page when locked: the connection may be gone, or look open but be dead.
  // Reconnect as soon as the app is back instead of waiting out the retry delay.
  function wake() {
    if (!ws) return;                                   // not started yet, or waiting for a token
    const away = hiddenAt ? Date.now() - hiddenAt : 0;
    hiddenAt = 0;
    if (ws.readyState > 1 || away > 15000) { wsBackoff = 1000; connect(); }
  }
  document.addEventListener("visibilitychange", () => { if (document.hidden) hiddenAt = Date.now(); else wake(); });
  window.addEventListener("online", () => { hiddenAt = 1; wake(); });
  function setConn(ok) {
    $("#conn").className = "dot" + (ok ? " ok" : "");
    $("#conn").title = ok ? "Connected" : "Disconnected";
    if (!ok) $("#nowText").textContent = "Reconnecting…";
  }

  /** Marquee was updated while this page was open (phones keep apps in memory for days): load the
      new app. Once per version, so a stubborn cache can't cause a reload loop, and never over
      unsaved changes in Settings. */
  function outdated(version) {
    const mine = document.documentElement.dataset.version;
    if (!version || !mine || version === mine || safeGet("marquee.reloadedFor") === version) return false;
    if (window.Marquee.unsaved && window.Marquee.unsaved()) return false;
    safeSet("marquee.reloadedFor", version);
    if (safeGet("marquee.reloadedFor") !== version) return false;   // can't remember it: don't risk a loop
    location.reload();
    return true;
  }

  function handle(ev) {
    switch (ev.type) {
      case "hello":
        if (outdated(ev.version)) return;
        S.title = ev.title; S.activities = ev.activities; S.rooms = ev.rooms || [];
        S.roomIcons = ev.room_icons || {}; S.theme = ev.theme || "marquee"; S.style = ev.style || "marquee";
        if (window.MarqueeTheme) { window.MarqueeTheme.setDefault(S.theme); window.MarqueeTheme.setDefaultStyle(S.style); }
        S.engines = {};
        for (const [r, snap] of Object.entries((ev.activity && ev.activity.rooms) || {})) setEng(r, snap);
        if (ev.activity && ev.activity.room != null) setEng(ev.activity.room, ev.activity);
        pickInitialRoom();
        S.devices = {}; S.order = [];
        for (const d of ev.devices) { S.devices[d.id] = d; S.order.push(d.id); }
        document.title = S.title; $("#title").textContent = S.title;
        renderAll();
        if (!S.opened) {                  // opened with something already on: straight to its remote
          S.opened = true;
          if (runningHere()) window.Marquee.remote.open(null);
        }
        follow();
        loadHistory();
        helloListeners.forEach((fn) => { try { fn(); } catch (e) { console.error(e); } });
        break;
      case "device_state": {
        const d = S.devices[ev.device];
        if (d) { d.state = ev.state; renderDevice(d); renderRemoteState(); }
        break;
      }
      case "activity_status": {
        const room = ev.room ?? "";
        setEng(room, ev);
        renderActivities(); renderHeader(); renderRemote(); renderSheet(); follow();
        break;
      }
      case "step": {
        const e = eng(ev.room ?? "");
        if (ev.run !== e.run) { e.run = ev.run; e.steps = []; }
        const steps = e.steps || (e.steps = []);
        const i = steps.findIndex((s) => s.index === ev.index);
        if (i >= 0) steps[i] = ev; else steps.push(ev);
        if ((ev.room ?? "") === S.sheetRoom) renderSheet();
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

  // ---------------------------------------------------------------- rooms
  // Every room runs its own activity. This device shows one room (remembered here, or set
  // with ?room=Theater in the link), or all of them. House-wide activities (room "") show in
  // every room. With no rooms set up, nothing here is visible and everything works as before.
  const roomsOn = () => S.rooms.length > 0;
  const inRoom = (room) => S.room === ALL || !roomsOn() || room === S.room || !room;
  const roomLabel = (r) => (r === ALL ? "All rooms" : r || "Whole house");
  const roomIcon = (r) => iconEl(r === ALL ? "home" : (S.roomIcons || {})[r] || "home", "home");
  function showRoomName() {
    $("#roomIcon").replaceChildren(roomIcon(S.room));
    $("#roomName").textContent = roomLabel(S.room);
  }

  function pickInitialRoom() {
    // The link's room applies once, when the page opens, not again after every reconnect.
    const fromUrl = pickInitialRoom.done ? null : new URLSearchParams(location.search).get("room");
    pickInitialRoom.done = true;
    if (fromUrl != null) safeSet("marquee.room", fromUrl === "all" ? ALL : fromUrl);
    const saved = safeGet("marquee.room");
    if (!roomsOn()) { S.room = ""; }
    else if (saved === ALL || S.rooms.includes(saved)) { S.room = saved; }
    else { S.room = S.rooms.length === 1 ? S.rooms[0] : ALL; if (S.rooms.length > 1) openRoomPicker(); }
    S.sheetRoom = S.room === ALL ? S.sheetRoom : S.room;
    $("#roomBtn").classList.toggle("hidden", !roomsOn());
    document.querySelector("header.top").classList.toggle("has-rooms", roomsOn());
    showRoomName();
  }
  function setRoom(r) {
    S.room = r; safeSet("marquee.room", r);
    if (r !== ALL) S.sheetRoom = r;
    showRoomName();
    $("#roomModal").classList.add("hidden");
    renderAll();
    window.Marquee.remote && window.Marquee.remote.roomChanged && window.Marquee.remote.roomChanged();
  }
  function openRoomPicker() {
    const running = (r) => { const a = actById(eng(r).current); return a && eng(r).status !== "idle" ? a.name : ""; };
    const btn = (r, note) => h("button", { type: "button", class: S.room === r ? "on" : "", onclick: () => setRoom(r) },
      h("span", { class: "rl-name" }, h("span", { class: "rl-ico" }, roomIcon(r)), roomLabel(r)), h("span", { class: "muted" }, note));
    $("#roomList").replaceChildren(...S.rooms.map((r) => btn(r, running(r))), btn(ALL, ""));
    $("#roomModal").classList.remove("hidden");
  }
  $("#roomBtn").addEventListener("click", openRoomPicker);
  $("#roomModal").addEventListener("click", (e) => { if (e.target.id === "roomModal" && S.room) $("#roomModal").classList.add("hidden"); });

  // Rooms whose activity matters to this view: the room plus the house-wide one.
  const viewRooms = () => (S.room === ALL ? Object.keys(S.engines).filter((r) => r !== ALL) : [S.room, ...(S.room ? [""] : [])]);
  const isBusy = (e) => e.status === "starting" || e.status === "stopping";

  function renderHeader() {
    const live = viewRooms().map(eng).filter((e) => e.current && e.status !== "idle" || isBusy(e));
    let txt;
    if (!live.length) txt = "Idle";
    else if (live.length === 1) {
      const e = live[0], a = actById(e.current);
      txt = { starting: `Starting ${a?.name ?? ""}…`, stopping: "Powering off…", error: `${a?.name ?? "Activity"}: needs attention` }[e.status]
        ?? (a ? a.name : "Idle");
    } else txt = live.map((e) => actById(e.current)?.name).filter(Boolean).join(" · ");
    $("#nowText").textContent = txt;
    const mine = S.room === ALL ? null : eng(S.room);
    // The sign has its own "Turn off" while something's on here.
    $("#offBtn").classList.toggle("hidden", !!(mine && actById(mine.current) && mine.status !== "idle"));
    $("#offLabel").textContent = S.room && S.room !== ALL ? `Turn off ${S.room}` : "Turn everything off";
  }

  // -- the sign: what's on, in lights
  /** An activity's name as sign lettering. Names split at " · ", " - " or ": " (or in the middle, if
      long) into at most two lines (oneLine: only when it really is long); fit() then widens or squeezes each line to suit the board. */
  function letters(name, oneLine = false) {
    let lines = [name];
    if (!oneLine || name.length > 18) {
      const m = name.match(/^(.+?)\s*(?: [·|–—-] |: )\s*(.+)$/);
      if (m) lines = [m[1], m[2]];
      else if (name.length > 12 && name.includes(" ")) {
        const words = name.split(" ");
        let best = 1, gap = Infinity;
        for (let i = 1; i < words.length; i++) {
          const g = Math.abs(words.slice(0, i).join(" ").length - words.slice(i).join(" ").length);
          if (g < gap) { gap = g; best = i; }
        }
        lines = [words.slice(0, best).join(" "), words.slice(best).join(" ")];
      }
    }
    const el = h("span", { class: "letters" + (lines.length > 1 ? " two" : "") }, ...lines.map((l) => h("span", { "data-text": l }, l)));
    if (fitter) fitter.observe(el);
    return el;
  }
  const fitter = window.ResizeObserver ? new ResizeObserver((list) => requestAnimationFrame(() => list.forEach((x) => fit(x.target)))) : null;
  function fit(el) {
    const room = el.clientWidth;
    if (!room) return;                             // on a hidden tab: the observer calls again when it shows
    if (!el.isConnected) { fitter.unobserve(el); return; }
    for (const line of el.children) {
      const width = (w) => { line.style.setProperty("--w", w + "%"); return line.getBoundingClientRect().width; };
      line.style.removeProperty("font-size");
      if (width(125) <= room) continue;
      let lo = 62, hi = 125;
      if (width(lo) > room) {                      // too long even squeezed: smaller letters
        const size = parseFloat(getComputedStyle(line).fontSize);
        line.style.fontSize = Math.floor(size * room / line.getBoundingClientRect().width * 10) / 10 + "px";
        continue;
      }
      while (hi - lo > 1) { const mid = (lo + hi) / 2; width(mid) <= room ? (lo = mid) : (hi = mid); }
      width(lo);
    }
  }
  const refit = () => document.querySelectorAll(".letters").forEach(fit);
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(refit);
    document.fonts.addEventListener && document.fonts.addEventListener("loadingdone", refit);   // another style's lettering
  }
  window.addEventListener("marquee:style", () => requestAnimationFrame(() => { refit(); if (document.fonts && document.fonts.ready) document.fonts.ready.then(refit); }));
  /** Moving parts some styles add to the sign (needles, a tuning dial). Hidden in the others. */
  const decor = () => h("span", { class: "decor", "aria-hidden": "true" }, h("i"), h("i"), h("i"));

  let signsKey = "";
  function renderSigns() {
    const order = S.room === ALL ? [...S.rooms, ""] : [S.room, ...(S.room ? [""] : [])];
    const live = [...new Set(order)].map(eng).filter((e) => actById(e.current) && e.status !== "idle");
    // Only rebuild when something visible changed, so the bulbs don't stutter with every step.
    const key = JSON.stringify([S.room, S.activities.length, live.map((e) => { const a = actById(e.current); return [e.room, a.id, a.name, a.description, a.icon, e.status, e.phase === "fix"]; })]);
    if (key === signsKey) return;
    signsKey = key;
    $("#signs").replaceChildren(...(live.length ? live.map(sign) : [h("div", { class: "sign" },
      h("div", { class: "face" }, letters("Nothing on"), h("span", { class: "sign-note" }, S.activities.length ? "Pick something to start" : "Add an activity in Settings"), decor()))]));
  }
  function sign(e) {
    const a = actById(e.current), busy = isBusy(e) || e.phase === "fix" && e.status !== "error";
    const state = e.status === "error" ? "error" : busy ? "busy" : "on";
    const note = e.status === "error" ? "Something didn't work. Try Fix." : e.phase === "fix" ? "Fixing…"
      : e.status === "starting" ? "Starting…" : e.status === "stopping" ? "Turning off…" : a.description || "Tap for the remote";
    const el = h("div", { class: "sign " + state },
      h("button", { class: "face", type: "button", "aria-label": `${a.name}. ${note}. Open the remote`, onclick: () => {
        if (e.room !== S.room) S.sheetRoom = e.room;
        usesRemote(a) ? window.Marquee.remote.open(null) : openSheet();
      } }, letters(a.name), h("span", { class: "sign-note" }, note), decor()));
    return h("div", { class: "sign-block" },
      S.room === ALL && roomsOn() ? h("div", { class: "room-head" }, h("span", { class: "rh-ico" }, roomIcon(e.room)), roomLabel(e.room)) : null,
      el,
      h("div", { class: "sign-acts" },
        h("button", { class: "ghost", type: "button", onclick: () => openFix(a) }, "Fix"),
        h("button", { class: "ghost danger", type: "button", disabled: e.status === "stopping", onclick: () => stopRoom(e.room) }, "Turn off")));
  }

  function activityRow(a) {
    const e = eng(a.room || "");
    const cur = e.current === a.id && e.status !== "idle";
    const state = !cur ? "" : e.status === "starting" ? "Starting…" : e.status === "stopping" ? "Turning off…" : e.status === "error" ? "Problem" : "On";
    return h("button", { class: "act" + (cur ? " current" : "") + (cur && e.status === "error" ? " error" : ""), onclick: () => startActivity(a) },
      h("span", { class: "ico" }, iconEl(a.icon)),
      h("span", {},
        h("div", { class: "name" }, a.name),
        a.description ? h("div", { class: "desc" }, a.description) : null,
        roomsOn() && S.room !== ALL && !a.room ? h("div", { class: "room-tag" }, "Whole house") : null),
      state ? h("span", { class: "state" }, state) : null);
  }

  function renderActivities() {
    renderSigns();
    const grid = $("#activityGrid");
    const acts = S.activities.filter((a) => inRoom(a.room || ""));
    if (S.room !== ALL || !roomsOn()) { grid.replaceChildren(...acts.map(activityRow)); return; }
    const groups = [...S.rooms, ""].map((r) => [r, acts.filter((a) => (a.room || "") === r)]).filter(([, l]) => l.length);
    grid.replaceChildren(...groups.flatMap(([r, l]) => [h("div", { class: "room-head" }, h("span", { class: "rh-ico" }, roomIcon(r)), roomLabel(r)), ...l.map(activityRow)]));
  }

  // -- where to go next
  /** The activity that's on in the room this device is showing (for all rooms: if only one is). */
  function runningHere() {
    const on = viewRooms().filter((r) => r !== ALL).map(eng).filter((e) => e.current && e.status === "active");
    return on.length === 1 && usesRemote(actById(on[0].current)) ? on[0] : null;
  }
  const usesRemote = (a) => { const c = (a && a.controls) || {}; return !!(c.navigation || c.transport || c.volume || ((a && a.buttons) || []).length); };

  /** After you stop an activity from the remote, there's nothing left to control: back to the activities. */
  function follow() {
    if (S.goHome && !window.Marquee.remote.live()) {
      S.goHome = false;
      if (S.view === "remote") showView("activities");
    }
  }

  /** Starting an activity goes to its remote straight away, with the progress sheet on top. So the
      remote is there when the sheet closes, however long the steps take and even if one fails
      (the sheet then stays up, with Fix on it). Never for something another phone started. */
  function startActivity(a) {
    const room = a.room || "";
    const e = eng(room);
    S.sheetPinned = true; S.sheetRoom = room;
    if (e.current === a.id && e.status === "starting") { if (usesRemote(a)) window.Marquee.remote.open(null); openSheet(); renderSheet(); return; }
    // Already on: go to its remote. Starting it again would resend everything, including the
    // start volume. (Fix > Resend everything does that on purpose.)
    if (e.current === a.id && e.status === "active" && window.Marquee.remote) { S.sheetPinned = false; window.Marquee.remote.open(null); return; }
    S.goHome = false;
    const before = { ...e };
    setEng(room, { current: a.id, status: "starting", phase: "start", steps: [], error: null });
    if (usesRemote(a)) window.Marquee.remote.open(null);
    openSheet(); renderSheet(); renderActivities(); renderHeader();
    attempt(room, before, api(`/api/activities/${encodeURIComponent(a.id)}/start`, "POST"), "activities");
  }
  /** The screen shows "Starting…" straight away; if the request never got through, put it back. */
  function attempt(room, before, request, back) {
    request.catch((err) => {
      S.goHome = false;
      setEng(room, before); closeSheet(); renderActivities(); renderHeader(); renderRemote();
      if (back && S.view === "remote") showView(back);
      toast(err.message, true, 5000);
    });
  }

  const q = (room) => "?room=" + encodeURIComponent(room);
  $("#offBtn").addEventListener("click", () => {
    S.sheetPinned = true;
    if (S.room === ALL || !roomsOn() && !eng("").current) {
      const was = { ...eng(ALL) };
      S.sheetRoom = ALL; setEng(ALL, { steps: [], status: "stopping", phase: "all_off" });
      openSheet(); renderSheet();
      return attempt(ALL, was, api("/api/all-off", "POST"));
    }
    stopRoom(S.room);
  });
  function stopRoom(room) {
    const e = eng(room), before = { ...e };
    S.sheetPinned = true; S.sheetRoom = room;
    setEng(room, { steps: [], status: "stopping" });
    openSheet(); renderSheet(); renderActivities();
    attempt(room, before, api((e.current ? "/api/activity/stop" : "/api/all-off") + q(room), "POST"));
  }

  // -- progress sheet
  function openSheet() { clearTimeout(sheetTimer); $("#sheetWrap").classList.add("open"); $("#sheetWrap").setAttribute("aria-hidden", "false"); }
  function closeSheet() { S.sheetPinned = false; $("#sheetWrap").classList.remove("open"); $("#sheetWrap").setAttribute("aria-hidden", "true"); }
  $("#sheetClose").addEventListener("click", closeSheet);
  $("#sheetWrap").addEventListener("click", (e) => { if (e.target.id === "sheetWrap") closeSheet(); });
  $("#sheetCancel").addEventListener("click", () => run(api("/api/activity/cancel" + (S.sheetRoom === ALL ? "" : q(S.sheetRoom)), "POST")));

  function renderSheet() {
    const e = eng(S.sheetRoom), a = actById(e.current);
    const phase = { start: "Starting", stop: "Stopping", all_off: "Power off", fix: "Fixing" }[e.phase] || "Activity";
    $("#sheetPhase").textContent = phase;
    const place = S.sheetRoom === ALL || !S.sheetRoom ? "Everything" : S.sheetRoom;
    $("#sheetTitle").textContent = e.phase === "all_off" ? place : (a?.name ?? place);
    const st = $("#sheetStatus");
    const busy = e.status === "starting" || e.status === "stopping" || e.phase === "fix";
    st.textContent = busy ? "Working…" : e.status === "error" ? "Problem" : e.status === "active" ? "Ready" : "Done";
    st.className = "sheet-status" + (e.status === "error" ? " error" : busy ? "" : " ok");
    $("#sheetCancel").classList.toggle("hidden", !busy);
    $("#sheetFix").classList.toggle("hidden", !(e.status === "error" && a));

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

  // -- fix
  // Like a universal remote's Help button: resend a device's start commands (or all of them)
  // when something didn't turn on or didn't switch input.

  /** The running activity Fix applies to in this view: this room's, else a house-wide one. */
  function fixTarget() {
    const rooms = S.room === ALL ? Object.keys(S.engines).filter((r) => r !== ALL) : [S.room, ...(S.room ? [""] : [])];
    const live = rooms.map(eng).filter((e) => e.current && (e.status === "active" || e.status === "error"));
    if (live.length !== 1) return null;            // nothing running, or ambiguous on "All rooms"
    const act = actById(live[0].current);
    return act ? { act, engine: live[0] } : null;
  }

  // A command's values: a list where the driver knows the choices, a number or text box otherwise.
  function openArgs(d, command, specs, send) {
    const pretty = (s) => s.replace(/_/g, " ").replace(/^./, (x) => x.toUpperCase()).replace(/\bhdmi\b/gi, "HDMI");
    $("#argsTitle").textContent = `${d.name}: ${pretty(command)}`;
    $("#argsHelp").textContent = ((specs[0] && specs[0].help) || "").replace(/`+/g, "");
    const fields = specs.map((spec) => {
      let control;
      if (spec.choices) {
        control = h("select", {},
          spec.required ? null : h("option", { value: "" }, "(default)"),
          ...spec.choices.map((v) => h("option", { value: v, selected: spec.default != null && String(spec.default) === v }, v)));
      } else if (spec.type === "bool") {
        control = h("select", {}, h("option", { value: "true", selected: spec.default !== false }, "On"),
          h("option", { value: "false", selected: spec.default === false }, "Off"));
      } else {
        control = h("input", { type: spec.type === "text" ? "text" : "number", step: spec.type === "int" ? "1" : "any",
          autocomplete: "off", autocapitalize: "off", spellcheck: "false",
          value: spec.default != null ? String(spec.default) : "", placeholder: spec.required ? "" : "optional" });
      }
      return { spec, control, el: h("label", { class: "field" }, h("span", { class: "flabel" }, pretty(spec.name)), control) };
    });
    $("#argsForm").replaceChildren(...fields.map((f) => f.el));
    const submit = () => {
      const args = {};
      for (const { spec, control } of fields) {
        const raw = control.value.trim();
        if (raw === "") {
          if (spec.required) { control.focus(); return toast(`${pretty(spec.name)} is needed`, true); }
          continue;
        }
        if (spec.type === "bool") args[spec.name] = raw === "true";
        else if (spec.type === "int" || spec.type === "number") {
          const n = Number(raw);
          if (Number.isNaN(n)) { control.focus(); return toast(`${pretty(spec.name)} must be a number`, true); }
          args[spec.name] = spec.type === "int" ? Math.round(n) : n;
        } else args[spec.name] = raw;
      }
      $("#argsModal").classList.add("hidden");
      send(command, args);
    };
    $("#argsSend").onclick = submit;
    $("#argsForm").onsubmit = (e) => { e.preventDefault(); submit(); };
    $("#argsForm").onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); submit(); } };
    $("#argsModal").classList.remove("hidden");
    const first = fields[0] && fields[0].control;
    if (first && first.tagName === "INPUT") setTimeout(() => first.focus(), 50);
  }

  async function openFix(act) {
    act = act || (fixTarget() || {}).act;
    if (!act) return toast("Nothing is running to fix", true);
    let plan = [];
    try { plan = await api(`/api/activities/${encodeURIComponent(act.id)}/fix`); } catch (e) { return toast(e.message, true); }
    const go = (device) => {
      $("#fixModal").classList.add("hidden");
      S.sheetPinned = true; S.sheetRoom = act.room || "";
      const before = { ...eng(S.sheetRoom) };
      setEng(S.sheetRoom, { steps: [], phase: "fix" });
      openSheet(); renderSheet();
      attempt(S.sheetRoom, before, api(`/api/activities/${encodeURIComponent(act.id)}/fix`, "POST", device ? { device } : {}));
    };
    $("#fixTitle").textContent = `Fix ${act.name}`;
    const pretty = (c) => c.replace(/_/g, " ").replace(/^./, (x) => x.toUpperCase());
    // Send one command on its own (forced, so "already on" never swallows it): handy for IR,
    // where a code can simply not land.
    const sendOne = async (p, c, btn) => {
      btn.disabled = true;
      try {
        const r = await api(`/api/devices/${encodeURIComponent(p.device)}/commands/${encodeURIComponent(c)}`, "POST", { force: true });
        toast(r && r.skipped ? `${p.name}: ${pretty(c)} skipped (${r.reason})` : `${p.name}: sent ${pretty(c)}`);
      } catch (e) { toast(e.message, true); } finally { btn.disabled = false; }
    };
    $("#fixList").replaceChildren(...plan.map((p) => {
      const d = S.devices[p.device] || {};
      const codes = h("details", { class: "fx-codes" },
        h("summary", {}, "Send a code…"),
        h("div", { class: "fx-chips" }, ...(p.commands || []).map((c) => {
          const b = h("button", { type: "button", class: "rchip" }, pretty(c));
          b.onclick = () => sendOne(p, c, b);
          return b;
        })),
        p.assumed ? h("p", { class: "fx-note" },
          `Marquee can't see this device; it thinks it's ${p.power || "off"}. A power toggle flips that guess. `,
          h("button", { type: "button", class: "linkish", onclick: async () => {
            try {
              await api(`/api/devices/${encodeURIComponent(p.device)}/commands/sync_state`, "POST", { power: p.power === "on" ? "off" : "on" });
              toast(`${p.name} marked ${p.power === "on" ? "off" : "on"} (nothing sent)`);
              $("#fixModal").classList.add("hidden");
            } catch (e) { toast(e.message, true); }
          } }, `It's actually ${p.power === "on" ? "off" : "on"}`)) : null);
      return h("div", { class: "fx-row" },
        h("button", { type: "button", class: "fx-main", onclick: () => go(p.device) },
          h("span", { class: "fx-ico" }, iconEl(d.icon, "remote")),
          h("span", {}, h("div", { class: "fx-name" }, p.name), h("div", { class: "fx-steps" }, p.steps.map((x) => x.replace(/^[^:]*:\s*/, "")).join(" · ") || "No start step")),
          h("span", { class: "fx-go" }, p.steps.length ? "Resend" : "")),
        p.commands && p.commands.length ? codes : null);
    }));
    $("#fixAll").onclick = () => go(null);
    $("#fixModal").classList.remove("hidden");
  }
  $("#sheetFix").addEventListener("click", () => { closeSheet(); openFix(actById(eng(S.sheetRoom).current)); });
  $("#fixClose").addEventListener("click", () => $("#fixModal").classList.add("hidden"));
  $("#argsClose").addEventListener("click", () => $("#argsModal").classList.add("hidden"));
  ["fixModal", "argsModal"].forEach((id) => $("#" + id).addEventListener("click", (e) => { if (e.target.id === id) e.target.classList.add("hidden"); }));
  // Escape closes whatever is on top (except the token prompt, which is needed to go on).
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    const modal = [...document.querySelectorAll(".modal:not(.hidden)")].pop();
    if (modal) { if (modal.id !== "tokenModal") modal.classList.add("hidden"); return; }
    const sheet = document.querySelector(".msheet-wrap.open");
    if (sheet) sheet.click(); else if ($("#sheetWrap").classList.contains("open")) closeSheet();
  });

  // -- remote (implemented in remote.js)
  function renderRemote() { window.Marquee.remote && window.Marquee.remote.render(); }
  function renderRemoteState() { window.Marquee.remote && window.Marquee.remote.update(); }

  // -- devices
  function renderDevices() {
    const devs = S.order.map((id) => S.devices[id]).filter((d) => inRoom(d.room || ""));
    if (S.room !== ALL || !roomsOn()) { $("#deviceList").replaceChildren(...devs.map(deviceCard)); return; }
    const groups = [...S.rooms, ""].map((r) => [r, devs.filter((d) => (d.room || "") === r)]).filter(([, l]) => l.length);
    $("#deviceList").replaceChildren(...groups.flatMap(([r, l]) => [h("div", { class: "room-head" }, h("span", { class: "rh-ico" }, roomIcon(r)), r || "Shared"), ...l.map(deviceCard)]));
  }
  function renderDevice(d) {
    const old = document.getElementById("dev-" + d.id);
    if (!old) return;                       // not shown in this room
    const fresh = deviceCard(d);
    if (fresh._html === old._html) return;  // nothing visible changed (e.g. only the play position)
    // Don't pull a list out from under a finger: redraw once the open list is done with.
    const busy = document.activeElement;
    if (busy && busy.tagName === "SELECT" && old.contains(busy)) {
      if (!old._waiting) { old._waiting = true; busy.addEventListener("blur", () => setTimeout(() => { old._waiting = false; renderDevice(d); }), { once: true }); }
      return;
    }
    const open = old.querySelector("details")?.open;
    if (open) fresh.querySelector("details").open = true;
    old.replaceWith(fresh);
  }
  const inputLists = {};      // device id -> [{value, code, label}] once loaded
  async function loadInputs(id) {
    if (inputLists[id] && inputLists[id].live) return;
    try {
      const r = await api(`/api/devices/${encodeURIComponent(id)}/inputs`);
      const label = (i) => i.name + (i.detail && i.detail !== i.name ? ` · ${i.detail}` : "");
      inputLists[id] = r.inputs.map((i) => ({ value: i.value, code: i.code, label: label(i) }));
      inputLists[id].live = r.live;
      if (S.devices[id]) renderDevice(S.devices[id]);
    } catch { /* keep the short list */ }
  }
  function deviceCard(d) {
    const s = d.state || {};
    const power = s.power || "unknown";
    const hasPower = d.commands.includes("power_on") || d.commands.includes("power_off");
    const send = (command, args) => run(api(`/api/devices/${encodeURIComponent(d.id)}/commands/${encodeURIComponent(command)}`, "POST", args));

    const chips = [];
    if (d.error) chips.push(h("span", { class: "chip warn" }, d.error));
    if (s.online === false) chips.push(h("span", { class: "chip warn" }, "Offline"));
    chips.push(h("span", { class: "chip" + (s.assumed ? " assumed" : "") }, power.replace(/^./, (x) => x.toUpperCase()) + (s.assumed ? " (assumed)" : "")));
    if (s.input) chips.push(h("span", { class: "chip" }, "Input " + s.input));
    if (s.volume != null) chips.push(h("span", { class: "chip" }, "Volume " + s.volume));
    if (s.muted) chips.push(h("span", { class: "chip warn" }, "Muted"));
    if (s.app) chips.push(h("span", { class: "chip" }, s.app));
    if (s.scene) chips.push(h("span", { class: "chip" }, "Scene " + s.scene));
    if (s.brightness != null) chips.push(h("span", { class: "chip" }, s.brightness + "%"));
    if (s.lamp_hours != null) chips.push(h("span", { class: "chip" }, s.lamp_hours + " lamp hours"));
    if (s.sound_mode) chips.push(h("span", { class: "chip" }, s.sound_mode));
    if (s.player_status && s.player_status !== power) chips.push(h("span", { class: "chip" }, s.player_status.replace(/_/g, " ")));

    const cmdButtons = d.commands.filter((c) => !HIDDEN_CMDS.has(c)).map((c) =>
      h("button", {
        onclick: () => {
          // Ask for the values a command needs (the server reads them from the driver);
          // commands with only optional values (volume_up's steps) just send.
          const specs = (d.command_args || {})[c] || [];
          if (!specs.some((x) => x.required)) return send(c);
          openArgs(d, c, specs, send);
        },
      }, c.replace(/_/g, " ")));

    // Explicit on/off. The round power button picks one from the believed state, which can be
    // wrong; these always send, even if Marquee thinks the device is already in that state.
    const powerButtons = ["power_on", "power_off"].filter((c) => d.commands.includes(c)).map((c) =>
      h("button", { class: "pwr-cmd", onclick: () => send(c, { force: true }) }, c === "power_on" ? "Power on" : "Power off"));
    // Straight to this device's remote, with or without an activity running.
    if (["navigation", "transport", "touchpad", "volume"].some((c) => (d.capabilities || []).includes(c)))
      powerButtons.unshift(h("button", { class: "pwr-cmd", onclick: () => window.Marquee.remote && window.Marquee.remote.open(d.id) }, "Remote"));

    // Input switcher: your named inputs at first; the full list (standard inputs plus the names
    // set on the device) loads when Controls is opened.
    let inputSel = null;
    if (d.commands.includes("set_input")) {
      const list = inputLists[d.id] || (d.inputs || []).map((i) => ({ value: i, code: i, label: i }));
      const cur = String(s.input ?? "").toLowerCase();
      inputSel = h("select", { "aria-label": `${d.name} input`, onchange: (e) => e.target.value && send("set_input", { input: e.target.value }) },
        h("option", { value: "" }, list.length ? "Input…" : "Input… (open to load)"),
        ...list.map((i) => h("option", { value: i.value, selected: !!cur && (i.value.toLowerCase() === cur || i.code.toLowerCase() === cur) }, i.label)));
    }
    const sync = d.commands.includes("sync_state")
      ? h("button", { onclick: () => send("sync_state", { power: power === "on" ? "off" : "on" }) }, `mark as ${power === "on" ? "off" : "on"}`)
      : null;

    const card = h("div", { class: "dev", id: "dev-" + d.id },
      h("div", { class: "dev-top" },
        h("div", { class: "dev-ico" }, iconEl(d.icon, "remote")),
        h("div", { class: "dev-main" },
          h("div", { class: "dev-name" }, d.name),
          h("div", { class: "chips" }, chips)),
        hasPower ? h("button", {
          class: "pwr " + power, "aria-label": `Power ${d.name}`,
          onclick: () => send(power === "on" || power === "warming" ? "power_off" : "power_on"),
        }, icon("i-power")) : null,
      ),
      (powerButtons.length || cmdButtons.length || inputSel || sync) ? h("details", { class: "dev-more",
        ontoggle: (e) => { if (e.target.open && inputSel) loadInputs(d.id); } },
        h("summary", {}, "Controls"),
        h("div", { class: "cmds" }, ...powerButtons, inputSel, ...cmdButtons, sync,
          d.can_read_state ? h("button", { onclick: () => run(api(`/api/devices/${encodeURIComponent(d.id)}/refresh`, "POST")) }, "refresh") : null),
      ) : null,
    );
    card._html = card.innerHTML;
    return card;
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
    S.view = name; document.body.dataset.view = name;
    const tabName = name === "log" ? "settings" : name;          // the log lives under Settings
    document.querySelectorAll(".tabs button").forEach((x) => x.classList.toggle("on", x.dataset.view === tabName));
    document.querySelectorAll(".view").forEach((v) => v.classList.toggle("active", v.id === "view-" + name));
    window.scrollTo({ top: 0 });
    viewListeners.forEach((fn) => fn(name));
  }
  document.querySelectorAll(".tabs button").forEach((b) => b.addEventListener("click", () => {
    if (window.Marquee.beforeLeave && !window.Marquee.beforeLeave(b.dataset.view)) return;
    showView(b.dataset.view);
  }));

  $("#now").addEventListener("click", () => {
    const to = window.Marquee.remote.live() ? "remote" : "activities";
    if (window.Marquee.beforeLeave && !window.Marquee.beforeLeave(to)) return;
    if (to === "remote") window.Marquee.remote.open(null); else showView(to);
  });
  $("#logBack").addEventListener("click", () => showView("settings"));

  // Shared helpers for settings.js
  window.Marquee = {
    letters, api, h, icon, iconEl, toast, run, S, ALL, eng, openFix, inRoom: (r) => inRoom(r || ""), roomsOn: () => roomsOn(),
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
