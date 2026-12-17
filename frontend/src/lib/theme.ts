/** Light / dark theme: one data-theme attribute on <html> swaps every colour
 * (see the variables at the top of index.css). index.html applies the saved
 * choice before first paint, so there's no flash on load. */
export type Theme = "light" | "dark";

const KEY = "gramglean.theme";

export function currentTheme(): Theme {
  return document.documentElement.dataset.theme === "light" ? "light" : "dark";
}

export function setTheme(theme: Theme): void {
  const root = document.documentElement;
  const apply = () => {
    root.dataset.theme = theme;
    // Browser chrome (mobile address bar) follows the page background.
    const rgb = getComputedStyle(root).getPropertyValue("--carbon-default").trim();
    document.querySelector('meta[name="theme-color"]')?.setAttribute("content", `rgb(${rgb.split(/\s+/).join(",")})`);
  };
  try {
    localStorage.setItem(KEY, theme);
  } catch {
    // storage unavailable: the choice lasts for this visit only
  }
  // View Transitions: the browser snapshots the page and crossfades on the
  // compositor — one cheap fade instead of re-animating every colour.
  const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
  if (!reduce && typeof document.startViewTransition === "function") {
    document.startViewTransition(apply);
  } else {
    apply();
  }
}
