import { useEffect, useState } from "react";

export type ThemeId = "dark" | "light" | "warm" | "cold";
export const THEMES: { id: ThemeId; label: string }[] = [
  { id: "dark", label: "Тёмная" },
  { id: "light", label: "Светлая" },
  { id: "warm", label: "Тёплая" },
  { id: "cold", label: "Холодная" },
];
const STORAGE_KEY = "mlstudio-theme";

function currentTheme(): ThemeId {
  const value = document.documentElement.dataset.theme as ThemeId | undefined;
  return value && THEMES.some((t) => t.id === value) ? value : "dark";
}

export function applyTheme(theme: ThemeId) {
  document.documentElement.dataset.theme = theme;
  try {
    localStorage.setItem(STORAGE_KEY, theme);
  } catch {
    // storage can be unavailable in private mode
  }
}

export function ThemeSwitcher({ compact = false }: { compact?: boolean }) {
  const [theme, setTheme] = useState<ThemeId>(() => currentTheme());
  useEffect(() => {
    const onChange = (event: Event) => {
      const next = (event as CustomEvent).detail as ThemeId;
      if (next) setTheme(next);
    };
    window.addEventListener("mlstudio-theme-change", onChange);
    return () => window.removeEventListener("mlstudio-theme-change", onChange);
  }, []);
  return (
    <label className={`theme-switcher ${compact ? "compact" : ""}`} title="Тема интерфейса">
      <span className="theme-dot" aria-hidden="true" />
      <select
        aria-label="Тема интерфейса"
        value={theme}
        onChange={(e) => {
          const next = e.target.value as ThemeId;
          setTheme(next);
          applyTheme(next);
          window.dispatchEvent(new CustomEvent("mlstudio-theme-change", { detail: next }));
        }}
      >
        {THEMES.map((t) => (
          <option key={t.id} value={t.id}>{t.label}</option>
        ))}
      </select>
    </label>
  );
}
