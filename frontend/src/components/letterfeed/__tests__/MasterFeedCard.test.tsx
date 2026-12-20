import React from "react"
import { fireEvent, render, screen } from "@testing-library/react"
import "@testing-library/jest-dom"
import { MasterFeedCard } from "../MasterFeedCard"
import { downloadOpml } from "@/lib/opml"
import { Newsletter, getMasterFeedUrl, rotateMasterFeedToken } from "@/lib/api"
import { toast } from "sonner"

// Mock API functions
jest.mock("@/lib/api", () => ({
  ...jest.requireActual("@/lib/api"),
  getMasterFeedUrl: jest.fn((token?: string | null, format?: string) => {
    const base = token ? `http://mock-api/feeds/all?token=${token}` : "http://mock-api/feeds/all"
    if (format && format !== "atom") {
      return `${base}${base.includes("?") ? "&" : "?"}format=${format}`
    }
    return base
  }),
  rotateMasterFeedToken: jest.fn(),
}))

jest.mock("@/lib/opml", () => ({
  downloadOpml: jest.fn(),
}))

// Mock the toast
jest.mock("sonner", () => ({
  toast: {
    success: jest.fn(),
    error: jest.fn(),
  },
}))

// Mock navigator.clipboard
Object.assign(navigator, {
  clipboard: {
    writeText: jest.fn(),
  },
})

describe("MasterFeedCard", () => {
  beforeEach(() => {
    jest.clearAllMocks()
  })

  it("renders the master feed card with the correct URL", () => {
    render(<MasterFeedCard />)

    expect(screen.getByText("Master RSS Feed")).toBeInTheDocument()
    expect(
      screen.getByText(
        "Subscribing to this aggregated feed lets you receive new entries from all of your newsletters combined in a single channel in your RSS reader."
      )
    ).toBeInTheDocument()

    const feedLink = screen.getByRole("link")
    expect(feedLink).toHaveAttribute("href", "http://mock-api/feeds/all")
    expect(screen.getByText("http://mock-api/feeds/all")).toBeInTheDocument()
  })

  it("switches displayed and linked feed URL when format changes", () => {
    render(<MasterFeedCard masterFeedToken="tok-1" />)

    fireEvent.click(screen.getByRole("button", { name: "RSS" }))
    expect(getMasterFeedUrl).toHaveBeenLastCalledWith("tok-1", "rss")
    expect(screen.getByText("http://mock-api/feeds/all?token=tok-1&format=rss")).toBeInTheDocument()

    fireEvent.click(screen.getByRole("button", { name: "JSON" }))
    expect(getMasterFeedUrl).toHaveBeenLastCalledWith("tok-1", "json")
    expect(screen.getByRole("link")).toHaveAttribute(
      "href",
      "http://mock-api/feeds/all?token=tok-1&format=json"
    )
  })

  it("hides the OPML export when there are no newsletters", () => {
    render(<MasterFeedCard />)
    expect(screen.queryByRole("button", { name: /export opml/i })).not.toBeInTheDocument()
  })

  it("exports the newsletters as OPML with isAuthEnabled and selected format forwarded", () => {
    const newsletters: Newsletter[] = [
      {
        id: "abc123",
        name: "Daily News",
        slug: "daily-news",
        is_active: true,
        extract_content: false,
        senders: [],
        entries_count: 0,
      },
    ]
    const { rerender } = render(<MasterFeedCard newsletters={newsletters} />)

    fireEvent.click(screen.getByRole("button", { name: /export opml/i }))
    expect(downloadOpml).toHaveBeenCalledWith(newsletters, expect.any(String), true, "atom")

    fireEvent.click(screen.getByRole("button", { name: "RSS" }))
    fireEvent.click(screen.getByRole("button", { name: /export opml/i }))
    expect(downloadOpml).toHaveBeenLastCalledWith(newsletters, expect.any(String), true, "rss")

    rerender(<MasterFeedCard newsletters={newsletters} isAuthEnabled={false} />)
    fireEvent.click(screen.getByRole("button", { name: "JSON" }))
    fireEvent.click(screen.getByRole("button", { name: /export opml/i }))
    expect(downloadOpml).toHaveBeenLastCalledWith(newsletters, expect.any(String), false, "json")
  })

  it("requires inline confirmation to rotate the master feed token", async () => {
    const onTokenRotated = jest.fn()
    ;(rotateMasterFeedToken as jest.Mock).mockResolvedValueOnce({ master_feed_token: "new-tok" })

    render(
      <MasterFeedCard
        masterFeedToken="old-tok"
        isAuthEnabled={true}
        onTokenRotated={onTokenRotated}
      />
    )

    fireEvent.click(screen.getByRole("button", { name: /Rotate Token/i }))
    expect(rotateMasterFeedToken).not.toHaveBeenCalled()
    expect(screen.getByRole("button", { name: /^Cancel$/i })).toHaveFocus()

    fireEvent.click(screen.getByRole("button", { name: /^Cancel$/i }))
    expect(rotateMasterFeedToken).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole("button", { name: /Rotate Token/i }))
    fireEvent.click(screen.getByRole("button", { name: /Confirm Rotate/i }))

    await screen.findByRole("button", { name: /Rotate Token/i })
    expect(rotateMasterFeedToken).toHaveBeenCalledTimes(1)
    expect(toast.success).toHaveBeenCalledWith("Master feed token rotated!")
    expect(onTokenRotated).toHaveBeenCalledTimes(1)
  })
})
