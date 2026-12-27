/* Marquee remote: touchpad, Now Playing, keyboard and app launcher, modeled on
   the iOS Remote app. Works with any device: true swipes on devices with the
   "touchpad" capability (Apple TV), arrow keys for everything else. */
(() => {
  "use strict";
  const M = window.Marquee;
  const { api, h, icon, toast, S } = M;
  const $ = (s) => document.querySelector(s);
  const put = (el, ...kids) => el.replaceChildren(...kids.flat().filter((k) => k != null && k !== false));

  let mode = safeGet("marquee.remoteMode") || "touchpad";
  let shape = "";            // structural signature; re-render only when it changes
  let artworkKey = null, artworkUrl = null, scrubbing = false;
  let kbTimer = null;
  let target = null;         // device id when controlling one device directly (no activity needed)

  function safeGet(k) { try { return localStorage.getItem(k); } catch { return null; } }
  function safeSet(k, v) { try { localStorage.setItem(k, v); } catch { /* ignore */ } }
  // The running activity this remote drives: this room's, else a house-wide one. On "All
  // rooms", the room last acted on comes first.
  function liveEngine() {
    const rooms = S.room === M.ALL
      ? [S.sheetRoom, ...Object.keys(S.engines)].filter((r) => r !== M.ALL)
      : [S.room, ""];
    for (const r of rooms) {
      const e = M.eng(r);
      if (e.current && ["active", "starting", "error"].includes(e.status)) return e;
    }
    return null;
  }
  const actNow = () => { const e = liveEngine(); return e ? S.activities.find((a) => a.id === e.current) : null; };
  const has = (dev, cap) => !!dev && (dev.capabilities || []).includes(cap);
  // Something a touchpad or arrows can drive (a speaker with only play/pause isn't).
  const steerable = (dev) => (dev && (has(dev, "navigation") || has(dev, "touchpad") || can(dev, "up")) ? dev : null);
  const can = (dev, cmd) => !!dev && (dev.commands || []).includes(cmd);
  const fmt = (t) => {
    if (t == null || isNaN(t)) return "--:--";
    t = Math.max(0, Math.round(t));
    const hh = Math.floor(t / 3600), mm = Math.floor((t % 3600) / 60), ss = t % 60;
    return (hh ? hh + ":" + String(mm).padStart(2, "0") : mm) + ":" + String(ss).padStart(2, "0");
  };
  /** Fill a slider's track up to its thumb. */
  /** How far along a slider is, for its fill and (--v, 0 to 1) for the volume meter some styles have. */
  const paint = (r) => {
    const v = (r.value - r.min) / ((r.max - r.min) || 1), box = r.closest(".vol-wrap");
    r.style.setProperty("--p", v * 100 + "%"); r.style.setProperty("--v", v);
    if (box) box.style.setProperty("--v", v);
  };
  const vibrate = () => navigator.vibrate && navigator.vibrate(8);

  function send(dev, command, args) {
    if (!dev) return Promise.resolve();
    return api(`/api/devices/${encodeURIComponent(dev.id)}/commands/${encodeURIComponent(command)}`, "POST", args || undefined)
      .catch((e) => toast(e.message, true));
  }

  // Press and hold to repeat. Never more than one request in flight (the next goes when the last
  // one has finished), and the repeat stops on release, cancel, losing the pointer, the app going
  // to the background, a redraw that removes the button, or after HOLD_MAX_MS as a last resort.
  const HOLD_DELAY_MS = 450, HOLD_GAP_MS = 120, HOLD_MAX_MS = 8000;
  let stopHold = () => {};
  let volDragging = false;
  ["pointerup", "pointercancel", "blur"].forEach((ev) => window.addEventListener(ev, () => stopHold(), true));
  document.addEventListener("visibilitychange", () => { if (document.hidden) stopHold(); });

  const CONTROLLABLE = ["navigation", "transport", "touchpad", "volume"];
  const activityLive = () => !!actNow();

  // Devices you can drive straight from the Remote tab, in config order.
  const controllable = () => Object.values(S.devices).filter((d) => M.inRoom(d.room) && CONTROLLABLE.some((c) => has(d, c)));

  function devices() {
    const a = activityLive() ? actNow() : null;
    // controls come from the server already filled in (explicit settings, else worked out)
    const c = (a && a.controls) || {};
    const avol = S.devices[c.volume];
    const d = target && S.devices[target];
    if (d) {
      const drives = ["navigation", "transport", "touchpad"].some((k) => has(d, k));
      const receiver = controllable().find((x) => has(x, "volume") && has(x, "input") && !has(x, "navigation"));
      return { act: a, dev: d, nav: steerable(d), tr: drives ? d : null,
               vol: has(d, "volume") ? d : (avol || receiver || null) };
    }
    return { act: a, dev: null, nav: steerable(S.devices[c.navigation]), tr: S.devices[c.transport], vol: avol };
  }

  /** Whose Now Playing to show: the device picked above, else the activity's playback device, else
      any other player in the activity that's playing something. With nothing playing anywhere, one
      that can explain why it can't tell (media_note). */
  function npDevice() {
    const { act, dev, nav, tr } = devices();
    const list = (dev ? [dev] : [tr, nav, ...((act && act.devices) || []).map((id) => S.devices[id]).filter(steerable)])
      .filter((d) => has(d, "now_playing"));
    const st = (d) => d.state || {};
    return list.find((d) => st(d).media_title) || list.find((d) => st(d).media_note && st(d).power !== "off") || null;
  }

  function live() {
    if (target && !S.devices[target]) target = null;  // device removed
    return activityLive() || !!target;
  }

  // "Activity" + one chip per controllable device: the other way to reach a remote.
  function picker() {
    const devs = controllable();
    if (!devs.length) return null;
    const a = activityLive() ? actNow() : null;
    const chip = (id, label, ico) => h("button", {
      class: "rchip" + ((target || null) === id ? " on" : ""),
      onclick: () => { target = id; vibrate(); render(); },
    }, ico, label);
    return h("div", { class: "rpicker", role: "tablist", "aria-label": "What to control" },
      a ? chip(null, a.name, M.iconEl(a.icon)) : null,
      ...devs.map((d) => chip(d.id, d.name, M.iconEl(d.icon))));
  }

  // --------------------------------------------------------------- render
  function signature() {
    const { act, nav, tr, vol } = devices();
    const np = npDevice(), st = (np && np.state) || {};
    return JSON.stringify([target, activityLive(), act && act.id, nav && nav.id, tr && tr.id, vol && vol.id, mode,
      np && np.id, !!st.media_title, st.media_title ? "" : st.media_note, !!(nav && nav.state && nav.state.keyboard_focused)]);
  }

  function render() {
    stopHold();
    try { draw(); } catch (e) { showError(e); }
  }

  // Say what broke instead of leaving an empty screen (and never re-enter draw from here).
  function showError(e) {
    console.error("remote failed", e);
    shape = "";
    $("#remoteEmpty").classList.add("hidden");
    $("#remote").classList.remove("hidden");
    put($("#remote"), h("div", { class: "empty" },
      "The remote couldn't be drawn: " + (e && e.message ? e.message : e) +
      ". Please send this message along with which activity is running."));
  }

  function draw() {
    $("#remoteEmpty").classList.add("hidden");  // the picker below replaces the old empty state
    $("#remote").classList.remove("hidden");
    if (!live()) {
      shape = "";
      put($("#remote"), picker() || null,
        h("div", { class: "empty" }, controllable().length
          ? "Start an activity, or pick a device above to control it directly."
          : "Start an activity to use the remote."),
        h("button", { class: "primary to-acts", onclick: () => M.showView("activities") }, "Choose an activity"));
      return;
    }
    shape = signature();
    const { act, dev, nav, tr, vol } = devices();
    const touchCapable = nav && (has(nav, "touchpad") || ["up", "down", "left", "right"].every((c) => can(nav, c)));
    const head = dev
      ? h("div", { class: "remote-head" },
          h("div", { class: "plate", role: "heading", "aria-level": "2" }, M.letters(dev.name, true)),
          can(dev, "power_toggle") || can(dev, "power_on")
            ? h("button", { class: "ghost", onclick: () => send(dev, (dev.state || {}).power === "on" ? "power_off" : "power_on", { force: true }) },
                (dev.state || {}).power === "on" ? "Turn off" : "Turn on")
            : null)
      : h("div", { class: "remote-head" },
          h("div", { class: "plate lit", role: "heading", "aria-level": "2" }, M.letters(act.name, true)),
          h("div", { class: "remote-acts" },
          h("button", { class: "ghost", onclick: () => M.openFix(act) }, "Fix"),
          h("button", { class: "ghost danger", onclick: () => {
            S.goHome = true;             // nothing left to control here: back to the activities
            const e = liveEngine();      // stop that activity's room, even when showing all rooms
            if (S.room === M.ALL && e) M.run(M.api("/api/activity/stop?room=" + encodeURIComponent(e.room || ""), "POST"));
            else M.offButton();
          } }, "Off")));

    const playing = nowPlaying(npDevice());
    $("#remote").classList.toggle("two", !!playing);     // wide screens: now playing sits beside the controls
    put($("#remote"),
      picker(),
      h("div", { class: "col" }, head,
      keyboardBanner(nav),
      nav ? h("div", { class: "seg small-seg" },
        ...[["touchpad", "Touchpad"], ["dpad", "Buttons"]].map(([k, l]) => h("button", {
          class: mode === k ? "on" : "", onclick: () => { mode = k; safeSet("marquee.remoteMode", k); render(); },
        }, l))) : null,
      nav ? (mode === "touchpad" && touchCapable ? touchpad(nav) : dpad(nav)) : null,
      nav || tr ? buttonRow(nav, tr) : null,
      vol ? volume(vol) : null,
      !nav && !tr && !vol ? h("div", { class: "empty" }, "Nothing to control here yet: set the activity's Remote devices in Settings, or pick a device above.") : null,
      act && !dev ? otherMenus(act, nav) : null,
      act && !dev ? quickButtons(act) : null),
      playing ? h("div", { class: "col" }, playing) : null,
    );
    const on = $(".rchip.on");
    if (on && on.scrollIntoView) on.scrollIntoView({ block: "nearest", inline: "nearest" });
    update();
  }

  function update() {
    try { refresh(); } catch (e) { showError(e); }
  }

  function refresh() {
    if (!live()) return render();
    if (signature() !== shape) return render();
    const { vol } = devices(), tr = npDevice();
    // volume
    const vs = (vol && vol.state) || {};
    const vn = $("#volNum");
    if (vn && !volDragging) vn.textContent = vs.volume != null ? String(vs.volume) : "--";
    const sl = $("#volSlider");
    if (sl && !volDragging) {
      sl.disabled = vs.volume == null;          // no reading yet: nothing sensible to show
      if (vs.volume != null) sl.value = String(vs.volume);
      paint(sl);
    }
    const mb = $("#muteBtn"); if (mb) { mb.classList.toggle("on", !!vs.muted); mb.textContent = vs.muted ? "Muted" : "Mute"; }
    // now playing
    const st = (tr && tr.state) || {};
    if ($("#npTitle")) {
      $("#npTitle").textContent = st.media_title || "";
      $("#npSub").textContent = [st.media_subtitle, st.media_app].filter(Boolean).join(" · ");
      const playing = st.media_state === "playing", pb = $("#npPlay");
      if (pb.dataset.playing !== String(playing)) {
        pb.dataset.playing = String(playing);
        pb.setAttribute("aria-label", playing ? "Pause" : "Play");
        put(pb, icon(playing ? "i-pause" : "i-play"));
      }
      tick();
      loadArtwork(tr);
    }
  }

  // --------------------------------------------------------------- now playing
  function nowPlaying(tr) {
    if (!tr) return null;
    if (!(tr.state || {}).media_title) return h("div", { class: "np np-note" },
      h("div", {}, tr.state.media_note),
      h("button", { class: "ghost", onclick: () => M.editDevice(tr.id) }, `Pair ${tr.name}`));
    const range = h("input", {
      type: "range", id: "npRange", min: 0, max: 1000, value: 0, step: 1,
      oninput: (e) => { scrubbing = true; paint(e.target); const d = (tr.state || {}).media_duration || 0; $("#npPos").textContent = fmt(d * e.target.value / 1000); },
      onchange: (e) => {
        const d = (tr.state || {}).media_duration || 0;
        scrubbing = false;
        if (d && can(tr, "set_position")) send(tr, "set_position", { position: Math.round(d * e.target.value / 1000) });
      },
    });
    const skip = (cmd) => can(tr, cmd) ? () => { vibrate(); send(tr, cmd); } : null;
    const chapters = can(tr, "next_chapter") && can(tr, "previous_chapter");
    const poster = (tr.state || {}).artwork_shape === "poster";
    return h("div", { class: "np" },
      h("div", { class: "np-top" },
        h("div", { class: "np-art" + (poster ? " poster" : ""), id: "npArt" }, icon("a-film")),
        h("div", { class: "np-meta" },
          h("div", { class: "np-title", id: "npTitle" }),
          h("div", { class: "np-sub", id: "npSub" }))),
      h("div", { class: "np-bar" }, range,
        h("div", { class: "np-times" }, h("span", { id: "npPos" }, "--:--"), h("span", { id: "npRem" }, "--:--"))),
      h("div", { class: "np-ctl" + (chapters ? " with-chapters" : "") },
        chapters ? h("button", { class: "ibig", "aria-label": "Previous chapter", onclick: skip("previous_chapter") }, icon("i-chprev")) : null,
        h("button", { class: "ibig", "aria-label": "Back 10 seconds", onclick: skip("skip_backward") || (() => send(tr, "rewind")) }, icon("i-back10")),
        h("button", { class: "ibig play", id: "npPlay", "aria-label": "Play/Pause", onclick: () => { vibrate(); send(tr, "play_pause"); } }, icon("i-playpause")),
        h("button", { class: "ibig", "aria-label": "Forward 10 seconds", onclick: skip("skip_forward") || (() => send(tr, "fast_forward")) }, icon("i-fwd10")),
        chapters ? h("button", { class: "ibig", "aria-label": "Next chapter", onclick: skip("next_chapter") }, icon("i-chnext")) : null));
  }

  function tick() {
    const tr = npDevice();
    const st = (tr && tr.state) || {};
    const r = $("#npRange");
    if (!r) return;
    let pos = st.media_position;
    if (pos != null && st.media_state === "playing" && st.media_updated_at) pos += Math.max(0, Date.now() / 1000 - st.media_updated_at);
    const d = st.media_duration;
    if (d && pos != null) pos = Math.min(pos, d);
    if (!scrubbing) {
      r.value = d && pos != null ? Math.round(pos / d * 1000) : 0;
      $("#npPos").textContent = fmt(pos);
      paint(r);
    }
    r.disabled = !d || !can(tr, "set_position");
    $("#npRem").textContent = d ? "-" + fmt(d - (pos || 0)) : "--:--";
  }
  setInterval(() => { if (!document.hidden && $("#npRange")) tick(); }, 1000);

  async function loadArtwork(tr) {
    const st = tr.state || {};
    const key = tr.id + ":" + (st.artwork_id || "");
    if (key === artworkKey) { if (artworkUrl) setArt(artworkUrl); return; }
    artworkKey = key;
    if (artworkUrl) { URL.revokeObjectURL(artworkUrl); artworkUrl = null; }
    if (!st.artwork_id) return;
    try {
      const r = await fetch(`/api/devices/${encodeURIComponent(tr.id)}/artwork`, { headers: M.authHeaders() });
      if (!r.ok) return;
      artworkUrl = URL.createObjectURL(await r.blob());
      setArt(artworkUrl);
    } catch { /* artwork is optional */ }
  }
  function setArt(url) {
    const panel = $(".np"); if (panel) panel.style.setProperty("--art", `url("${url}")`);
    const el = $("#npArt");
    if (el && !el.querySelector("img")) put(el, h("img", { src: url, alt: "" }));
    else if (el) el.querySelector("img").src = url;
  }

  // --------------------------------------------------------------- touchpad
  function touchpad(nav) {
    const native = has(nav, "touchpad") && can(nav, "swipe");
    const KEYS = { ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right", Enter: "select", Backspace: "back" };
    const pad = h("div", { class: "touchpad", role: "application", tabindex: "0",
      onkeydown: (e) => { if (KEYS[e.key]) { e.preventDefault(); send(nav, KEYS[e.key]); } }, "aria-label": "Touchpad. Swipe to move, tap to select." },
      h("span", { class: "tp-hint" }, "Swipe to move · Tap to select"));
    let sx = 0, sy = 0, st = 0, lastX = 0, lastY = 0, holdTimer = null, held = false, moved = 0;
    const ripple = (x, y) => {
      const r = pad.getBoundingClientRect();
      const dot = h("span", { class: "tp-dot", style: `left:${x - r.left}px;top:${y - r.top}px` });
      pad.append(dot); setTimeout(() => dot.remove(), 450);
    };
    pad.addEventListener("pointerdown", (e) => {
      e.preventDefault(); pad.setPointerCapture(e.pointerId);
      sx = lastX = e.clientX; sy = lastY = e.clientY; st = Date.now(); held = false; moved = 0;
      holdTimer = setTimeout(() => {
        // Press and hold = long select (context menus on Apple TV)
        held = true; vibrate();
        send(nav, can(nav, "select_hold") ? "select_hold" : "select");
      }, 650);
    });
    pad.addEventListener("pointermove", (e) => {
      const d = Math.hypot(e.clientX - sx, e.clientY - sy);
      if (d > 10) clearTimeout(holdTimer);
      // Continuous scrolling for arrow-key devices: one step per ~70px of travel.
      if (!native && !held) {
        const dx = e.clientX - lastX, dy = e.clientY - lastY;
        if (Math.max(Math.abs(dx), Math.abs(dy)) > 70) {
          const dir = Math.abs(dx) > Math.abs(dy) ? (dx > 0 ? "right" : "left") : (dy > 0 ? "down" : "up");
          send(nav, dir); vibrate(); moved++;
          lastX = e.clientX; lastY = e.clientY;
        }
      }
    });
    const end = (e) => {
      clearTimeout(holdTimer);
      if (held) return;
      const dx = e.clientX - sx, dy = e.clientY - sy, dist = Math.hypot(dx, dy), dt = Date.now() - st;
      if (dist < 12 && dt < 500) { ripple(e.clientX, e.clientY); vibrate(); send(nav, "select"); return; }
      if (dist < 25) return;
      const dir = Math.abs(dx) > Math.abs(dy) ? (dx > 0 ? "right" : "left") : (dy > 0 ? "down" : "up");
      if (native) {
        const speed = dist / Math.max(dt, 60);          // px/ms: flicks travel further
        send(nav, "swipe", { direction: dir, distance: Math.min(2, Math.max(0.3, dist / 220 + speed * 0.3)) });
      } else if (!moved) {
        send(nav, dir);
      }
      vibrate();
    };
    pad.addEventListener("pointerup", end);
    pad.addEventListener("pointercancel", () => clearTimeout(holdTimer));
    return pad;
  }

  function dpad(nav) {
    const b = (cls, cmd, label, ic) => h("button", { class: "d " + cls, "aria-label": label, onclick: () => { vibrate(); send(nav, cmd); } }, ic ? icon(ic) : label);
    return h("div", { class: "dpad" },
      b("up", "up", "Up", "i-chev"), b("left", "left", "Left", "i-chev"), b("ok", "select", "OK"),
      b("right", "right", "Right", "i-chev"), b("down", "down", "Down", "i-chev"));
  }

  // --------------------------------------------------------------- buttons
  function holdable(label, ic, tap, hold, cls = "") {
    let t = null, fired = false;
    return h("button", {
      class: "rbtn " + cls, "aria-label": label,
      onpointerdown: () => { fired = false; if (hold) t = setTimeout(() => { fired = true; vibrate(); hold(); }, 550); },
      onpointerup: () => { clearTimeout(t); if (!fired) { vibrate(); tap(); } },
      onpointerleave: () => clearTimeout(t),
      onclick: (e) => { if (e.detail === 0) tap(); },      // keyboard or screen reader, not a finger
    }, ic ? icon(ic) : null, h("span", {}, label));
  }

  function buttonRow(nav, tr) {
    const isATV = nav && nav.type === "appletv";
    return h("div", { class: "rrow" },
      nav ? holdable(isATV ? "Menu" : "Back", "i-back", () => send(nav, "back"), can(nav, "top_menu") ? () => send(nav, "top_menu") : null) : null,
      nav ? holdable(isATV ? "TV" : "Home", "i-tvhome", () => send(nav, "home"),
        can(nav, "control_center") ? () => send(nav, "control_center") : null) : null,
      nav && !isATV && can(nav, "menu") ? holdable("Menu", "i-menu", () => send(nav, "menu")) : null,
      nav && !isATV && can(nav, "pop_menu") ? holdable("Pop-up", "i-popup", () => send(nav, "pop_menu")) : null,
      !nav && can(tr, "previous") ? holdable("Previous", "i-chprev", () => send(tr, "previous")) : null,
      tr ? holdable("Play/Pause", "i-playpause", () => send(tr, "play_pause")) : null,
      !nav && can(tr, "next") ? holdable("Next", "i-chnext", () => send(tr, "next")) : null,
      has(nav, "keyboard") ? holdable("Keyboard", "i-kbd", () => openKeyboard(nav)) : null,
      (has(tr, "apps") || has(nav, "apps")) ? holdable("Apps", "i-apps", () => openApps(has(tr, "apps") ? tr : nav)) : null);
  }

  function repeatButton(attrs, run, content) {
    const btn = h("button", Object.assign({}, attrs, {
      onpointerdown: (e) => {
        e.preventDefault();
        stopHold();
        try { btn.setPointerCapture(e.pointerId); } catch (_) {}
        let on = true;
        const started = Date.now();
        const timer = setTimeout(async () => {
          while (on && btn.isConnected && Date.now() - started < HOLD_MAX_MS) {
            await run();
            await new Promise((res) => setTimeout(res, HOLD_GAP_MS));
          }
        }, HOLD_DELAY_MS);
        stopHold = () => { on = false; clearTimeout(timer); stopHold = () => {}; };
        vibrate(); run();
      },
      onpointerup: () => stopHold(),
      onpointercancel: () => stopHold(),
      onlostpointercapture: () => stopHold(),
      onclick: (e) => { if (e.detail === 0) run(); },      // keyboard or screen reader, not a finger
    }), content);
    return btn;
  }

  function volume(vol) {
    const rep = (action) => repeatButton(
      { class: "round", "aria-label": action === "volume_up" ? "Volume up" : "Volume down" },
      () => send(vol, action), icon(action === "volume_up" ? "i-plus" : "i-minus"));
    const buttons = h("div", { class: "vol" }, rep("volume_down"),
      h("div", { class: "vol-read" }, h("span", { class: "gauge", "aria-hidden": "true" }),
        h("div", { class: "vol-num", id: "volNum" }, "--"),
        h("button", { class: "mute", id: "muteBtn", onclick: () => send(vol, can(vol, "mute_toggle") ? "mute_toggle" : "mute") }, "Mute")),
      rep("volume_up"));
    // A slider where the device takes an absolute level (not IR). The level goes out once, when
    // you let go, and never past the device's own range (which includes its max_volume limit).
    const range = vol.volume_range;
    if (!range || !can(vol, "set_volume")) return buttons;
    const slider = h("input", {
      type: "range", class: "vol-slider", id: "volSlider", "aria-label": "Volume",
      min: String(range.min), max: String(range.max), step: String(range.step || 1),
    });
    const fmt = (v) => String(Number(v));
    slider.addEventListener("input", () => {
      volDragging = true; paint(slider);
      const vn = $("#volNum"); if (vn) vn.textContent = fmt(slider.value);
    });
    slider.addEventListener("change", () => {
      volDragging = false;
      vibrate();
      send(vol, "set_volume", { level: Number(slider.value) });
    });
    ["pointerup", "pointercancel", "blur"].forEach((ev) => slider.addEventListener(ev, () => setTimeout(() => { volDragging = false; }, 0)));
    return h("div", { class: "vol-wrap" }, buttons,
      h("div", { class: "vol-slide" },
        h("span", { class: "vol-end" }, fmt(range.min)), slider, h("span", { class: "vol-end" }, fmt(range.max))));
  }

  // Every device in the running activity that has a Menu key gets one, even when another device
  // drives the touchpad: e.g. a Zidoo in an activity whose remote is set to the Apple TV.
  function otherMenus(act, nav) {
    const ids = [...new Set([...(act.devices || []), ...Object.values(act.controls || {})])];
    const already = new Set((act.buttons || []).map((b) => b.device + "/" + b.command));   // has its own shortcut
    const devs = ids.map((id) => S.devices[id])
      .filter((d) => d && !already.has(d.id + "/menu") && d !== nav && d.type !== "appletv" && can(d, "menu"));
    if (!devs.length) return null;
    return h("div", { class: "quick" }, ...devs.flatMap((d) => [
      h("button", { onclick: () => { vibrate(); send(d, "menu"); } }, `${d.name} menu`),
      can(d, "pop_menu") ? h("button", { onclick: () => { vibrate(); send(d, "pop_menu"); } }, `${d.name} pop-up menu`) : null,
    ].filter(Boolean)));
  }

  function quickButtons(act) {
    if (!act.buttons || !act.buttons.length) return null;
    return h("div", { class: "quick" }, ...act.buttons.map((b) =>
      h("button", { onclick: () => send(S.devices[b.device] || { id: b.device }, b.command, b.args) }, b.label)));
  }

  // --------------------------------------------------------------- keyboard
  function keyboardBanner(nav) {
    if (!nav || !(nav.state || {}).keyboard_focused) return null;
    return h("button", { class: "kb-banner", onclick: () => openKeyboard(nav) },
      icon("i-kbd"), h("span", {}, `${nav.name} is asking for text. Tap to type.`));
  }

  function sheet(title, body, onClose) {
    const wrap = h("div", { class: "msheet-wrap", onclick: (e) => { if (e.target === wrap) close(); } });
    const close = () => { wrap.classList.remove("open"); setTimeout(() => wrap.remove(), 250); onClose && onClose(); };
    wrap.append(h("div", { class: "msheet" },
      h("div", { class: "grabber" }),
      h("div", { class: "msheet-head" }, h("h2", {}, title), h("button", { class: "ibtn", "aria-label": "Close", onclick: close }, icon("i-x"))),
      body));
    document.body.append(wrap);
    requestAnimationFrame(() => wrap.classList.add("open"));
    return close;
  }

  function openKeyboard(nav) {
    const live = can(nav, "text_set");
    const input = h("input", { class: "kb-input", type: "text", autocomplete: "off", autocapitalize: "off", spellcheck: "false", placeholder: "Type here" });
    input.addEventListener("input", () => {
      if (!live) return;
      clearTimeout(kbTimer);
      kbTimer = setTimeout(() => send(nav, "text_set", { text: input.value }), 250);
    });
    let close;
    const submit = () => {
      clearTimeout(kbTimer);
      // Just make sure the TV has the final text. No "select" afterwards: the Apple TV keeps focus
      // on a key of its on-screen keyboard (usually "a"), so select would type that letter.
      if (live) send(nav, "text_set", { text: input.value });
      else if (can(nav, "text_send")) send(nav, "text_send", { text: input.value });
      close();
    };
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") submit(); });
    close = sheet("Keyboard", h("div", { class: "kb" },
      input,
      h("p", { class: "fhelp" }, live ? "Text appears on the TV as you type." : "Press Send to type this on the TV."),
      h("div", { class: "actions" },
        can(nav, "text_clear") ? h("button", { class: "ghost", onclick: () => { input.value = ""; send(nav, "text_clear"); } }, "Clear") : h("span"),
        h("button", { class: "primary", onclick: submit }, live ? "Done" : "Send"))));
    setTimeout(() => input.focus(), 300);
  }

  // --------------------------------------------------------------- apps
  async function openApps(dev) {
    const grid = h("div", { class: "apps-grid" }, h("div", { class: "fhelp" }, "Loading apps…"));
    const filter = h("input", { class: "kb-input", type: "search", placeholder: "Search apps" });
    let list = [];
    const draw = () => {
      const q = filter.value.toLowerCase();
      put(grid, ...list.filter((a) => !q || a.name.toLowerCase().includes(q)).map((a) =>
        h("button", { class: "app", onclick: () => { vibrate(); send(dev, "launch_app", { app: a.id }); close(); } },
          h("span", { class: "app-ico" }, a.name.slice(0, 1).toUpperCase()), h("span", { class: "app-name" }, a.name))));
      if (!grid.children.length) put(grid, h("div", { class: "fhelp" }, list.length ? "No matches." : "No apps reported by this device."));
    };
    filter.addEventListener("input", draw);
    const close = sheet("Apps", h("div", { class: "apps" }, filter, grid));
    try { list = await api(`/api/devices/${encodeURIComponent(dev.id)}/apps`); } catch (e) { toast(e.message, true); }
    draw();
  }

  // Open the remote for one device (from the Devices tab).
  function open(id) { target = id; render(); M.showView("remote"); }

  // Another room picked: drop a device that isn't in it.
  function roomChanged() {
    if (target && !M.inRoom((S.devices[target] || {}).room)) target = null;
    shape = "";
    render();
  }

  M.remote = { render, update, open, roomChanged, live: () => !!liveEngine() };
})();
