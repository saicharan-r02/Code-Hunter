// Light, dark or follow the computer. The choice is remembered in this browser only (and the page works without it).
const KEY = "codehunter-theme";

export const getTheme = () => {
  try { return localStorage.getItem(KEY) || "auto"; } catch { return "auto"; }
};

export function applyTheme(theme) {
  const root = document.documentElement;
  if (theme === "light" || theme === "dark") root.setAttribute("data-theme", theme);
  else root.removeAttribute("data-theme");
  try { localStorage.setItem(KEY, theme); } catch { /* private window: the choice lasts until reload */ }
}

export const isDark = (theme) =>
  theme === "dark" || (theme === "auto" && typeof matchMedia === "function" && matchMedia("(prefers-color-scheme: dark)").matches);
