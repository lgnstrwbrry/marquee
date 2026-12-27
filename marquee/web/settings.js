/* Marquee settings: add/edit devices, inputs, activities, secrets; raw YAML and backups. */
(() => {
  "use strict";
  const M = window.Marquee;
  const { api, h, icon, toast } = M;
  const root = document.getElementById("settings");

  const ALIASES = new Set(["marantz", "onkyo", "pioneer", "lg"]);
  const COMMON_KEYS = new Set(["id", "name", "type", "room", "inputs", "poll_interval", "wake_on_lan", "enabled"]);
  const STEP_KINDS = [["command", "Command"], ["delay", "Delay"], ["wait_for", "Wait for"], ["parallel", "Parallel"]];
  const STATE_KEYS = ["power", "input", "volume", "muted", "online"];
  // Smart argument editors for well-known commands.
  const ARG_SPECS = {
    set_input: [["input", "input"]], set_volume: [["level", "number"]], brightness: [["level", "number"]],
    launch_app: [["app", "apps"]], scene: [["scene", "scenes"]], hdmi_output: [["output", "hdmi_outputs"]],
    sound_mode: [["mode", "text"]], listening_mode: [["mode", "text"]], picture_mode: [["mode", "text"]],
    lens_memory: [["memory", "number"]], color: [["color", "text"]], color_temp: [["kelvin", "number"]],
    keypress: [["key", "text"]], raw: [["command", "text"]], remote: [["code", "text"]],
    mute: [["on", "bool"]], screen: [["on", "bool"]], volume_up: [["steps", "number?"]], volume_down: [["steps", "number?"]],
  };

  /** replaceChildren that skips null/false (conditional sections). */
  const put = (el, ...kids) => el.replaceChildren(...kids.flat().filter((k) => k != null && k !== false));

  let cfg = null, schema = null, tab = "devices", editor = null, loading = null;

  // ------------------------------------------------------------------ data
  async function load(force = false) {
    if (loading && !force) return loading;
    loading = (async () => {
      [cfg, schema] = await Promise.all([api("/api/config"), schema && !force ? schema : api("/api/config/schema")]);
    })();
    try { await loading; } finally { loading = null; }
  }
  const clone = (o) => JSON.parse(JSON.stringify(o ?? null));
  const slug = (s) => String(s || "").toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 48);
  const driverOf = (type) => (schema?.drivers || {})[type] || { options: [], input_presets: {}, capabilities: [] };
  const cfgDevice = (id) => (cfg?.devices || []).find((d) => d.id === id);
  const devName = (id) => cfgDevice(id)?.name || id;

  function liveCommands(devId) {
    const live = M.S.devices[devId];
    if (live && live.commands && live.commands.length) return live.commands;
    return schema?.standard_commands || [];
  }

  // ------------------------------------------------------------------ small widgets
  function field(label, control, help) {
    return h("label", { class: "field" }, h("span", { class: "flabel" }, label), control, help ? h("span", { class: "fhelp" }, help) : null);
  }
  function input(value, onInput, attrs = {}) {
    return h("input", { value: value ?? "", ...attrs, oninput: (e) => onInput(e.target.value) });
  }
  function numberInput(value, onInput, attrs = {}) {
    return h("input", {
      type: "number", step: "any", inputmode: "decimal", value: value ?? "", ...attrs,
      oninput: (e) => onInput(e.target.value === "" ? undefined : Number(e.target.value)),
    });
  }
  function select(options, value, onChange, attrs = {}) {
    return h("select", { ...attrs, onchange: (e) => onChange(e.target.value) },
      ...options.map(([v, label]) => h("option", { value: v, selected: String(v) === String(value ?? "") }, label)));
  }
  function toggle(value, onChange, label) {
    return h("label", { class: "switch" },
      h("input", { type: "checkbox", checked: !!value, onchange: (e) => onChange(e.target.checked) }),
      h("span", { class: "slider" }), label ? h("span", {}, label) : null);
  }
  function iconBtn(name, title, onclick, cls = "") {
    return h("button", { type: "button", class: "ibtn " + cls, title, "aria-label": title, onclick }, icon(name));
  }
  function datalist(id, values) {
    return h("datalist", { id }, ...values.map(([v, label]) => h("option", { value: v }, label)));
  }
  let dlCounter = 0;
  const dlId = () => "dl" + ++dlCounter;

  /** key/value rows editor bound to obj (mutated in place). */
  function kvEditor(obj, { keyPh = "name", valPh = "value", presets = null, multiline = false, onChange = () => {}, learn = null } = {}) {
    const wrap = h("div", { class: "kv" });
    const listId = presets ? dlId() : null;
    function draw() {
      const rows = Object.entries(obj).map(([k, v]) => {
        let key = k;
        const valueText = Array.isArray(v) ? v.join("\n") : (v ?? "");
        const keyIn = input(k, (nk) => {
          const val = obj[key]; delete obj[key];
          if (nk) { obj[nk] = val; key = nk; }
          onChange();
        }, { placeholder: keyPh, class: "kv-k" });
        const setVal = (nv) => {
          const lines = multiline ? nv.split("\n").map((x) => x.trim()).filter(Boolean) : null;
          obj[key] = multiline ? (lines.length > 1 ? lines : (lines[0] || "")) : nv;
          onChange();
        };
        const valIn = multiline
          ? h("textarea", { class: "kv-v mono", rows: Math.min(4, Math.max(1, valueText.split("\n").length)), placeholder: valPh, oninput: (e) => setVal(e.target.value) }, valueText)
          : input(valueText, setVal, { placeholder: valPh, class: "kv-v", list: listId });
        const learnBtn = learn ? h("button", { type: "button", class: "small learn", onclick: async (e) => {
          const btn = e.currentTarget; btn.disabled = true; btn.textContent = "Press the remote…";
          try { const code = await learn(); obj[key] = code; onChange(); draw(); toast(`Learned '${key}'`); }
          catch (err) { toast(err.message, true); btn.disabled = false; btn.textContent = "Learn"; }
        } }, "Learn") : null;
        return h("div", { class: "kv-row" + (learn ? " with-learn" : "") }, keyIn, valIn, learnBtn, iconBtn("i-x", "Remove", () => { delete obj[key]; onChange(); draw(); }));
      });
      put(wrap, ...rows,
        presets ? datalist(listId, Object.entries(presets).map(([label, code]) => [code, label])) : null,
        h("button", { type: "button", class: "link", onclick: () => {
          let n = 1; while (obj["new" + (n > 1 ? n : "")] !== undefined) n++;
          obj["new" + (n > 1 ? n : "")] = ""; onChange(); draw();
          wrap.querySelectorAll(".kv-k")[Object.keys(obj).length - 1]?.select();
        } }, "+ Add"));
    }
    draw();
    return wrap;
  }

  function jsonEditor(value, onValid, ph = "") {
    const ta = h("textarea", { class: "mono", rows: 4, placeholder: ph }, value === undefined ? "" : JSON.stringify(value, null, 1));
    const err = h("span", { class: "fhelp err-text" });
    ta.addEventListener("input", () => {
      if (!ta.value.trim()) { err.textContent = ""; onValid(undefined); return; }
      try { onValid(JSON.parse(ta.value)); err.textContent = ""; }
      catch { err.textContent = "Not valid JSON yet"; }
    });
    return h("div", {}, ta, err);
  }

  function secretField(dev, f) {
    const cur = dev[f.key];
    const ref = typeof cur === "string" && cur.match(/^\$\{([A-Za-z_][A-Za-z0-9_]*)/);
    if (ref && !(editor.changingSecret && f.key in editor.changingSecret)) {
      const info = (cfg.secrets || []).find((s) => s.name === ref[1]);
      const ok = info && (info.stored || info.env);
      return h("div", { class: "secret-row" },
        h("span", { class: "chip " + (ok ? "" : "warn") }, ok ? `🔒 ${ref[1]}` : `${ref[1]} not set`),
        h("button", { type: "button", class: "link", onclick: () => {
          (editor.changingSecret ||= {})[f.key] = cur; dev[f.key] = ""; renderEditor();
        } }, ok ? "Change" : "Set value"));
    }
    return input(ref ? "" : cur, (v) => { dev[f.key] = v; editor.dirty = true; },
      { type: "password", autocomplete: "new-password", placeholder: "Stored securely, not in the config file" });
  }

  function optionField(dev, f) {
    const set = (v) => { if (v === undefined || v === "") delete dev[f.key]; else dev[f.key] = v; editor.dirty = true; };
    const v = dev[f.key];
    const ph = f.default !== undefined ? `default: ${f.default}` : (f.required ? "required" : "");
    let ctl;
    switch (f.type) {
      case "int": case "float": ctl = numberInput(v, set, { placeholder: ph }); break;
      case "bool": ctl = toggle(v ?? f.default, (x) => set(x)); break;
      case "select": ctl = select([["", f.default !== undefined ? `Default (${f.default})` : "—"], ...(f.choices || []).map((c) => [c, c])], v, (x) => set(x || undefined)); break;
      case "secret": ctl = secretField(dev, f); break;
      case "map": dev[f.key] ||= {}; ctl = kvEditor(dev[f.key], { onChange: () => (editor.dirty = true) }); break;
      case "codes": {
        dev[f.key] ||= {};
        const canLearn = editor.original && driverOf(dev.type).supports_learning;
        ctl = kvEditor(dev[f.key], {
          keyPh: "code name", valPh: "code (one per line for a sequence)", multiline: true, onChange: () => (editor.dirty = true),
          learn: canLearn ? async () => (await api(`/api/devices/${encodeURIComponent(editor.original)}/learn`, "POST", { timeout: 20 })).code : null,
        });
        break;
      }
      case "yaml": ctl = jsonEditor(v, set, "JSON"); break;
      default: ctl = input(v, set, { placeholder: f.type === "host" ? "192.168.1.x" : ph, autocapitalize: "off", spellcheck: "false" });
    }
    let help = f.help;
    const ref = typeof v === "string" && v.match(/^\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}$/);
    if (ref && f.type !== "secret") {
      help = `From variable ${ref[1]}` + (ref[2] !== undefined ? ` (default ${ref[2] || "empty"})` : "") + ". Type a value to replace it." + (help ? " " + help : "");
    }
    return field(f.label + (f.required ? " *" : ""), ctl, help);
  }

  // ------------------------------------------------------------------ icon picker
  const devDefaultIcon = (type) => (schema?.default_device_icons || {})[type] || "remote";

  function iconPicker(current, onPick, { defaultIcon = null } = {}) {
    const wrap = h("div", { class: "ipick" });
    let custom = [];
    const pick = (v) => { current = v; onPick(v); draw(); };
    const tile = (val, content, title, extra) => h("button", {
      type: "button", class: "icon-pick" + ((current || null) === (val || null) ? " on" : ""), title, "aria-label": title,
      onclick: () => pick(val),
    }, content, extra);
    const upload = () => {
      const f = h("input", { type: "file", accept: "image/png,image/jpeg,image/webp", class: "hidden" });
      f.addEventListener("change", async () => {
        const file = f.files[0]; if (!file) return;
        try {
          const r = await fetch("/api/icons", { method: "POST", headers: { ...M.authHeaders(), "Content-Type": file.type || "application/octet-stream" }, body: file });
          const d = await r.json().catch(() => ({}));
          if (!r.ok) throw new Error(d.detail || r.statusText);
          if (!custom.some((c) => c.icon === d.icon)) custom.push(d);
          pick(d.icon);
        } catch (e) { toast(e.message, true); }
      });
      return h("button", { type: "button", class: "icon-pick upload", title: "Upload an image (PNG, JPEG or WebP, up to 512 KB)", onclick: () => f.click() }, "+", f);
    };
    const del = async (c) => {
      if (!confirm("Delete this image? Anything using it falls back to its default icon.")) return;
      try { await api(`/api/icons/${encodeURIComponent(c.icon.slice(7))}`, "DELETE"); custom = custom.filter((x) => x !== c); if (current === c.icon) pick(null); else draw(); }
      catch (e) { toast(e.message, true); }
    };
    function draw() {
      const groups = {};
      for (const ic of schema.icons || []) (groups[ic.group] ||= []).push(ic);
      put(wrap,
        defaultIcon ? h("div", { class: "igroup" }, h("div", { class: "fhelp" }, "Default"),
          h("div", { class: "icons" }, tile(null, icon("a-" + defaultIcon), "Default for this device type"))) : null,
        ...Object.entries(groups).map(([g, list]) => h("div", { class: "igroup" }, h("div", { class: "fhelp" }, g),
          h("div", { class: "icons" }, ...list.map((ic) => tile(ic.name, icon("a-" + ic.name), ic.label))))),
        h("div", { class: "igroup" }, h("div", { class: "fhelp" }, "Your images"),
          h("div", { class: "icons" },
            ...custom.map((c) => tile(c.icon, h("img", { src: c.url, alt: "" }), "Your image")),
            upload()),
          // Its own button, away from the picture: a × on the corner got taps meant to pick it.
          custom.some((c) => c.icon === current) ? h("button", { type: "button", class: "link danger",
            onclick: () => del(custom.find((c) => c.icon === current)) }, "Delete this image") : null));
    }
    draw();
    api("/api/icons").then((list) => { custom = list; draw(); }).catch(() => {});
    return wrap;
  }

  /** Collapsible icon field: shows the current icon, expands to the picker. */
  function iconField(current, onPick, opts = {}) {
    const preview = h("span", { class: "ipreview" }, M.iconEl(current || opts.defaultIcon, opts.defaultIcon || "play"));
    const summaryText = h("span", {}, "Change icon");
    return h("details", { class: "icon-field" },
      h("summary", {}, preview, summaryText),
      iconPicker(current, (v) => { onPick(v); put(preview, M.iconEl(v || opts.defaultIcon, opts.defaultIcon || "play")); }, opts));
  }

  // ------------------------------------------------------------------ list screens
  function renderSettings() {
    if (!cfg) {
      put(root, h("div", { class: "empty" }, "Loading settings…"));
      load().then(renderSettings).catch((e) => put(root,
        // Settings can't be built from a broken file: say why, and open the file so it can be fixed here.
        h("div", { class: "banner bad" }, e.message), advancedPanel()));
      return;
    }
    if (editor) return renderEditor();
    const seg = h("div", { class: "seg five" }, ...[["devices", "Devices"], ["activities", "Activities"], ["secrets", "Secrets"], ["system", "System"], ["advanced", "Advanced"]]
      .map(([k, label]) => h("button", { class: tab === k ? "on" : "", onclick: () => { tab = k; renderSettings(); } }, label)));
    const body = { devices: devicesList, activities: activitiesList, secrets: secretsPanel, system: systemPanel, advanced: advancedPanel }[tab]();
    put(root, seg, cfg.auth_enabled ? null : h("div", { class: "banner" },
      "Anyone on your network can change these settings. Create an access token under System."), body);
  }

  function devicesList() {
    const rows = (cfg.devices || []).map((d, i) => h("div", { class: "lrow" },
      h("span", { class: "lico" }, M.iconEl(d.icon || devDefaultIcon(d.type), "remote")),
      h("button", { class: "lmain", onclick: () => openDevice(d) },
        h("div", { class: "lname" }, d.name || d.id, d.enabled === false ? h("span", { class: "chip" }, "disabled") : null),
        h("div", { class: "lsub" }, [d.type, d.host || d.base_url || d.mac].filter(Boolean).join(" · ")),
      ),
      reorderBtns("devices", i),
      h("span", { class: "chev" }, icon("i-next"))));
    return h("div", {}, h("div", { class: "list" }, ...rows),
      h("div", { class: "add-row" },
        h("button", { class: "add", onclick: () => chooseType() }, "+ Add device"),
        h("button", { class: "add", onclick: () => openScan(true) }, "Scan network")),
      roomsCard());
  }

  // Rooms come from the devices' (and activities') Room field; this only sets their icons.
  function roomsCard() {
    const names = roomNames();
    const icons = Object.fromEntries((cfg.rooms || []).filter((r) => r.icon).map((r) => [String(r.name).trim(), r.icon]));
    return h("div", { class: "card-form rooms-card" },
      h("div", { class: "flabel big" }, "Rooms"),
      names.length
        ? h("div", { class: "list" }, ...names.map((n) => h("div", { class: "lrow room-row" },
            h("div", { class: "lmain" }, h("div", { class: "lname" }, n),
              iconField(icons[n], (v) => save(() => api(`/api/config/rooms/${encodeURIComponent(n)}`, "PUT", { icon: v || null, version: cfg.version }), `${n}: icon saved`),
                { defaultIcon: "home" })))))
        : h("p", { class: "fhelp" }, "No rooms yet. Give devices a Room and they'll appear here."),
      h("p", { class: "fhelp" }, "Pick a built-in icon or upload your own image. To add or rename a room, change the Room on its devices."));
  }

  function activitiesList() {
    const rows = (cfg.activities || []).map((a, i) => h("div", { class: "lrow" },
      h("span", { class: "lico" }, M.iconEl(a.icon)),
      h("button", { class: "lmain", onclick: () => openActivity(a) },
        h("div", { class: "lname" }, a.name || a.id),
        h("div", { class: "lsub" }, `${(a.start || []).length} steps` + (a.description ? " · " + a.description : ""))),
      reorderBtns("activities", i),
      h("span", { class: "chev" }, icon("i-next"))));
    return h("div", {}, h("div", { class: "list" }, ...rows),
      h("button", { class: "add", onclick: () => openActivity(null) }, "+ Add activity"));
  }

  function reorderBtns(section, i) {
    const items = cfg[section];
    const move = async (d) => {
      const ids = items.map((x) => x.id);
      const j = i + d;
      if (j < 0 || j >= ids.length) return;
      [ids[i], ids[j]] = [ids[j], ids[i]];
      await save(() => api("/api/config/reorder", "POST", { version: cfg.version, section, ids }), "Order saved");
    };
    return h("div", { class: "reorder" },
      iconBtn("i-up", "Move up", () => move(-1), i === 0 ? "dim" : ""),
      iconBtn("i-down", "Move down", () => move(1), i === items.length - 1 ? "dim" : ""));
  }

  function secretsPanel() {
    const rows = (cfg.secrets || []).map((s) => {
      const pw = h("input", { type: "password", placeholder: s.stored ? "New value" : "Value", autocomplete: "new-password" });
      return h("div", { class: "secret" },
        h("div", { class: "lname" }, s.name),
        h("div", { class: "chips" },
          s.stored ? h("span", { class: "chip" }, "stored here") : null,
          s.env ? h("span", { class: "chip" }, s.stored ? "env (overridden)" : "from environment") : null,
          !s.stored && !s.env ? h("span", { class: "chip warn" }, "missing") : null),
        h("div", { class: "kv-row" }, pw,
          h("button", { class: "small", onclick: () => pw.value && save(() => api(`/api/config/secrets/${s.name}`, "PUT", { value: pw.value }), "Secret saved") }, "Save"),
          s.stored ? h("button", { class: "small danger", onclick: () => confirm(`Delete secret ${s.name}?`) && save(() => api(`/api/config/secrets/${s.name}`, "DELETE"), "Secret deleted") }, "Delete") : null));
    });
    const nm = h("input", { placeholder: "NAME", autocapitalize: "characters" });
    const val = h("input", { type: "password", placeholder: "value", autocomplete: "new-password" });
    return h("div", { class: "stack" },
      h("p", { class: "fhelp" }, "Secrets live in the data folder (file mode 600), never in config.yaml. Reference them in device settings as ${NAME}. Password fields in device settings are stored here automatically."),
      h("div", { class: "list pad" }, ...(rows.length ? rows : [h("div", { class: "lsub" }, "No secrets yet.")])),
      h("div", { class: "card-form" }, h("div", { class: "flabel" }, "Add a secret"),
        h("div", { class: "kv-row" }, nm, val, h("button", { class: "small", onclick: () => {
          const n = nm.value.trim().toUpperCase();
          if (n && val.value) save(() => api(`/api/config/secrets/${encodeURIComponent(n)}`, "PUT", { value: val.value }), "Secret saved");
        } }, "Add"))));
  }

  function advancedPanel() {
    const ta = h("textarea", { class: "mono yaml", rows: 22, spellcheck: "false" }, "Loading…");
    let ver = null;
    api("/api/config/raw").then((r) => { ta.value = r.text; ver = r.version; });
    const backups = h("div", { class: "list" }, h("div", { class: "lsub" }, "Loading…"));
    api("/api/config/backups").then((list) => put(backups, ...(list.length ? list : []).slice(0, 15).map((b) =>
      h("div", { class: "lrow" }, h("div", { class: "lmain static" }, h("div", { class: "lname" }, new Date(b.modified * 1000).toLocaleString()), h("div", { class: "lsub" }, b.name)),
        h("button", { class: "small", onclick: () => confirm("Restore this version? The current config is backed up first.") &&
          save(() => api(`/api/config/backups/${encodeURIComponent(b.name)}/restore`, "POST", { version: cfg.version }), "Restored") }, "Restore"))),
      ...(list.length ? [] : [h("div", { class: "lsub" }, "No backups yet. One is made before every change.")])));
    return h("div", {},
      h("div", { class: "card-form" },
        h("div", { class: "flabel" }, "config.yaml"),
        h("p", { class: "fhelp" }, "Edit the whole file. It is validated before saving, and the previous version is backed up."),
        ta,
        h("div", { class: "actions" },
          h("button", { class: "ghost", onclick: () => save(() => api("/api/config/reload", "POST"), "Reloaded") }, "Reload from disk"),
          h("button", { class: "primary", onclick: () => save(() => api("/api/config/raw", "PUT", { text: ta.value, version: ver }), "Config saved") }, "Save file"))),
      h("div", { class: "card-form" }, h("div", { class: "flabel" }, "Backups"), backups));
  }

  // ------------------------------------------------------------------ system
  const fmtBytes = (b) => b == null ? "?" : b > 1e9 ? (b / 1e9).toFixed(1) + " GB" : (b / 1e6).toFixed(0) + " MB";
  const fmtUp = (s) => s == null ? "?" : s > 86400 ? `${Math.floor(s / 86400)}d ${Math.floor(s % 86400 / 3600)}h` : `${Math.floor(s / 3600)}h ${Math.floor(s % 3600 / 60)}m`;
  const card = (title, ...kids) => h("div", { class: "card-form" }, h("div", { class: "flabel big" }, title), ...kids);
  const row = (k, v) => v == null || v === "" ? null : h("div", { class: "kvline" }, h("span", {}, k), h("span", {}, String(v)));
  const sysAct = async (fn, msg) => { try { const r = await fn(); if (msg) toast(msg); return r; } catch (e) { toast(e.message, true); throw e; } };

  function systemPanel() {
    const info = h("div", { class: "stack" }, h("div", { class: "empty" }, "Loading system info…"));
    api("/api/system/info").then((d) => put(info, ...systemSections(d)))
      .catch((e) => put(info, h("div", { class: "banner bad" }, e.message)));
    return h("div", { class: "stack" }, appearanceCard(), info);
  }

  // Style and colour theme: each phone can pick its own; one choice can also become everyone's default.
  function appearanceCard() {
    const T = window.MarqueeTheme;
    const wrap = h("div", { class: "stack" }), version = document.documentElement.dataset.version || "";
    const drawStyles = () => {
      const def = (M.S && M.S.style) || "marquee", mine = T.myStyle(), cur = T.currentStyle();
      const label = (k) => (T.STYLES[k] || T.STYLES.marquee).label;
      put(styles,
        h("div", { class: "flabel" }, "Style"),
        h("div", { class: "styles", role: "radiogroup", "aria-label": "Style" },
          ...Object.entries(T.STYLES).map(([k, s]) => h("button", {
            type: "button", role: "radio", "aria-checked": String(cur === k), class: "style-pick" + (cur === k ? " on" : ""),
            onclick: () => { T.setMyStyle(k === def ? null : k); drawStyles(); draw(); },
          }, h("img", { src: `styles/${k}.webp?v=${version}`, alt: "", loading: "lazy", width: "195", height: "260" }), s.label))),
        h("p", { class: "fhelp" }, mine
          ? `This phone uses ${label(mine)}. Phones that haven't picked one use ${label(def)}.`
          : `This phone follows the default for every phone: ${label(def)}.`),
        cur !== def
          ? h("button", { type: "button", class: "ghost", onclick: async () => {
              try {
                await api("/api/config/style", "PUT", { style: cur, version: cfg.version });
                M.S.style = cur; T.setDefaultStyle(cur); T.setMyStyle(null);
                toast(`${label(cur)} is now the style for every phone`); await load(true); drawStyles();
              } catch (e) { toast(e.message, true); }
            } }, `Use ${label(cur)} on every phone`)
          : null);
    };
    const styles = h("div", { class: "stack" }), colours = h("div", { class: "stack" });
    wrap.append(styles, colours);
    const draw = () => {
      // The other styles bring their own colours.
      if (T.currentStyle() !== "marquee") return put(colours, h("p", { class: "fhelp" }, "Color themes go with the Marquee style."));
      const def = (M.S && M.S.theme) || "marquee", mine = T.mine(), cur = T.current();
      const label = (k) => (T.THEMES[k] || T.THEMES.marquee).label;
      put(colours,
        h("div", { class: "flabel" }, "Color theme"),
        h("div", { class: "themes", role: "radiogroup", "aria-label": "Colour theme" },
          ...Object.entries(T.THEMES).map(([k, t]) => h("button", {
            type: "button", role: "radio", "aria-checked": String(cur === k), "aria-label": t.label, class: "theme-pick" + (cur === k ? " on" : ""),
            style: `--t-bg:${t.bg};--t-raised:${t.raised};--t-accent:${t.accent};--t-sign:${t.sign};--t-ink:${t.ink};--t-edge:${t.outline || t.sign}`,
            onclick: () => { T.setMine(k === def ? null : k); draw(); },
          },
            h("span", { class: "mini" }, M.letters(t.label, true)),
            h("span", { class: "bits", "aria-hidden": "true" }, h("i"), h("b"))))),
        h("p", { class: "fhelp" }, mine
          ? `This phone uses ${label(mine)}. Phones that haven't picked one use ${label(def)}.`
          : `This phone follows the default for every phone: ${label(def)}.`),
        cur !== def
          ? h("button", { type: "button", class: "ghost", onclick: async () => {
              try {
                await api("/api/config/theme", "PUT", { theme: cur, version: cfg.version });
                M.S.theme = cur; T.setDefault(cur); T.setMine(null);
                toast(`${label(cur)} is now the default for every phone`); await load(true); draw();
              } catch (e) { toast(e.message, true); }
            } }, `Use ${label(cur)} on every phone`)
          : null);
    };
    drawStyles(); draw();
    return card("Appearance", wrap);
  }

  function systemSections(info) {
    const ap = info.appliance;
    const ips = ((info.network || {}).devices || []).flatMap((d) => d.addresses.map((a) => `${a.split("/")[0]} (${d.device})`));
    const out = [];
    out.push(card("This controller",
      row("Marquee", "v" + info.version), row("Device", info.model), row("System", info.os), row("Hostname", info.hostname),
      row("Address", ips.join(", ") || null), row("Uptime", fmtUp(info.uptime)),
      row("Temperature", info.temperature != null ? info.temperature + " °C" : null),
      info.disk ? row("Storage free", `${fmtBytes(info.disk.free)} of ${fmtBytes(info.disk.total)}`) : null,
      ap && (info.network || {}).hotspot ? h("div", { class: "banner" }, "Setup Wi-Fi 'Marquee-Setup' is on. Connect to your network below.") : null));

    // Access token
    const tokBox = h("div", { class: "fhelp" });
    out.push(card("Access",
      h("p", { class: "fhelp" }, info.auth_enabled
        ? "An access token is required to use this controller. Each phone or tablet asks for it once."
        : "No access token: anyone on your network can control the theater and change settings."),
      tokBox,
      h("div", { class: "actions" },
        info.auth_enabled ? h("button", { class: "ghost danger", onclick: async () => {
          if (!confirm("Remove the access token? Anyone on your network will be able to change settings.")) return;
          await sysAct(() => api("/api/system/token", "POST", { token: "" }), "Token removed"); M.setToken(null); renderSettings();
        } }, "Remove") : h("span"),
        h("button", { class: "primary", onclick: async () => {
          const r = await sysAct(() => api("/api/system/token", "POST", { generate: true }));
          M.setToken(r.token);
          put(tokBox, h("div", { class: "banner ok" }, "New token (saved on this device; enter it on your other devices): ",
            h("code", { class: "mono tok" }, r.token)));
        } }, info.auth_enabled ? "Generate new token" : "Create token"))));

    // Updates
    const upBox = h("div", {});
    const pollUpdate = async (target) => {
      put(upBox, h("div", { class: "banner" }, "Installing " + target + "… the app will reconnect when it's done."));
      for (let i = 0; i < 200; i++) {
        await new Promise((r) => setTimeout(r, 3000));
        try {
          const st = await api("/api/system/update/status");
          if (st.state === "done" || st.state === "rolled_back" || st.state === "failed") {
            put(upBox, h("div", { class: "banner " + (st.state === "done" ? "ok" : "bad") }, st.message));
            if (st.state === "done") setTimeout(() => location.reload(), 1500);
            return;
          }
          put(upBox, h("div", { class: "banner" }, st.message || "Working…"));
        } catch { /* restarting */ }
      }
    };
    out.push(card("Software update",
      row("Installed", "v" + info.version), row("Source", info.update_repo ? `${info.update_repo} (${info.update_channel})` : "not configured"),
      upBox,
      h("div", { class: "actions" },
        ap ? h("button", { class: "ghost", onclick: () => confirm("Go back to the previous version?") && sysAct(() => api("/api/system/update/rollback", "POST"), "Rolling back…") }, "Roll back") : h("span"),
        h("button", { class: "primary", onclick: async () => {
          put(upBox, h("div", { class: "fhelp" }, "Checking GitHub…"));
          try {
            const r = await api("/api/system/update/check");
            if (!r.available) { put(upBox, h("div", { class: "banner ok" }, `You're up to date (v${r.current}).`)); return; }
            put(upBox, h("div", { class: "banner" }, `Version ${r.latest.version} is available.`),
              r.latest.notes ? h("pre", { class: "notes" }, r.latest.notes.slice(0, 2000)) : null,
              ap ? h("button", { class: "primary", onclick: async () => {
                if (!confirm(`Install ${r.latest.version}? Marquee restarts (about a minute) and rolls back automatically if it fails.`)) return;
                await sysAct(() => api("/api/system/update/install", "POST", { version: r.latest.version }));
                pollUpdate(r.latest.version);
              } }, `Install ${r.latest.version}`) : h("p", { class: "fhelp" }, "Update this install with docker compose pull / pip; in-app install is for the Raspberry Pi image."));
          } catch (e) { put(upBox, h("div", { class: "banner bad" }, e.message)); }
        } }, "Check for updates"))));

    if (ap) {
      out.push(networkCard(info));
      out.push(hostCard(info));
      out.push(sshCard(info));
    }

    // Backup / restore
    const file = h("input", { type: "file", accept: ".gz,.tgz,application/gzip", class: "hidden" });
    file.addEventListener("change", async () => {
      const f = file.files[0]; if (!f) return;
      if (!confirm(`Restore ${f.name}? Your current config is backed up first.`)) return;
      try {
        const r = await fetch("/api/system/restore", { method: "POST", headers: { ...M.authHeaders(), "Content-Type": "application/gzip" }, body: f });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(d.detail || r.statusText);
        toast("Backup restored"); await load(true); renderSettings();
      } catch (e) { toast(e.message, true); }
    });
    out.push(card("Backup & restore",
      h("p", { class: "fhelp" }, "One file with your config, secrets and device pairings. Keep it somewhere safe; it contains passwords."),
      h("div", { class: "actions" }, file,
        h("button", { class: "ghost", onclick: () => file.click() }, "Restore…"),
        h("button", { class: "primary", onclick: async () => {
          try {
            const r = await fetch("/api/system/backup", { headers: M.authHeaders() });
            if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
            const blob = await r.blob();
            const name = (r.headers.get("Content-Disposition") || "").match(/filename="([^"]+)"/)?.[1] || "marquee-backup.tar.gz";
            const a = h("a", { href: URL.createObjectURL(blob), download: name }); document.body.append(a); a.click(); a.remove();
          } catch (e) { toast(e.message, true); }
        } }, "Download backup"))));

    // Logs
    const logBox = h("div", {});
    out.push(card("Logs", h("p", { class: "fhelp" }, "The activity log lists what Marquee has done. The system log has the technical detail."),
      logBox, h("div", { class: "actions" },
      h("button", { class: "ghost", onclick: () => M.showView("log") }, "Activity log"),
      h("button", { class: "ghost", onclick: async () => {
        const r = await sysAct(() => api("/api/system/logs?lines=400"));
        put(logBox, h("pre", { class: "logs" }, r.lines.join("\n") || "(empty)"));
        logBox.querySelector("pre").scrollTop = 1e9;
      } }, "System log"))));

    if (ap) {
      const pw = (action, label) => h("button", { class: "ghost" + (action === "shutdown" ? " danger" : ""), onclick: async () => {
        if (!confirm(`${label}?`)) return;
        await sysAct(() => api("/api/system/power", "POST", { action }), `${label}…`);
      } }, label);
      out.push(card("Power & maintenance",
        h("div", { class: "actions wrap" }, pw("restart", "Restart Marquee"), pw("reboot", "Reboot"), pw("shutdown", "Shut down"),
          h("button", { class: "ghost", onclick: () => confirm("Install Raspberry Pi OS updates in the background? Reboot afterwards.") &&
            sysAct(() => api("/api/system/os-upgrade", "POST"), "OS update started") }, "Update OS packages"))));
    }
    return out;
  }

  function networkCard(info) {
    const net = info.network || { devices: [] };
    const list = h("div", { class: "list" }, ...net.devices.map((d) => h("div", { class: "lrow" },
      h("div", { class: "lmain static" },
        h("div", { class: "lname" }, d.type === "wifi" ? "Wi-Fi" : "Ethernet", h("span", { class: "chip" }, d.state)),
        h("div", { class: "lsub" }, [d.connection, d.addresses.join(", "), d.method === "manual" ? "static" : d.method === "auto" ? "DHCP" : null].filter(Boolean).join(" · "))),
      d.connection ? h("button", { class: "small", onclick: () => ipDialog(d) }, "IP settings") : null)));
    const wifi = h("div", {});
    const scan = async () => {
      put(wifi, h("div", { class: "fhelp" }, "Scanning…"));
      try {
        const nets = await api("/api/system/wifi/scan");
        put(wifi, h("div", { class: "list" }, ...nets.slice(0, 20).map((n) => h("div", { class: "lrow" },
          h("button", { class: "lmain", onclick: async () => {
            const password = n.secure ? prompt(`Password for ${n.ssid}`) : "";
            if (password == null) return;
            put(wifi, h("div", { class: "banner" }, `Joining ${n.ssid}… if this page stops responding, reconnect your phone to that network and open http://${info.hostname}.local`));
            try { await api("/api/system/wifi/connect", "POST", { ssid: n.ssid, password }); put(wifi, h("div", { class: "banner ok" }, `Connected to ${n.ssid}.`)); }
            catch (e) { put(wifi, h("div", { class: "banner bad" }, e.message)); }
          } }, h("div", { class: "lname" }, n.ssid, n.active ? h("span", { class: "chip" }, "connected") : null),
            h("div", { class: "lsub" }, `${n.signal}%` + (n.secure ? " · secured" : " · open"))),
          h("span", { class: "chev" }, icon("i-next"))))));
      } catch (e) { put(wifi, h("div", { class: "banner bad" }, e.message)); }
    };
    return card("Network", list, wifi, h("div", { class: "actions" }, h("span"), h("button", { class: "ghost", onclick: scan }, "Find Wi-Fi networks")));
  }

  function ipDialog(d) {
    const manual = confirm(`${d.device}: OK = static address, Cancel = automatic (DHCP)`);
    if (!manual) {
      if (confirm(`Switch ${d.device} to DHCP? The controller's address may change.`))
        sysAct(() => api("/api/system/network/ip", "POST", { interface: d.device, method: "dhcp" }), "Switched to DHCP");
      return;
    }
    const address = prompt("Address with prefix", d.addresses[0] || "192.168.1.20/24"); if (!address) return;
    const gateway = prompt("Gateway (router)", d.gateway || ""); if (!gateway) return;
    const dns = prompt("DNS servers (space separated)", (d.dns || [gateway]).join(" ")) || gateway;
    sysAct(() => api("/api/system/network/ip", "POST", { interface: d.device, method: "manual", address, gateway, dns }),
      `Applied. Reconnect at http://${address.split("/")[0]}`);
  }

  function hostCard(info) {
    const host = h("input", { value: info.hostname || "" });
    const tz = h("select", {}, h("option", { value: info.timezone || "" }, info.timezone || "…"));
    api("/api/system/timezones").then((list) => put(tz, ...list.map((z) => h("option", { value: z, selected: z === info.timezone }, z)))).catch(() => {});
    return card("Name & time",
      field("Hostname", host, `The web app is at http://${info.hostname}.local`),
      field("Time zone", tz),
      h("div", { class: "actions" }, h("span"), h("button", { class: "primary", onclick: async () => {
        if (host.value && host.value !== info.hostname) await sysAct(() => api("/api/system/hostname", "POST", { hostname: host.value }), `Now http://${host.value}.local`);
        if (tz.value && tz.value !== info.timezone) await sysAct(() => api("/api/system/timezone", "POST", { timezone: tz.value }), "Time zone set");
      } }, "Save")));
  }

  function sshCard(info) {
    const ssh = info.ssh || {};
    const key = h("textarea", { class: "mono", rows: 3, placeholder: "ssh-ed25519 AAAA… you@laptop" });
    return card("SSH access",
      h("p", { class: "fhelp" }, `Off by default. Key-only login as '${ssh.user || "admin"}'; passwords are disabled.`),
      field("Public key", key),
      h("div", { class: "actions" },
        ssh.enabled ? h("button", { class: "ghost danger", onclick: () => sysAct(() => api("/api/system/ssh", "POST", { enabled: false }), "SSH off").then(renderSettings) }, "Turn off") : h("span"),
        h("button", { class: "primary", onclick: () => sysAct(() => api("/api/system/ssh", "POST", { enabled: true, public_key: key.value }), "SSH on").then(renderSettings) },
          ssh.enabled ? "Update key" : "Turn on")),
      ssh.enabled ? h("span", { class: "chip" }, "SSH is on") : null);
  }

  async function save(fn, msg) {
    try {
      await fn();
      toast(msg);
      await load(true);
      renderSettings();
      return true;
    } catch (e) {
      if (/changed since/.test(e.message)) { toast("Config changed elsewhere. Reloaded; please redo your change.", true); await load(true); renderSettings(); }
      else toast(e.message, true);
      return false;
    }
  }

  // ------------------------------------------------------------------ device editor
  // ------------------------------------------------------------------ network scan
  // Types where a MAC is worth pre-filling as Wake-on-LAN when adding from a scan.
  const WOL_TYPES = new Set(["webos", "samsung", "sony_bravia", "androidtv", "zidoo", "kodi", "firetv"]);
  let scanState = null;

  async function openScan(fresh) {
    editor = { kind: "scan" };
    if (!scanState || fresh) {
      scanState = { busy: true };
      renderScan();
      try { scanState = { result: await api("/api/discovery/scan", "POST", {}) }; }
      catch (e) { scanState = { error: e.message }; }
    }
    if (editor?.kind === "scan") renderScan();
  }

  function renderScan() {
    const back = () => { editor = null; renderSettings(); };
    const st = scanState || {};
    const top = header("Scan network", back,
      st.busy ? h("span") : h("button", { class: "ibtn", "aria-label": "Scan again", onclick: () => openScan(true) }, icon("i-refresh")));
    if (st.busy) return put(root, top, h("div", { class: "empty" }, "Scanning your network… this takes about 10 seconds."));
    if (st.error) return put(root, top, h("div", { class: "banner bad" }, st.error));
    const r = st.result;
    const nets = r.networks.map((n) => n.address).join(", ") || "your network";
    const rows = r.devices.map((d) => {
      const conf = d.configured;
      const title = (conf && conf.name) || d.name || d.model || d.vendor || d.ip;
      const sub = [d.ip, d.mac ? d.mac + (d.private_mac ? " (private)" : "") : null, d.vendor,
        (conf || d.name) && d.model ? d.model : null].filter(Boolean).join(" · ");
      const prefill = { host: d.ip, name: d.name || d.model || "",
        wake_on_lan: d.mac && !d.private_mac && WOL_TYPES.has(d.type) ? d.mac : undefined };
      let action = null;
      if (conf) {
        const dev = (cfg.devices || []).find((x) => x.id === conf.id);
        if (dev && !conf.same_ip) action = h("button", { class: "small", onclick: () => openDevice(dev, null, { host: d.ip }) }, "Update IP");
        else if (dev && d.mac && !d.private_mac && !conf.wake_on_lan && WOL_TYPES.has(conf.type)) {
          action = h("button", { class: "small", onclick: () => openDevice(dev, null, { wake_on_lan: d.mac }) }, "Save MAC");
        }
      } else {
        action = h("button", { class: "small", onclick: () => (d.type && driverOf(d.type) ? openDevice(null, d.type, prefill) : chooseType(prefill)) }, "Add");
      }
      return h("div", { class: "scan-row" },
        h("div", { class: "scan-main" },
          h("div", { class: "lname" }, title),
          h("div", { class: "lsub" }, sub),
          h("div", { class: "scan-chips" },
            d.type ? h("span", { class: "chip" }, d.type) : null,
            conf ? h("span", { class: "chip ok" }, "In Marquee") : null,
            ...d.port_labels.map((p) => h("span", { class: "chip dim" }, p)))),
        action);
    });
    put(root, top,
      h("p", { class: "fhelp" }, `${r.devices.length} devices on ${nets} (${r.seconds} s). Devices that are off or asleep may not show up; scan while they're on.`),
      rows.length ? h("div", { class: "list" }, ...rows) : h("div", { class: "empty" }, "Nothing found."));
  }

  function chooseType(prefill) {
    const types = Object.values(schema.drivers).filter((d) => !ALIASES.has(d.type) && d.type !== "mock").sort((a, b) => a.type.localeCompare(b.type));
    editor = { kind: "type" };
    put(root, 
      header("Add device", () => { if (prefill) return openScan(false); editor = null; renderSettings(); }),
      h("div", { class: "list" }, ...types.map((t) => h("div", { class: "lrow" },
        h("span", { class: "lico" }, icon("a-" + devDefaultIcon(t.type))),
        h("button", { class: "lmain", onclick: () => openDevice(null, t.type, prefill) },
          h("div", { class: "lname" }, t.type), h("div", { class: "lsub" }, t.description)),
        h("span", { class: "chev" }, icon("i-next"))))));
  }

  /** prefill: values from a network scan (host, name, wake_on_lan) to start from. */
  function openDevice(dev, newType, prefill) {
    const data = dev ? clone(dev) : { id: "", name: "", type: newType, inputs: {} };
    data.inputs ||= {};
    let dirty = false;
    if (prefill) {
      const takesHost = driverOf(data.type)?.options.some((f) => f.key === "host");
      for (const [k, v] of Object.entries(prefill)) {
        if (v === undefined || v === "" || (k === "host" && !takesHost)) continue;
        if (data[k] !== v) { data[k] = v; dirty = true; }
      }
      if (!dev && data.name) data.id = slug(data.name);
    }
    editor = { kind: "device", original: dev ? dev.id : null, data, dirty: dev ? dirty : false, autoId: !dev, test: null, error: null,
      fromScan: !!prefill };
    renderEditor();
  }

  /** Open a device's settings from elsewhere in the app (the remote's Pair button). */
  M.editDevice = async (id) => {
    M.showView("settings");
    if (M.S.view !== "settings") return;            // unsaved changes there, and they chose to keep them
    try {
      await load(true);
      const dev = (cfg.devices || []).find((d) => d.id === id);
      if (dev) { tab = "devices"; openDevice(dev); }
    } catch (e) { toast(e.message, true); }
  };

  function header(title, onBack, extra) {
    return h("div", { class: "ed-head" },
      h("button", { class: "ibtn", "aria-label": "Back", onclick: onBack }, icon("i-back")),
      h("h2", {}, title), extra || h("span"));
  }

  function leaveEditor() {
    if (editor?.dirty && !confirm("Discard unsaved changes?")) return;
    if (editor?.fromScan && scanState?.result) return openScan(false);   // back to the scan results
    editor = null; renderSettings();
  }
  M.unsaved = () => !!editor?.dirty || (M.S.view === "settings" && !!document.querySelector("#view-settings textarea"));
  M.beforeLeave = () => !editor?.dirty || confirm("Discard unsaved changes?") && ((editor = null), true);

  function renderEditor() {
    if (editor.kind === "device") return renderDeviceEditor();
    if (editor.kind === "activity") return renderActivityEditor();
    if (editor.kind === "type") return chooseType();
    if (editor.kind === "scan") return renderScan();
  }

  function renderDeviceEditor() {
    const d = editor.data, drv = driverOf(d.type);
    const mark = () => (editor.dirty = true);
    const known = new Set([...COMMON_KEYS, ...drv.options.map((f) => f.key)]);
    const extras = Object.fromEntries(Object.entries(d).filter(([k]) => !known.has(k)));
    const idInput = input(d.id, (v) => { d.id = v; editor.autoId = false; mark(); }, { placeholder: "e.g. projector", autocapitalize: "off" });
    const isIR = d.type === "broadlink_ir" || d.type === "globalcache_ir";
    const inputPresets = isIR ? Object.fromEntries(Object.keys(d.codes || {}).map((k) => [k, k])) : drv.input_presets;

    const testBox = h("div", { class: "test-result" });
    if (editor.test) {
      const t = editor.test;
      testBox.append(h("div", { class: "banner " + (t.ok ? "ok" : "bad") },
        t.msg ? t.msg + " " : t.ok ? "Connected. " : "Failed: " + String(t.error || "no response").replace(/[.\s]+$/, "") + ". ",
        t.state ? Object.entries(t.state).filter(([k, v]) => v != null && k !== "assumed").map(([k, v]) => `${k}: ${v}`).join(" · ") : ""));
    }

    put(root, 
      header(editor.original ? (d.name || d.id) : `New ${d.type} device`, leaveEditor),
      editor.error ? h("div", { class: "banner bad" }, editor.error) : null,
      drv.setup_help ? h("div", { class: "banner info" }, drv.setup_help) : null,
      h("div", { class: "card-form" },
        h("div", { class: "flabel big" }, "General"),
        field("Name", input(d.name, (v) => {
          d.name = v; mark();
          if (editor.autoId) { d.id = slug(v); idInput.value = d.id; }
        }, { placeholder: "e.g. JVC Projector" })),
        field("ID", idInput, "Used in activities. Renaming updates activities automatically."),
        field("Type", select(Object.keys(schema.drivers).filter((t) => !ALIASES.has(t)).map((t) => [t, t]), d.type, (v) => { d.type = v; mark(); renderEditor(); }),
          drv.description),
        field("Room", h("span", {}, input(d.room, (v) => { d.room = v; mark(); }, { list: "roomnames", placeholder: "e.g. Theater" }), roomList("roomnames")),
          "Each room runs its own activity. Leave empty for a device shared by several rooms."),
        field("Icon", iconField(d.icon, (v) => { if (v) d.icon = v; else delete d.icon; mark(); }, { defaultIcon: devDefaultIcon(d.type) })),
        field("Enabled", toggle(d.enabled !== false, (v) => { if (v) delete d.enabled; else d.enabled = false; mark(); }))),
      drv.options.length ? h("div", { class: "card-form" }, h("div", { class: "flabel big" }, "Connection & options"), ...drv.options.map((f) => optionField(d, f))) : null,
      h("div", { class: "card-form" },
        h("div", { class: "flabel big" }, "Inputs"),
        h("p", { class: "fhelp" }, (drv.input_help ? drv.input_help + ". " : "") + "Friendly name on the left (used in activities), device code on the right."),
        kvEditor(d.inputs, { keyPh: "friendly name (e.g. appletv)", valPh: "code", presets: inputPresets, onChange: mark })),
      h("div", { class: "card-form" },
        h("div", { class: "flabel big" }, "Advanced"),
        field("Wake-on-LAN MAC", input(d.wake_on_lan, (v) => { d.wake_on_lan = v || undefined; mark(); }, { placeholder: "AA:BB:CC:DD:EE:FF" }), "Sent before power on (TVs, Zidoo, PCs)"),
        field("Poll interval (s)", numberInput(d.poll_interval, (v) => { d.poll_interval = v; mark(); }, { placeholder: "15 (0 = off)" })),
        Object.keys(extras).length ? field("Other settings (JSON)", jsonEditor(extras, (v) => {
          for (const k of Object.keys(extras)) delete d[k];
          Object.assign(d, v || {}); mark();
        }), "Settings this form doesn't know about; kept as-is.") : null),
      testBox,
      h("div", { class: "actions sticky" },
        editor.original ? h("button", { class: "ghost danger", onclick: deleteDevice }, "Delete") : h("span"),
        drv.supports_pairing && editor.original ? h("button", { class: "ghost", onclick: pairDevice }, "Pair") : null,
        h("button", { class: "ghost", onclick: testDevice }, "Test connection"),
        h("button", { class: "primary", onclick: saveDevice }, "Save")),
    );
  }

  function cleanDevice(d) {
    const out = clone(d);
    for (const [k, v] of Object.entries(out)) {
      if (v === "" || v == null || (typeof v === "object" && !Array.isArray(v) && !Object.keys(v).length)) delete out[k];
    }
    for (const mapKey of ["inputs", "codes", "apps", "scenes", "commands", "hdmi_outputs", "headers"]) {
      if (out[mapKey] && typeof out[mapKey] === "object") {
        for (const [k, v] of Object.entries(out[mapKey])) if (!k || v === "" || (Array.isArray(v) && !v.length)) delete out[mapKey][k];
        if (!Object.keys(out[mapKey]).length) delete out[mapKey];
      }
    }
    return out;
  }

  async function saveDevice() {
    // A secret field opened for change but left empty keeps its existing reference.
    for (const [k, orig] of Object.entries(editor.changingSecret || {})) if (!editor.data[k]) editor.data[k] = orig;
    const d = cleanDevice(editor.data);
    const missing = driverOf(d.type).options.filter((f) => f.required && f.type !== "secret" && (d[f.key] === undefined || d[f.key] === "")).map((f) => f.label);
    if (!d.id) { editor.error = "ID is required."; return renderEditor(); }
    if (missing.length) { editor.error = "Required: " + missing.join(", "); return renderEditor(); }
    const body = { version: cfg.version, device: d };
    try {
      if (editor.original) await api(`/api/config/devices/${encodeURIComponent(editor.original)}`, "PUT", body);
      else await api("/api/config/devices", "POST", body);
      editor = null; toast("Device saved");
      await load(true); renderSettings();
    } catch (e) {
      editor.error = e.message;
      if (/changed since/.test(e.message)) await load(true);
      renderEditor();
    }
  }

  async function deleteDevice() {
    if (!confirm(`Delete ${editor.data.name || editor.original}?`)) return;
    try {
      await api(`/api/config/devices/${encodeURIComponent(editor.original)}?version=${cfg.version}`, "DELETE");
      editor = null; toast("Device deleted"); await load(true); renderSettings();
    } catch (e) { editor.error = e.message; renderEditor(); }
  }

  async function pairDevice() {
    if (editor.dirty) { editor.error = "Save your changes before pairing."; return renderEditor(); }
    const base = `/api/devices/${encodeURIComponent(editor.original)}/pair`;
    editor.test = { ok: true, error: null, state: null, msg: "Pairing… check the TV." };
    renderEditor();
    try {
      let r = await api(base + "/start", "POST");
      while (r.needs_code) {
        const code = prompt(r.message);
        if (code == null) { editor.test = { ok: false, error: "Pairing stopped before it finished. Tap Pair to start again." }; return renderEditor(); }
        // One attempt per tap: restarting on our own after a failure counts against the
        // device's limit (the Apple TV answers with a growing BackOff).
        r = await api(base + "/finish", "POST", { code });
      }
      editor.test = { ok: true, msg: r.message || "Paired." };
    } catch (e) { editor.test = { ok: false, error: e.message }; }
    renderEditor();
  }

  async function testDevice() {
    editor.test = { ok: false, error: "testing…" };
    renderEditor();
    try { editor.test = await api("/api/config/devices/test", "POST", { device: cleanDevice(editor.data) }); }
    catch (e) { editor.test = { ok: false, error: e.message }; }
    renderEditor();
  }

  // ------------------------------------------------------------------ activity editor
  function openActivity(act) {
    const data = act ? clone(act) : { id: "", name: "", icon: "play", start: [], controls: {}, buttons: [] };
    data.start ||= []; data.controls ||= {}; data.buttons ||= [];
    editor = { kind: "activity", original: act ? act.id : null, data, dirty: false, autoId: !act, error: null };
    renderEditor();
  }

  // Room names already in use, for suggestions in the Room fields.
  const roomNames = () => [...new Set([...(cfg.devices || []).map((d) => d.room), ...(cfg.activities || []).map((a) => a.room)]
    .filter((r) => r && String(r).trim()).map((r) => String(r).trim()))];
  const roomList = (id) => datalist(id, roomNames().map((r) => [r, r]));
  /** The room an activity would get from its devices (mirrors AppConfig.activity_room). */
  function inferredRoom(a) {
    const ids = new Set();
    const walk = (steps) => (steps || []).forEach((st) => { if (st.device) ids.add(st.device); walk(st.parallel); });
    walk(a.start); (a.uses || []).forEach((d) => ids.add(d));
    const rooms = new Set([...ids].map((id) => ((cfg.devices || []).find((d) => d.id === id) || {}).room).filter((r) => r && r.trim()).map((r) => r.trim()));
    return rooms.size === 1 ? [...rooms][0] : "";
  }
  const deviceOptions = (blank = "—") => [["", blank], ...(cfg.devices || []).map((d) => [d.id, d.name || d.id])];

  function stepKind(s) {
    if (s.parallel) return "parallel";
    if (s.wait_for) return "wait_for";
    if (s.delay !== undefined) return "delay";
    return "command";
  }

  // -- input picker
  // Inputs for a set_input step: your own names for the device's inputs, the names the device
  // reports (LG, Integra/Onkyo, Sony, PJLink, when it's on) and the driver's standard list.
  const inputCache = new Map();
  const inputLabel = (i) => {
    let t = i.name;
    if (i.detail && i.detail !== i.name) t += ` · ${i.detail}`;
    if (i.preset && i.preset !== i.name && i.preset !== i.detail) t += ` (${i.preset})`;
    return t;
  };
  function staticInputs(deviceId) {
    const dev = cfgDevice(deviceId) || {};
    const out = Object.entries(dev.inputs || {}).map(([alias, code]) => ({ value: alias, code: String(code), name: alias, source: "config" }));
    const have = new Set(out.map((i) => i.code.toLowerCase()));
    for (const [label, code] of Object.entries(driverOf(dev.type).input_presets || {})) {
      if (!have.has(String(code).toLowerCase())) out.push({ value: String(code), code: String(code), name: label, source: "preset" });
    }
    return out;
  }
  function inputPicker(deviceId, value, onChange) {
    const OTHER = "\u0000other";
    const wrap = h("span", { class: "input-picker" });
    const note = h("div", { class: "fhelp" });
    const custom = input("", (x) => onChange(x || undefined), { placeholder: "Input name or code" });
    const same = (a, b) => String(a ?? "").toLowerCase() === String(b ?? "").toLowerCase();
    const draw = (list, status) => {
      // A step may hold your name, the code, or a differently-cased code: match any of them.
      const match = value ? list.find((i) => same(i.value, value) || same(i.code, value)) : null;
      const opts = [["", "Choose input…"],
        ...(value && !match ? [[value, `${value} (current)`]] : []),
        ...list.map((i) => [i.value, inputLabel(i)]), [OTHER, "Other…"]];
      const sel = select(opts, match ? match.value : value || "", (x) => {
        if (x === OTHER) { custom.classList.remove("hidden"); custom.focus(); return; }
        custom.classList.add("hidden"); value = x; onChange(x || undefined);
      });
      custom.classList.add("hidden");
      const refresh = h("button", { type: "button", class: "ghost small", title: "Ask the device again", onclick: () => fetchInputs(true) }, "↻");
      note.textContent = status;
      put(wrap, h("span", { class: "row-inline" }, sel, refresh), custom, note);
    };
    async function fetchInputs(force) {
      if (!deviceId || !(M.S.devices || {})[deviceId]) { draw(staticInputs(deviceId), deviceId ? "Save the device to read its own input names." : ""); return; }
      if (!force && inputCache.has(deviceId)) { const c = inputCache.get(deviceId); draw(c.inputs, c.status); return; }
      draw(staticInputs(deviceId), "Asking the device…");
      try {
        const r = await api(`/api/devices/${encodeURIComponent(deviceId)}/inputs`);
        const status = r.live ? "Names as set on the device." : r.error
          ? "Standard inputs. Turn the device on and tap ↻ to see the names set on it." : "";
        inputCache.set(deviceId, { inputs: r.inputs, status });
        draw(r.inputs, status);
      } catch (e) { draw(staticInputs(deviceId), e.message); }
    }
    fetchInputs(false);
    return wrap;
  }

  function argEditor(step, redraw) {
    const spec = ARG_SPECS[step.command];
    step.args ||= {};
    const dev = cfgDevice(step.device) || {};
    const set = (k, v) => { if (v === undefined || v === "") delete step.args[k]; else step.args[k] = v; editor.dirty = true; };
    if (!spec) {
      if (!Object.keys(step.args).length) return null;
      return field("Arguments", kvEditor(step.args, { onChange: () => (editor.dirty = true) }));
    }
    return h("div", { class: "args" }, ...spec.map(([k, kind]) => {
      const v = step.args[k];
      let ctl;
      if (kind === "input") ctl = inputPicker(step.device, v, (x) => set(k, x));
      else if (kind.startsWith("number")) ctl = numberInput(v, (x) => set(k, x), { placeholder: kind.endsWith("?") ? "1" : "" });
      else if (kind === "bool") ctl = toggle(v ?? true, (x) => set(k, x));
      else if (["apps", "scenes", "hdmi_outputs"].includes(kind)) {
        const opts = Object.keys(dev[kind] || (kind === "hdmi_outputs" ? { main: 1, sub: 1, both: 1 } : {}));
        const id = dlId();
        ctl = h("span", {}, input(v, (x) => set(k, x), { list: id, placeholder: opts.join(", ") }), datalist(id, opts.map((o) => [o, o])));
      } else ctl = input(v, (x) => set(k, x));
      return field(k, ctl);
    }));
  }

  function stepCard(steps, i, redraw, nested) {
    const s = steps[i];
    const kind = stepKind(s);
    const mark = () => (editor.dirty = true);
    const setKind = (k) => {
      const keep = { label: s.label, retries: s.retries, retry_delay: s.retry_delay, continue_on_error: s.continue_on_error };
      for (const key of Object.keys(s)) delete s[key];
      Object.assign(s, Object.fromEntries(Object.entries(keep).filter(([, v]) => v !== undefined)));
      if (k === "command") Object.assign(s, { device: "", command: "" });
      if (k === "delay") s.delay = 2;
      if (k === "wait_for") s.wait_for = { device: "", key: "power", equals: "on", timeout: 60 };
      if (k === "parallel") s.parallel = [{ device: "", command: "power_on" }];
      mark(); redraw();
    };
    let body;
    if (kind === "command") {
      const cmds = s.device ? liveCommands(s.device) : [];
      body = h("div", { class: "step-body" },
        h("div", { class: "row2" },
          field("Device", select(deviceOptions("Choose device…"), s.device, (v) => { s.device = v; mark(); redraw(); })),
          field("Command", select([["", "Choose…"], ...cmds.map((c) => [c, c.replace(/_/g, " ")]), ...(s.command && !cmds.includes(s.command) ? [[s.command, s.command]] : [])],
            s.command, (v) => { s.command = v; s.args = {}; mark(); redraw(); }))),
        argEditor(s, redraw));
    } else if (kind === "delay") {
      body = h("div", { class: "step-body" }, field("Seconds", numberInput(s.delay, (v) => { s.delay = v ?? 0; mark(); })));
    } else if (kind === "wait_for") {
      const w = s.wait_for;
      body = h("div", { class: "step-body" },
        h("div", { class: "row2" },
          field("Device", select(deviceOptions("Choose device…"), w.device, (v) => { w.device = v; mark(); })),
          field("State", input(w.key, (v) => { w.key = v; mark(); }, { list: "statekeys" }))),
        h("div", { class: "row2" },
          field("Equals", input(w.equals, (v) => { w.equals = v === "true" ? true : v === "false" ? false : v; mark(); }, { placeholder: "on" })),
          field("Timeout (s)", numberInput(w.timeout, (v) => { w.timeout = v; mark(); }))));
    } else {
      body = h("div", { class: "step-body" }, stepsEditor(s.parallel, true));
    }
    const opts = h("details", { class: "step-opts", open: !!(s.label || s.retries || s.continue_on_error) },
      h("summary", {}, "Options"),
      h("div", { class: "row2" },
        field("Retries", numberInput(s.retries, (v) => { if (v) s.retries = v; else delete s.retries; mark(); }, { placeholder: "0" })),
        field("Retry delay (s)", numberInput(s.retry_delay, (v) => { if (v) s.retry_delay = v; else delete s.retry_delay; mark(); }, { placeholder: "2" }))),
      field("Label", input(s.label, (v) => { if (v) s.label = v; else delete s.label; mark(); }, { placeholder: "Shown in progress (optional)" })),
      toggle(s.continue_on_error, (v) => { if (v) s.continue_on_error = true; else delete s.continue_on_error; mark(); }, "Continue if this step fails"),
      s.when ? h("p", { class: "fhelp" }, "Has a 'when' condition (edit in Advanced → config.yaml).") : null);
    const move = (d) => { const j = i + d; if (j < 0 || j >= steps.length) return; [steps[i], steps[j]] = [steps[j], steps[i]]; mark(); redraw(); };
    return h("div", { class: "step" + (nested ? " nested" : "") },
      h("div", { class: "step-head" },
        h("span", { class: "step-num" }, String(i + 1)),
        select(STEP_KINDS.filter(([k]) => !(nested && k === "parallel")), kind, setKind, { class: "kind" }),
        iconBtn("i-up", "Move up", () => move(-1), i === 0 ? "dim" : ""),
        iconBtn("i-down", "Move down", () => move(1), i === steps.length - 1 ? "dim" : ""),
        iconBtn("i-x", "Remove step", () => { steps.splice(i, 1); mark(); redraw(); })),
      body, opts);
  }

  function stepsEditor(steps, nested = false) {
    const wrap = h("div", { class: "steps-ed" });
    const redraw = () => put(wrap, ...steps.map((_, i) => stepCard(steps, i, redraw, nested)),
      h("div", { class: "add-steps" },
        h("button", { type: "button", class: "link", onclick: () => { steps.push({ device: "", command: "" }); editor.dirty = true; redraw(); } }, "+ Command"),
        h("button", { type: "button", class: "link", onclick: () => { steps.push({ delay: 2 }); editor.dirty = true; redraw(); } }, "+ Delay"),
        h("button", { type: "button", class: "link", onclick: () => { steps.push({ wait_for: { device: "", key: "power", equals: "on", timeout: 60 } }); editor.dirty = true; redraw(); } }, "+ Wait"),
        nested ? null : h("button", { type: "button", class: "link", onclick: () => { steps.push({ parallel: [{ device: "", command: "power_on" }] }); editor.dirty = true; redraw(); } }, "+ Parallel")));
    redraw();
    return wrap;
  }

  function renderActivityEditor() {
    const a = editor.data;
    const mark = () => (editor.dirty = true);
    const idInput = input(a.id, (v) => { a.id = v; editor.autoId = false; mark(); }, { autocapitalize: "off" });
    const icons = iconField(a.icon || "play", (v) => { a.icon = v || "play"; mark(); });
    const hasStop = Array.isArray(a.stop);
    const stopBox = h("div", {}, hasStop ? stepsEditor(a.stop) : h("p", { class: "fhelp" }, "Default: this activity's devices power off in reverse order."));

    const buttonsWrap = h("div", {});
    const drawButtons = () => put(buttonsWrap, ...a.buttons.map((b, i) => {
      const cmds = b.device ? liveCommands(b.device) : [];
      b.args ||= {};
      return h("div", { class: "step" },
        h("div", { class: "step-head" }, h("span", { class: "step-num" }, String(i + 1)),
          input(b.label, (v) => { b.label = v; mark(); }, { placeholder: "Button label", class: "grow" }),
          iconBtn("i-x", "Remove", () => { a.buttons.splice(i, 1); mark(); drawButtons(); })),
        h("div", { class: "step-body" },
          h("div", { class: "row2" },
            field("Device", select(deviceOptions("Choose device…"), b.device, (v) => { b.device = v; mark(); drawButtons(); })),
            field("Command", select([["", "Choose…"], ...cmds.map((c) => [c, c.replace(/_/g, " ")])], b.command, (v) => { b.command = v; b.args = {}; mark(); drawButtons(); }))),
          argEditor(b, drawButtons)));
    }), h("button", { type: "button", class: "link", onclick: () => { a.buttons.push({ label: "", device: "", command: "", args: {} }); mark(); drawButtons(); } }, "+ Button"));
    drawButtons();

    put(root, 
      header(editor.original ? (a.name || a.id) : "New activity", leaveEditor),
      editor.error ? h("div", { class: "banner bad" }, editor.error) : null,
      h("datalist", { id: "statekeys" }, ...STATE_KEYS.map((k) => h("option", { value: k }))),
      h("div", { class: "card-form" },
        h("div", { class: "flabel big" }, "General"),
        field("Name", input(a.name, (v) => { a.name = v; mark(); if (editor.autoId) { a.id = slug(v); idInput.value = a.id; } }, { placeholder: "e.g. Movie Night" })),
        field("ID", idInput),
        field("Description", input(a.description, (v) => { a.description = v || undefined; mark(); })),
        field("Room", h("span", {}, input(a.room, (v) => { a.room = v.trim() || undefined; mark(); },
            { list: "actrooms", placeholder: inferredRoom(a) ? `Automatic: ${inferredRoom(a)}` : "Automatic (whole house)" }),
            roomList("actrooms")),
          "Starting an activity only switches off other activities in the same room. Leave empty to use the room its devices are in."),
        field("Icon", icons)),
      h("div", { class: "card-form" },
        h("div", { class: "flabel big" }, "Start sequence"),
        h("p", { class: "fhelp" }, "Runs top to bottom. Use a parallel group to power several devices on at once, and 'Wait for' to wait for slow devices."),
        stepsEditor(a.start)),
      h("div", { class: "card-form" },
        h("div", { class: "flabel big" }, "Stop sequence"),
        toggle(hasStop, (v) => { if (v) a.stop = []; else delete a.stop; mark(); renderEditor(); }, "Custom stop sequence"),
        stopBox),
      h("div", { class: "card-form" },
        h("div", { class: "flabel big" }, "Remote"),
        h("div", { class: "row3" },
          field("Volume", h("span", {}, select(deviceOptions(), a.controls.volume, (v) => { a.controls.volume = v || undefined; mark(); }),
            (() => {
              // An amp picked only for volume is never turned on by this activity: say so.
              const v = a.controls.volume, ids = new Set();
              const walk = (steps) => (steps || []).forEach((st) => { if (st.device) ids.add(st.device); walk(st.parallel); });
              walk(a.start);
              const dev = (cfg.devices || []).find((d) => d.id === v);
              return v && !ids.has(v) ? h("div", { class: "banner warn" },
                `No step turns ${dev ? dev.name || dev.id : v} on. Add a "power on" step for it, or turn it on some other way.`) : null;
            })())),
          field("Play/pause", select(deviceOptions(), a.controls.transport, (v) => { a.controls.transport = v || undefined; mark(); })),
          field("Navigation", select(deviceOptions(), a.controls.navigation, (v) => { a.controls.navigation = v || undefined; mark(); }))),
        h("div", { class: "flabel" }, "Quick buttons"), buttonsWrap),
      h("div", { class: "actions sticky" },
        editor.original ? h("button", { class: "ghost danger", onclick: deleteActivity }, "Delete") : h("span"),
        h("button", { class: "ghost", onclick: leaveEditor }, "Cancel"),
        h("button", { class: "primary", onclick: saveActivity }, "Save")),
    );
  }

  function cleanSteps(steps) {
    return (steps || []).map((s) => {
      const o = clone(s);
      if (o.args && !Object.keys(o.args).length) delete o.args;
      if (o.parallel) o.parallel = cleanSteps(o.parallel);
      return o;
    });
  }

  function validateSteps(steps, where) {
    for (const [i, s] of (steps || []).entries()) {
      const k = stepKind(s);
      if (k === "command" && (!s.device || !s.command)) return `${where} step ${i + 1}: choose a device and command`;
      if (k === "wait_for" && !s.wait_for.device) return `${where} step ${i + 1}: choose a device to wait for`;
      if (k === "parallel") { const e = validateSteps(s.parallel, `${where} step ${i + 1}`); if (e) return e; }
    }
    return null;
  }

  async function saveActivity() {
    const a = clone(editor.data);
    a.start = cleanSteps(a.start);
    if (a.stop) a.stop = cleanSteps(a.stop);
    a.controls = Object.fromEntries(Object.entries(a.controls || {}).filter(([, v]) => v));
    if (!Object.keys(a.controls).length) delete a.controls;
    a.buttons = (a.buttons || []).filter((b) => b.label && b.device && b.command).map((b) => { if (!Object.keys(b.args || {}).length) delete b.args; return b; });
    if (!a.buttons.length) delete a.buttons;
    const err = !a.name ? "Name is required." : !a.id ? "ID is required." : !a.start.length ? "Add at least one start step."
      : validateSteps(a.start, "Start") || validateSteps(a.stop, "Stop");
    if (err) { editor.error = err; return renderEditor(); }
    const body = { version: cfg.version, activity: a };
    try {
      if (editor.original) await api(`/api/config/activities/${encodeURIComponent(editor.original)}`, "PUT", body);
      else await api("/api/config/activities", "POST", body);
      editor = null; toast("Activity saved");
      await load(true); renderSettings();
    } catch (e) {
      editor.error = e.message;
      if (/changed since/.test(e.message)) await load(true);
      renderEditor();
    }
  }

  async function deleteActivity() {
    if (!confirm(`Delete activity ${editor.data.name || editor.original}?`)) return;
    try {
      await api(`/api/config/activities/${encodeURIComponent(editor.original)}?version=${cfg.version}`, "DELETE");
      editor = null; toast("Activity deleted"); await load(true); renderSettings();
    } catch (e) { editor.error = e.message; renderEditor(); }
  }

  // ------------------------------------------------------------------ wiring
  M.onView((name) => { if (name === "settings") { if (!editor) load(true).then(renderSettings).catch((e) => toast(e.message, true)); renderSettings(); } });
  M.onHello(() => {
    // Config was reloaded on the server (possibly from another device).
    if (document.getElementById("view-settings").classList.contains("active") && !editor) load(true).then(renderSettings).catch(() => {});
  });
})();
