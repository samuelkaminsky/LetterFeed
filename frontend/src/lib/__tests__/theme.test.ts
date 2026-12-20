import {
  THEME_STORAGE_KEY,
  applyTheme,
  getStoredTheme,
  nextTheme,
  setStoredTheme,
  subscribeTheme,
} from "../theme"

describe("theme helpers", () => {
  beforeEach(() => {
    window.localStorage.clear()
    document.documentElement.classList.remove("light", "dark")
  })

  it("defaults to system when unset or invalid", () => {
    expect(getStoredTheme()).toBe("system")
    window.localStorage.setItem(THEME_STORAGE_KEY, "sepia")
    expect(getStoredTheme()).toBe("system")
  })

  it("cycles system -> light -> dark -> system", () => {
    expect(nextTheme("system")).toBe("light")
    expect(nextTheme("light")).toBe("dark")
    expect(nextTheme("dark")).toBe("system")
  })

  it("applies light, dark, and system classes on documentElement", () => {
    applyTheme("dark")
    expect(document.documentElement.classList.contains("dark")).toBe(true)
    expect(document.documentElement.classList.contains("light")).toBe(false)

    applyTheme("light")
    expect(document.documentElement.classList.contains("light")).toBe(true)
    expect(document.documentElement.classList.contains("dark")).toBe(false)

    applyTheme("system")
    expect(document.documentElement.classList.contains("light")).toBe(false)
    expect(document.documentElement.classList.contains("dark")).toBe(false)
  })

  it("persists explicit themes, removes system key, and notifies subscribers", () => {
    const listener = jest.fn()
    const unsubscribe = subscribeTheme(listener)

    setStoredTheme("light")
    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBe("light")
    expect(document.documentElement.classList.contains("light")).toBe(true)
    expect(listener).toHaveBeenCalledTimes(1)

    setStoredTheme("dark")
    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBe("dark")
    expect(document.documentElement.classList.contains("dark")).toBe(true)
    expect(listener).toHaveBeenCalledTimes(2)

    setStoredTheme("system")
    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBeNull()
    expect(document.documentElement.classList.contains("dark")).toBe(false)
    expect(document.documentElement.classList.contains("light")).toBe(false)
    expect(listener).toHaveBeenCalledTimes(3)

    window.localStorage.setItem(THEME_STORAGE_KEY, "dark")
    window.dispatchEvent(new StorageEvent("storage", { key: THEME_STORAGE_KEY }))
    expect(document.documentElement.classList.contains("dark")).toBe(true)
    expect(listener).toHaveBeenCalledTimes(4)

    unsubscribe()
    setStoredTheme("light")
    expect(listener).toHaveBeenCalledTimes(4)
  })
})
