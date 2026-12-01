import React, { useState } from "react";

export function Logo() {
  return <svg aria-hidden="true" className="logo" viewBox="0 0 32 32" fill="none" stroke="currentColor" strokeWidth="2.2">
    <path d="M4 10 11 15 16 6 21 15 28 10 25 22H7ZM8 26H24" />
  </svg>;
}

const paths = {
  sun: "M12 7.5a4.5 4.5 0 1 0 0 9 4.5 4.5 0 0 0 0-9zM12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5",
  moon: "M20.5 14a8.8 8.8 0 0 1-10.6-10.6A9 9 0 1 0 20.5 14z",
  add: "M12 5v14M5 12h14", close: "m6 6 12 12M18 6 6 18", up: "M12 19V5m-6 6 6-6 6 6",
  next: "M4 12h15m-6-6 6 6-6 6", panel: "M3 4h18v16H3zM15 4v16",
  chevron: "m9 5 7 7-7 7", external: "M13 4h7v7m0-7-10 10M9 6H4v14h14v-5",
  folder: "M3 6h7l2 3h9v11H3z", file: "M6 3h8l4 4v14H6zM14 3v5h4",
  tasks: "M9 6h11M9 12h11M9 18h11M3 6h1M3 12h1M3 18h1",
  chat: "M4 4h16v12H9l-5 4z", tool: "m4 6 5 5-5 5m8 1h7",
  wake: "m13 2-8 12h6l-1 8 9-13h-7z", done: "m4 12 5 5L20 6", stop: "M6 6h12v12H6z",
};
export function Icon({ name }) {
  return <svg className="icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round"><path d={paths[name]} /></svg>;
}

export function ThemeToggle() {
  const [theme, setTheme] = useState(() => document.documentElement.dataset.theme);
  const dark = theme === "dark";
  const label = dark ? "浅色" : "深色";
  function toggle() {
    const next = dark ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    document.querySelector('meta[name="theme-color"]').content = dark ? "#FFFFFF" : "#000000";
    try { localStorage.setItem("openbot-theme", next); } catch { /* 当前标签页仍可切换主题。 */ }
    setTheme(next);
  }
  return <button type="button" className="icon-btn theme-switch" title={label} aria-label={"切换为" + label + "主题"} onClick={toggle}>
    <Icon name={dark ? "sun" : "moon"} /></button>;
}
