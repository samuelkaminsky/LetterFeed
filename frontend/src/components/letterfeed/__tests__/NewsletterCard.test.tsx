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
})
