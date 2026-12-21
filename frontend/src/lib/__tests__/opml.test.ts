import { buildOpml, downloadOpml } from "../opml"
import { Newsletter } from "../api"

const newsletter = (overrides: Partial<Newsletter>): Newsletter => ({
  id: "abc123",
  name: "Daily News",
  slug: "daily-news",
  is_active: true,
  extract_content: false,
  senders: [],
  entries_count: 0,
  ...overrides,
})

describe("buildOpml", () => {
  it("lists one absolute, ID-based feed URL per newsletter", () => {
    const opml = buildOpml(
      [newsletter({}), newsletter({ id: "xyz789", name: "Weekly", slug: null })],
      "https://letterfeed.example.com"
    )

    expect(opml).toContain('<opml version="2.0">')
    expect(opml).toContain('xmlUrl="https://letterfeed.example.com/api/feeds/abc123"')
    expect(opml).toContain('xmlUrl="https://letterfeed.example.com/api/feeds/xyz789"')
    expect(opml).not.toContain("daily-news")
    expect(opml.match(/type="rss"/g)).toHaveLength(2)
  })

  it("escapes XML special characters in newsletter names", () => {
    const opml = buildOpml([newsletter({ name: `Tom & Jerry's "<News>"` })], "https://x.test")

    expect(opml).toContain('text="Tom &amp; Jerry&apos;s &quot;&lt;News&gt;&quot;"')
    expect(new DOMParser().parseFromString(opml, "application/xml").querySelector("parsererror")).toBeNull()
  })

  it("uses slug URLs when auth is disabled and falls back to ID when slug is null", () => {
    const opml = buildOpml(
      [newsletter({}), newsletter({ id: "xyz789", name: "Weekly", slug: null })],
      "https://letterfeed.example.com",
      false
    )

    expect(opml).toContain('xmlUrl="https://letterfeed.example.com/api/feeds/daily-news"')
    expect(opml).toContain('xmlUrl="https://letterfeed.example.com/api/feeds/xyz789"')
  })

  it("groups tagged newsletters into sorted tag folders and leaves untagged at root", () => {
    const opml = buildOpml(
      [
        newsletter({ id: "1", name: "AI & ML", slug: null, tags: ["tech", "ai"] }),
        newsletter({ id: "2", name: "Macro", slug: null, tags: ["finance"] }),
        newsletter({ id: "3", name: "General", slug: null, tags: [] }),
      ],
      "https://x.test"
    )

    const doc = new DOMParser().parseFromString(opml, "application/xml")
    expect(doc.querySelector("parsererror")).toBeNull()

    const root = doc.querySelector('outline[text="LetterFeed"]')
    expect(root).not.toBeNull()

    const directChildren = Array.from(root!.children)
    expect(directChildren.map((el) => el.getAttribute("text"))).toEqual([
      "ai",
      "finance",
      "tech",
      "General",
    ])
    expect(directChildren[0].querySelectorAll('outline[type="rss"]')).toHaveLength(1)
    expect(directChildren[0].children[0].getAttribute("text")).toBe("AI & ML")
    expect(directChildren[2].children[0].getAttribute("text")).toBe("AI & ML")
  })

  it("appends format query parameter when format is rss or json", () => {
    const rssOpml = buildOpml([newsletter({ id: "abc123", tags: ["tech"] })], "https://x.test", true, "rss")
    expect(rssOpml).toContain('xmlUrl="https://x.test/api/feeds/abc123?format=rss"')

    const jsonOpml = buildOpml([newsletter({ slug: "daily-news" })], "https://x.test", false, "json")
    expect(jsonOpml).toContain('xmlUrl="https://x.test/api/feeds/daily-news?format=json"')
  })
})

describe("downloadOpml", () => {
  it("downloads the OPML as letterfeed.opml with the requested format", async () => {
    let capturedBlob: Blob | undefined
    const createObjectURL = jest.fn((blob: Blob) => {
      capturedBlob = blob
      return "blob:opml"
    })
    const revokeObjectURL = jest.fn()
    Object.assign(URL, { createObjectURL, revokeObjectURL })
    const click = jest.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      expect(this.download).toBe("letterfeed.opml")
      expect(this.href).toBe("blob:opml")
    })

    downloadOpml([newsletter({})], "https://x.test", true, "rss")

    expect(click).toHaveBeenCalledTimes(1)
    expect(createObjectURL).toHaveBeenCalledWith(expect.any(Blob))
    if (capturedBlob && typeof capturedBlob.text === "function") {
      expect(await capturedBlob.text()).toContain("/api/feeds/abc123?format=rss")
    }
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:opml")
    click.mockRestore()
  })
})
