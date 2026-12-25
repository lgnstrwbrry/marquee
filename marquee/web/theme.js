/* Colour themes. Loaded in <head> so the page never flashes the wrong colours.
   A phone's own choice (marquee.theme) wins over the default set in Settings for every phone.

   This file is the only place theme colours live: apply() turns a palette into the CSS variables
   style.css uses. Each palette: bg (the room), raised (panels and buttons), text, muted, accent
   (text and icons on bg/raised, so it must stay readable there), sign + ink (the lit sign and its
   lettering). Optional: light, red, green, outline (a sign that is outlined instead of lit). */
(() => {
  "use strict";
  const THEMES = {
    marquee:   { label: "Marquee",       bg: "#14100d", raised: "#231c16", text: "#fff3e0", muted: "#b5a491", accent: "#ffbe4d", sign: "#ffc65c", ink: "#1d0f00" },
    midnight:  { label: "Midnight",      bg: "#0a1024", raised: "#161f3d", text: "#eaf0ff", muted: "#98a5ca", accent: "#8db8ff", sign: "#a9c9ff", ink: "#06122e" },
    velvet:    { label: "Velvet",        bg: "#2a060c", raised: "#410e17", text: "#ffeae0", muted: "#d6a59e", accent: "#f2cb6e", sign: "#f2cb6e", ink: "#3a0509", red: "#ff8d80" },
    emerald:   { label: "Emerald",       bg: "#06211a", raised: "#0e3429", text: "#e6fbf1", muted: "#93c2b0", accent: "#63e6ab", sign: "#63e6ab", ink: "#04241a" },
    lagoon:    { label: "Lagoon",        bg: "#052a33", raised: "#0c3f4b", text: "#e7fbfb", muted: "#95c2c8", accent: "#ffd86b", sign: "#62e2d6", ink: "#03262b", red: "#ff8f80" },
    drivein:   { label: "Drive-in",      bg: "#1d1740", raised: "#2d255e", text: "#f7f0ff", muted: "#b4aadc", accent: "#ffb088", sign: "#ff9466", ink: "#2a0d1c", red: "#ff8090" },
    neon:      { label: "Neon",          bg: "#0c0518", raised: "#1e0f36", text: "#fbeeff", muted: "#ae9acb", accent: "#4fe8f0", sign: "#ff5ba6", ink: "#1c0010" },
    silver:    { label: "Silver screen", bg: "#202326", raised: "#2f3438", text: "#f3f5f6", muted: "#abb2b8", accent: "#e3e8eb", sign: "#e6eaed", ink: "#191c1e", red: "#ff8a80" },
    oled:      { label: "OLED black",    bg: "#000000", raised: "#121212", text: "#f5f5f5", muted: "#999999", accent: "#ffffff", sign: "#000000", ink: "#f5f5f5", outline: "#f5f5f5" },
    lightsout: { label: "Lights out",    bg: "#000000", raised: "#1a0403", text: "#ff6b5c", muted: "#d2574b", accent: "#ff6b5c", sign: "#330805", ink: "#ff7a6b", red: "#ff9c90", green: "#ff6b5c" },
    daylight:  { label: "Daylight",      bg: "#e8edf1", raised: "#ffffff", text: "#12171c", muted: "#55606b", accent: "#8a4b00", sign: "#ffc02e", ink: "#1b1200", light: true },
    popcorn:   { label: "Popcorn",       bg: "#ffd84d", raised: "#ffe998", text: "#2a1600", muted: "#6a480c", accent: "#a81018", sign: "#cf121c", ink: "#fff6df", light: true, red: "#a81018", green: "#1d5c2c" },
  };
  const get = (k) => { try { return localStorage.getItem(k); } catch { return null; } };
  const set = (k, v) => { try { v == null ? localStorage.removeItem(k) : localStorage.setItem(k, v); } catch { /* private mode */ } };

  const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
  const mix = (a, b, t) => { const [x, y] = [rgb(a), rgb(b)]; return `rgb(${x.map((v, i) => Math.round(v + (y[i] - v) * t)).join(", ")})`; };
  /** A palette as CSS variables. The in-between shades are worked out, so a theme is just the list above. */
  function vars(t) {
    return {
      "--bg": t.bg, "--bg-rgb": rgb(t.bg).join(", "),
      "--raised": t.raised, "--raised-rgb": rgb(t.raised).join(", "),
      "--raised-2": mix(t.raised, t.text, t.light ? 0.09 : 0.1),
      "--line": mix(t.bg, t.text, 0.17),
      "--text": t.text, "--muted": t.muted,
      "--accent": t.accent, "--accent-rgb": rgb(t.accent).join(", "), "--on-accent": t.light ? t.raised : t.bg,
      "--sign": t.sign, "--sign-rgb": rgb(t.sign).join(", "), "--ink": t.ink,
      "--sign-edge": t.outline || t.sign, "--bulb": t.outline || (t.sign === "#330805" ? t.accent : t.sign),
      "--spill": t.outline ? "transparent" : `rgba(${rgb(t.sign).join(", ")}, ${t.light ? 0.45 : 0.3})`,
      "--red": t.red || (t.light ? "#b3261e" : "#ff7a6e"), "--green": t.green || (t.light ? "#1f6b38" : "#66d184"),
    };
  }

  function apply(name) {
    const key = THEMES[name] ? name : "marquee", t = THEMES[key];
    const root = document.documentElement;
    root.dataset.theme = key;
    root.style.colorScheme = t.light ? "light" : "dark";
    for (const [k, v] of Object.entries(vars(t))) root.style.setProperty(k, v);
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.content = t.bg;
    const bar = document.querySelector('meta[name="apple-mobile-web-app-status-bar-style"]');
    if (bar) bar.content = t.light ? "default" : "black-translucent";
    return key;
  }
  const current = () => get("marquee.theme") || get("marquee.themeDefault") || "marquee";
  apply(current());

  window.MarqueeTheme = {
    THEMES, apply, current,
    mine: () => get("marquee.theme"),
    /** This phone only (null: follow the default). */
    setMine(name) { set("marquee.theme", name); apply(current()); },
    /** The default for every phone, as the server reports it. */
    setDefault(name) { set("marquee.themeDefault", name); apply(current()); },
  };
})();
