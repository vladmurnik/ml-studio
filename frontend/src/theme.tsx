import { useEffect, useState } from "react";
import { useI18n } from "./i18n";

export type ThemeId = "dark" | "light" | "warm" | "cold";
export const THEMES: { id: ThemeId }[] = [
  { id: "dark" },
  { id: "light" },
  { id: "warm" },
  { id: "cold" },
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
  const { t } = useI18n();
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
    <label className={`theme-switcher ${compact ? "compact" : ""}`} title={t("theme.label")}>
      <span className="theme-dot" aria-hidden="true" />
      <select
        aria-label={t("theme.label")}
        value={theme}
        onChange={(e) => {
          const next = e.target.value as ThemeId;
          setTheme(next);
          applyTheme(next);
          window.dispatchEvent(new CustomEvent("mlstudio-theme-change", { detail: next }));
        }}
      >
        {THEMES.map((item) => (
          <option key={item.id} value={item.id}>{t(`theme.${item.id}`)}</option>
        ))}
      </select>
    </label>
  );
}
