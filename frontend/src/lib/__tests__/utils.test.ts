import {
  STALE_NEWSLETTER_DAYS,
  formatDateTime,
  formatDuration,
  isNewsletterStale,
  isValidEmail,
  isValidHttpUrl,
  normalizeTags,
} from "../utils"

describe("isValidEmail", () => {
  it.each([
    "newsletter@example.com",
    "a+b.c@sub.example.co.uk",
    "*@example.com",
    "news-*@substack.com",
    "*-digest@news.example.io",
    "foo*bar@example.com",
    "user@example.xn--p1ai",
  ])("accepts valid email or local-part wildcard: %s", (value) => {
    expect(isValidEmail(value)).toBe(true)
  })

  it.each([
    "",
    "not-an-email",
    "*@",
    "@example.com",
    "user@*.com",
    "user@example.*",
    "*@*.example.com",
    "a@b@example.com",
    "user @example.com",
    " *@example.com",
    "*@example",
    "*@.com",
    "user@example..com",
    "user@-example.com",
    "user@example-.com",
  ])("rejects invalid email or domain wildcard: %s", (value) => {
    expect(isValidEmail(value)).toBe(false)
  })
})

describe("isValidHttpUrl", () => {
  it.each([
    "https://example.com/favicon.ico",
    "http://sub.example.org:8080/icon.png?v=1",
    "  https://cdn.example.com/logo.svg  ",
  ])("accepts valid http/https URL: %s", (value) => {
    expect(isValidHttpUrl(value)).toBe(true)
  })

  it.each([
    null,
    undefined,
    "",
    "   ",
    "ftp://example.com/favicon.ico",
    "javascript:alert(1)",
    "data:image/png;base64,abc",
    "http://",
    "not-a-url",
  ])("rejects invalid URL: %s", (value) => {
    expect(isValidHttpUrl(value)).toBe(false)
  })
})

describe("normalizeTags", () => {
  it("trims, removes empties, and deduplicates case-insensitively", () => {
    expect(normalizeTags([" Tech ", "", "tech", "Weekly", "  ", "WEEKLY"])).toEqual([
      "Tech",
      "Weekly",
    ])
  })

  it("returns empty array for null/undefined", () => {
    expect(normalizeTags(null)).toEqual([])
    expect(normalizeTags(undefined)).toEqual([])
  })
})

describe("formatDateTime", () => {
  it("returns Never for empty input and Unknown for invalid dates", () => {
    expect(formatDateTime(null)).toBe("Never")
    expect(formatDateTime(undefined)).toBe("Never")
    expect(formatDateTime("not-a-date")).toBe("Unknown")
  })

  it("formats valid ISO timestamps", () => {
    const formatted = formatDateTime("2026-12-18T14:30:00Z")
    expect(formatted).toContain("2026")
  })
})

describe("isNewsletterStale", () => {
  const nowMs = Date.parse("2026-12-21T00:00:00Z")

  it("exports STALE_NEWSLETTER_DAYS as 30", () => {
    expect(STALE_NEWSLETTER_DAYS).toBe(30)
  })

  it("returns true only when active and last_received_at is strictly older than 30 days", () => {
    expect(
      isNewsletterStale(
        { is_active: true, last_received_at: "2026-11-20T23:59:59Z" },
        nowMs
      )
    ).toBe(true)

    // Exactly 30 days is not stale
    expect(
      isNewsletterStale(
        { is_active: true, last_received_at: "2026-11-21T00:00:00Z" },
        nowMs
      )
    ).toBe(false)

    // Within 30 days
    expect(
      isNewsletterStale(
        { is_active: true, last_received_at: "2026-12-10T00:00:00Z" },
        nowMs
      )
    ).toBe(false)
  })

  it("returns false when inactive or last_received_at is missing/invalid", () => {
    expect(
      isNewsletterStale(
        { is_active: false, last_received_at: "2026-01-01T00:00:00Z" },
        nowMs
      )
    ).toBe(false)
    expect(isNewsletterStale({ is_active: true, last_received_at: null }, nowMs)).toBe(false)
    expect(isNewsletterStale({ is_active: true, last_received_at: undefined }, nowMs)).toBe(false)
    expect(isNewsletterStale({ is_active: true, last_received_at: "not-a-date" }, nowMs)).toBe(false)
  })
})

describe("formatDuration", () => {
  it("formats milliseconds, seconds, minutes, and hours", () => {
    expect(
      formatDuration("2026-12-18T14:30:00.000Z", "2026-12-18T14:30:00.000Z")
    ).toBe("0ms")
    expect(
      formatDuration("2026-12-18T14:30:00.000Z", "2026-12-18T14:30:00.420Z")
    ).toBe("420ms")
    expect(
      formatDuration("2026-12-18T14:30:00.000Z", "2026-12-18T14:30:01.400Z")
    ).toBe("1.4s")
    expect(
      formatDuration("2026-12-18T14:30:00.000Z", "2026-12-18T14:30:05.000Z")
    ).toBe("5s")
    expect(
      formatDuration("2026-12-18T14:30:00Z", "2026-12-18T14:32:15Z")
    ).toBe("2m 15s")
    expect(
      formatDuration("2026-12-18T14:30:00Z", "2026-12-18T14:32:00Z")
    ).toBe("2m")
    expect(
      formatDuration("2026-12-18T14:30:00Z", "2026-12-18T15:35:00Z")
    ).toBe("1h 5m")
  })

  it("returns null for missing, invalid, or negative durations", () => {
    expect(formatDuration(null, "2026-12-18T14:30:05Z")).toBeNull()
    expect(formatDuration("2026-12-18T14:30:00Z", null)).toBeNull()
    expect(formatDuration("bad", "2026-12-18T14:30:05Z")).toBeNull()
    expect(formatDuration("2026-12-18T14:30:05Z", "2026-12-18T14:30:00Z")).toBeNull()
  })
})
