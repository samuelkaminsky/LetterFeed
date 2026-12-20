export type ThemePreference = "system" | "light" | "dark"

export const THEME_STORAGE_KEY = "letterfeed-theme"

const themeListeners = new Set<() => void>()

function isThemePreference(value: string | null): value is ThemePreference {
  return value === "system" || value === "light" || value === "dark"
}

export function getStoredTheme(): ThemePreference {
  if (typeof window === "undefined") {
    return "system"
  }
  try {
    const raw = window.localStorage.getItem(THEME_STORAGE_KEY)
    return isThemePreference(raw) ? raw : "system"
  } catch {
    return "system"
  }
}

export function applyTheme(theme: ThemePreference): void {
  if (typeof document === "undefined") {
    return
  }
  const root = document.documentElement
  root.classList.remove("light", "dark")
  if (theme === "light" || theme === "dark") {
    root.classList.add(theme)
  }
}

export function setStoredTheme(theme: ThemePreference): void {
  if (typeof window !== "undefined") {
    try {
      if (theme === "system") {
        window.localStorage.removeItem(THEME_STORAGE_KEY)
      } else {
        window.localStorage.setItem(THEME_STORAGE_KEY, theme)
      }
    } catch {
      // Ignore storage quota or privacy-mode errors; still apply theme in-memory.
    }
  }
  applyTheme(theme)
  themeListeners.forEach((listener) => listener())
}

export function nextTheme(theme: ThemePreference): ThemePreference {
  if (theme === "system") return "light"
  if (theme === "light") return "dark"
  return "system"
}

export function subscribeTheme(listener: () => void): () => void {
  themeListeners.add(listener)
  if (typeof window === "undefined") {
    return () => {
      themeListeners.delete(listener)
    }
  }
  const handleStorage = (event: StorageEvent) => {
    if (event.key === null || event.key === THEME_STORAGE_KEY) {
      applyTheme(getStoredTheme())
      listener()
    }
  }
  window.addEventListener("storage", handleStorage)
  return () => {
    themeListeners.delete(listener)
    window.removeEventListener("storage", handleStorage)
  }
}

export function getThemeServerSnapshot(): ThemePreference {
  return "system"
}
