import React from "react"
import { render, screen, fireEvent, waitFor } from "@testing-library/react"
import "@testing-library/jest-dom"
import { NewsletterCard } from "../NewsletterCard"
import { Newsletter, getFeedUrl, type FeedFormat } from "@/lib/api"

jest.mock("sonner", () => ({
  toast: {
    success: jest.fn(),
    error: jest.fn(),
  },
}))

const writeText = jest.fn().mockResolvedValue(undefined)
Object.assign(navigator, {
  clipboard: {
    writeText,
  },
})

// Mock the getFeedUrl function
jest.mock("@/lib/api", () => ({
  ...jest.requireActual("@/lib/api"),
  getFeedUrl: jest.fn(
    (newsletter: Newsletter, isAuthEnabled = true, format: FeedFormat = "atom") => {
      void isAuthEnabled
      const base = `http://mock-api/feeds/${newsletter.slug || newsletter.id}`
      return format === "atom" ? base : `${base}?format=${format}`
    }
  ),
}))

const mockNewsletter: Newsletter = {
  id: "1",
  name: "Tech Weekly",
  slug: "tech-weekly",
  is_active: true,
  extract_content: false,
  senders: [
    { id: "1", email: "contact@techweekly.com" },
    { id: "2", email: "updates@techweekly.com" },
  ],
  entries_count: 42,
}

describe("NewsletterCard", () => {
  beforeEach(() => {
    jest.clearAllMocks()
  })

  it("renders newsletter details correctly", () => {
    const handleEdit = jest.fn()
    render(<NewsletterCard newsletter={mockNewsletter} onEdit={handleEdit} />)

    expect(screen.getByText("Tech Weekly")).toBeInTheDocument()
    expect(screen.queryByText("Paused")).not.toBeInTheDocument()
    expect(screen.getByText("42 entries")).toBeInTheDocument()
    expect(screen.getByText("contact@techweekly.com")).toBeInTheDocument()
    expect(screen.getByText("updates@techweekly.com")).toBeInTheDocument()

    const feedLink = screen.getByRole("link")
    expect(feedLink).toHaveAttribute("href", "http://mock-api/feeds/tech-weekly")
    expect(screen.getByText("http://mock-api/feeds/tech-weekly")).toBeInTheDocument()
    expect(getFeedUrl).toHaveBeenCalledWith(mockNewsletter, true, "atom")
  })

  it("passes isAuthEnabled to getFeedUrl", () => {
    render(<NewsletterCard newsletter={mockNewsletter} onEdit={jest.fn()} isAuthEnabled={false} />)
    expect(getFeedUrl).toHaveBeenCalledWith(mockNewsletter, false, "atom")
  })

  it("switches feed format between Atom, RSS, and JSON and updates link and copy URL", async () => {
    render(<NewsletterCard newsletter={mockNewsletter} onEdit={jest.fn()} />)

    const group = screen.getByRole("group", { name: "Feed format" })
    expect(group).toBeInTheDocument()

    const atomBtn = screen.getByRole("button", { name: "Atom" })
    const rssBtn = screen.getByRole("button", { name: "RSS" })
    const jsonBtn = screen.getByRole("button", { name: "JSON" })

    expect(atomBtn).toHaveAttribute("aria-pressed", "true")
    expect(rssBtn).toHaveAttribute("aria-pressed", "false")
    expect(jsonBtn).toHaveAttribute("aria-pressed", "false")

    fireEvent.click(rssBtn)
    expect(rssBtn).toHaveAttribute("aria-pressed", "true")
    expect(atomBtn).toHaveAttribute("aria-pressed", "false")
    expect(getFeedUrl).toHaveBeenLastCalledWith(mockNewsletter, true, "rss")
    expect(screen.getByRole("link")).toHaveAttribute(
      "href",
      "http://mock-api/feeds/tech-weekly?format=rss"
    )
    expect(screen.getByText("http://mock-api/feeds/tech-weekly?format=rss")).toBeInTheDocument()

    fireEvent.click(jsonBtn)
    expect(jsonBtn).toHaveAttribute("aria-pressed", "true")
    expect(getFeedUrl).toHaveBeenLastCalledWith(mockNewsletter, true, "json")
    expect(screen.getByRole("link")).toHaveAttribute(
      "href",
      "http://mock-api/feeds/tech-weekly?format=json"
    )

    fireEvent.click(screen.getByTitle("Copy RSS URL"))
    await waitFor(() => {
      expect(writeText).toHaveBeenCalledWith("http://mock-api/feeds/tech-weekly?format=json")
    })
  })

  it('renders a "Paused" badge when newsletter is inactive', () => {
    const pausedNewsletter = { ...mockNewsletter, is_active: false }
    render(<NewsletterCard newsletter={pausedNewsletter} onEdit={jest.fn()} />)
    expect(screen.getByText("Paused")).toBeInTheDocument()
  })

  it('calls the onEdit function with the correct newsletter when the edit button is clicked', () => {
    const handleEdit = jest.fn()
    render(<NewsletterCard newsletter={mockNewsletter} onEdit={handleEdit} />)

    const editButton = screen.getByRole("button", { name: /edit newsletter/i })
    fireEvent.click(editButton)

    expect(handleEdit).toHaveBeenCalledTimes(1)
    expect(handleEdit).toHaveBeenCalledWith(mockNewsletter)
  })

  it('displays "entry" for a single entry', () => {
    const singleEntryNewsletter = { ...mockNewsletter, entries_count: 1 }
    render(<NewsletterCard newsletter={singleEntryNewsletter} onEdit={jest.fn()} />)

    expect(screen.getByText("1 entry")).toBeInTheDocument()
  })

  it("renders tags, last_received_at, quick Pause/Resume button, and Entries button", () => {
    const handleToggleActive = jest.fn()
    const handleViewEntries = jest.fn()
    const enriched: Newsletter = {
      ...mockNewsletter,
      tags: ["tech", "weekly"],
      last_received_at: "2026-12-18T14:30:00Z",
    }

    const { rerender } = render(
      <NewsletterCard
        newsletter={enriched}
        onEdit={jest.fn()}
        onToggleActive={handleToggleActive}
        onViewEntries={handleViewEntries}
      />
    )

    expect(screen.getByText("tech")).toBeInTheDocument()
    expect(screen.getByText("weekly")).toBeInTheDocument()
    expect(screen.getByText(/Last:/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole("button", { name: /Pause Newsletter/i }))
    expect(handleToggleActive).toHaveBeenCalledWith(enriched)

    fireEvent.click(screen.getByRole("button", { name: /Entries/i }))
    expect(handleViewEntries).toHaveBeenCalledWith(enriched)

    const paused = { ...enriched, is_active: false }
    rerender(
      <NewsletterCard
        newsletter={paused}
        onEdit={jest.fn()}
        onToggleActive={handleToggleActive}
      />
    )
    expect(screen.getByRole("button", { name: /Resume Newsletter/i })).toBeInTheDocument()
  })

  it("renders Reprocess button, invokes onReprocess, and disables while reprocessing", () => {
    const handleReprocess = jest.fn()
    const { rerender } = render(
      <NewsletterCard
        newsletter={mockNewsletter}
        onEdit={jest.fn()}
        onReprocess={handleReprocess}
      />
    )

    const reprocessBtn = screen.getByRole("button", { name: /Reprocess/i })
    expect(reprocessBtn).toBeEnabled()
    fireEvent.click(reprocessBtn)
    expect(handleReprocess).toHaveBeenCalledTimes(1)
    expect(handleReprocess).toHaveBeenCalledWith(mockNewsletter)

    rerender(
      <NewsletterCard
        newsletter={mockNewsletter}
        onEdit={jest.fn()}
        onReprocess={handleReprocess}
        isReprocessing={true}
      />
    )
    const busyBtn = screen.getByRole("button", { name: /Reprocessing\.\.\./i })
    expect(busyBtn).toBeDisabled()
  })

  it("renders custom feed icon for valid http(s) URL, falls back on error, and retries when URL changes", () => {
    const withIcon: Newsletter = {
      ...mockNewsletter,
      icon_url: "https://example.com/favicon.ico",
    }
    const { container, rerender } = render(
      <NewsletterCard newsletter={withIcon} onEdit={jest.fn()} />
    )

    const img = container.querySelector("img")
    expect(img).toBeInTheDocument()
    expect(img).toHaveAttribute("src", "https://example.com/favicon.ico")
    expect(img).toHaveAttribute("referrerpolicy", "no-referrer")

    // Trigger image error -> falls back to Rss icon
    fireEvent.error(img!)
    expect(container.querySelector("img")).not.toBeInTheDocument()

    // Changing icon_url resets error state without needing useEffect
    rerender(
      <NewsletterCard
        newsletter={{ ...mockNewsletter, icon_url: "https://example.com/new-icon.png" }}
        onEdit={jest.fn()}
      />
    )
    const nextImg = container.querySelector("img")
    expect(nextImg).toBeInTheDocument()
    expect(nextImg).toHaveAttribute("src", "https://example.com/new-icon.png")
  })

  it("ignores non-http(s) icon_url values", () => {
    const { container } = render(
      <NewsletterCard
        newsletter={{ ...mockNewsletter, icon_url: "javascript:alert(1)" }}
        onEdit={jest.fn()}
      />
    )
    expect(container.querySelector("img")).not.toBeInTheDocument()
  })

  it("renders Stale badge only for active newsletters older than 30 days", () => {
    const oldDate = new Date(Date.now() - 35 * 86_400_000).toISOString()
    const recentDate = new Date(Date.now() - 5 * 86_400_000).toISOString()

    const { rerender } = render(
      <NewsletterCard
        newsletter={{ ...mockNewsletter, is_active: true, last_received_at: oldDate }}
        onEdit={jest.fn()}
      />
    )
    const staleBadge = screen.getByText("Stale")
    expect(staleBadge).toBeInTheDocument()
    expect(staleBadge).toHaveAttribute("title", "No new issues received in over 30 days")

    // Paused newsletter should not show Stale
    rerender(
      <NewsletterCard
        newsletter={{ ...mockNewsletter, is_active: false, last_received_at: oldDate }}
        onEdit={jest.fn()}
      />
    )
    expect(screen.queryByText("Stale")).not.toBeInTheDocument()

    // Recent active newsletter should not show Stale
    rerender(
      <NewsletterCard
        newsletter={{ ...mockNewsletter, is_active: true, last_received_at: recentDate }}
        onEdit={jest.fn()}
      />
    )
    expect(screen.queryByText("Stale")).not.toBeInTheDocument()
  })

  it("renders accessible selection checkbox only in selection mode and invokes onToggleSelect", () => {
    const handleToggleSelect = jest.fn()
    const { rerender } = render(
      <NewsletterCard newsletter={mockNewsletter} onEdit={jest.fn()} />
    )
    expect(screen.queryByRole("checkbox", { name: "Select Tech Weekly" })).not.toBeInTheDocument()

    rerender(
      <NewsletterCard
        newsletter={mockNewsletter}
        onEdit={jest.fn()}
        isSelectionMode={true}
        isSelected={false}
        onToggleSelect={handleToggleSelect}
      />
    )
    const checkbox = screen.getByRole("checkbox", { name: "Select Tech Weekly" })
    expect(checkbox).toBeInTheDocument()
    expect(checkbox).not.toBeChecked()

    fireEvent.click(checkbox)
    expect(handleToggleSelect).toHaveBeenCalledTimes(1)
    expect(handleToggleSelect).toHaveBeenCalledWith(mockNewsletter)

    rerender(
      <NewsletterCard
        newsletter={mockNewsletter}
        onEdit={jest.fn()}
        isSelectionMode={true}
        isSelected={true}
        onToggleSelect={handleToggleSelect}
      />
    )
    expect(screen.getByRole("checkbox", { name: "Select Tech Weekly" })).toBeChecked()
  })

  it("renders Unsubscribe link for safe https and mailto URLs and ignores unsafe schemes", () => {
    const { rerender } = render(
      <NewsletterCard
        newsletter={{
          ...mockNewsletter,
          unsubscribe_url: "https://techweekly.com/unsubscribe?id=1",
        }}
        onEdit={jest.fn()}
      />
    )
    const httpsLink = screen.getByRole("link", { name: /Unsubscribe from Tech Weekly/i })
    expect(httpsLink).toHaveAttribute("href", "https://techweekly.com/unsubscribe?id=1")
    expect(httpsLink).toHaveAttribute("target", "_blank")
    expect(httpsLink).toHaveAttribute("rel", "noopener noreferrer")

    rerender(
      <NewsletterCard
        newsletter={{
          ...mockNewsletter,
          unsubscribe_url: "mailto:unsub@techweekly.com?subject=unsubscribe",
        }}
        onEdit={jest.fn()}
      />
    )
    const mailtoLink = screen.getByRole("link", { name: /Unsubscribe from Tech Weekly/i })
    expect(mailtoLink).toHaveAttribute(
      "href",
      "mailto:unsub@techweekly.com?subject=unsubscribe"
    )
    expect(mailtoLink).not.toHaveAttribute("target")

    rerender(
      <NewsletterCard
        newsletter={{
          ...mockNewsletter,
          unsubscribe_url: "javascript:alert(1)",
        }}
        onEdit={jest.fn()}
      />
    )
    expect(
      screen.queryByRole("link", { name: /Unsubscribe from Tech Weekly/i })
    ).not.toBeInTheDocument()
  })
})
