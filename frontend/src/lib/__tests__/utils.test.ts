import { formatDateTime, isValidEmail, normalizeTags } from "../utils"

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
