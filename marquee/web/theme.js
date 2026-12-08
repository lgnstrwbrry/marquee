/* Colour themes. Loaded in <head> so the page never flashes the wrong colours.
   A phone's own choice (marquee.theme) wins over the default set in Settings for every phone. */
(() => {
  "use strict";
  const THEMES = {
    marquee: { label: "Marquee", bg: "#0b0a09", surface: "#151311", accent: "#f4b13e", glow: "#2a1f10" },
    midnight: { label: "Midnight", bg: "#070a12", surface: "#0f1420", accent: "#5ea0ff", glow: "#0f2142" },
    velvet: { label: "Velvet", bg: "#0d0506", surface: "#180a0d", accent: "#d9b45a", glow: "#3a0d16" },
    emerald: { label: "Emerald", bg: "#050f0b", surface: "#0c1813", accent: "#3ecf8e", glow: "#0b2c1f" },
    oled: { label: "OLED black", bg: "#000000", surface: "#0b0b0b", accent: "#f2f2f2", glow: "#000000" },
    daylight: { label: "Daylight", bg: "#f3efe9", surface: "#ffffff", accent: "#b56d00", glow: "#f8dcae" },
  };
  const get = (k) => { try { return localStorage.getItem(k); } catch { return null; } };
  const set = (k, v) => { try { v == null ? localStorage.removeItem(k) : localStorage.setItem(k, v); } catch { /* private mode */ } };

  function apply(name) {
    const t = THEMES[name] ? name : "marquee";
    const root = document.documentElement;
    if (t === "marquee") delete root.dataset.theme; else root.dataset.theme = t;
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.content = THEMES[t].bg;
    const bar = document.querySelector('meta[name="apple-mobile-web-app-status-bar-style"]');
    if (bar) bar.content = t === "daylight" ? "default" : "black-translucent";
    return t;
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
