import React from "react"
import { render, screen, fireEvent, waitFor } from "@testing-library/react"
import "@testing-library/jest-dom"
import { NewsletterList } from "../NewsletterList"
import { Newsletter } from "@/lib/api"

jest.mock("sonner", () => ({
  toast: {
    success: jest.fn(),
    error: jest.fn(),
  },
}))

Object.assign(navigator, {
  clipboard: {
    writeText: jest.fn().mockResolvedValue(undefined),
  },
})

// Mock the child component to isolate the list component's behavior
jest.mock("../NewsletterCard", () => ({
  NewsletterCard: ({
    newsletter,
    isAuthEnabled,
    isSelectionMode,
    isSelected,
    onToggleSelect,
  }: {
    newsletter: Newsletter
    isAuthEnabled?: boolean
    isSelectionMode?: boolean
    isSelected?: boolean
    onToggleSelect?: (newsletter: Newsletter) => void
  }) => (
    <div
      data-testid={`newsletter-card-${newsletter.id}`}
      data-auth-enabled={String(isAuthEnabled)}
    >
      {isSelectionMode && (
        <input
          type="checkbox"
          aria-label={`Select ${newsletter.name}`}
          checked={Boolean(isSelected)}
          onChange={() => onToggleSelect?.(newsletter)}
        />
      )}
      {newsletter.name}
    </div>
  ),
}))

const mockNewsletters: Newsletter[] = [
  {
    id: "1",
    name: "Alpha Tech",
    slug: null,
    is_active: true,
    extract_content: false,
    senders: [{ id: "s1", email: "alpha@tech.example.com" }],
    entries_count: 10,
    tags: ["tech", "daily"],
    last_received_at: "2026-12-10T10:00:00Z",
  },
  {
    id: "2",
    name: "Beta Finance",
    slug: null,
    is_active: false,
    extract_content: false,
    senders: [{ id: "s2", email: "beta@money.example.com" }],
    entries_count: 25,
    tags: ["finance"],
    last_received_at: "2026-12-18T10:00:00Z",
  },
  {
    id: "3",
    name: "Gamma Digest",
    slug: null,
    is_active: true,
    extract_content: false,
    senders: [{ id: "s3", email: "gamma@digest.example.com" }],
    entries_count: 5,
    tags: ["tech"],
    last_received_at: "2026-12-15T10:00:00Z",
  },
]

describe("NewsletterList", () => {
  beforeEach(() => {
    jest.clearAllMocks()
  })

  it("renders a list of newsletter cards and forwards isAuthEnabled", () => {
    render(
      <NewsletterList
        newsletters={mockNewsletters}
        onEditNewsletter={() => {}}
        isAuthEnabled={false}
      />
    )

    expect(screen.getByText("Alpha Tech")).toBeInTheDocument()
    expect(screen.getByText("Beta Finance")).toBeInTheDocument()
    expect(screen.getByText("Gamma Digest")).toBeInTheDocument()
    expect(screen.getByTestId("newsletter-card-1")).toHaveAttribute("data-auth-enabled", "false")
    expect(screen.getByTestId("newsletter-card-2")).toHaveAttribute("data-auth-enabled", "false")
  })

  it("renders nothing when the newsletter list is empty", () => {
    const { container } = render(<NewsletterList newsletters={[]} onEditNewsletter={() => {}} />)
    expect(container.firstChild).toBeEmptyDOMElement()
  })

  it("filters by search query across name, sender email, and tags", () => {
    render(
      <NewsletterList
        newsletters={mockNewsletters}
        onEditNewsletter={() => {}}
      />
    )

    const searchInput = screen.getByLabelText("Search newsletters")
    fireEvent.change(searchInput, { target: { value: "money.example" } })
    expect(screen.getByText("Beta Finance")).toBeInTheDocument()
    expect(screen.queryByText("Alpha Tech")).not.toBeInTheDocument()

    fireEvent.change(searchInput, { target: { value: "daily" } })
    expect(screen.getByText("Alpha Tech")).toBeInTheDocument()
    expect(screen.queryByText("Beta Finance")).not.toBeInTheDocument()
  })

  it("filters by active/paused status and clears empty matches", () => {
    render(
      <NewsletterList
        newsletters={mockNewsletters}
        onEditNewsletter={() => {}}
      />
    )

    fireEvent.click(screen.getByRole("button", { name: "Paused" }))
    expect(screen.getByText("Beta Finance")).toBeInTheDocument()
    expect(screen.queryByText("Alpha Tech")).not.toBeInTheDocument()

    fireEvent.change(screen.getByLabelText("Search newsletters"), { target: { value: "nonexistent" } })
    expect(screen.getByText("No newsletters match your current filters.")).toBeInTheDocument()

    fireEvent.click(screen.getByRole("button", { name: "Clear filters" }))
    expect(screen.getByText("Alpha Tech")).toBeInTheDocument()
    expect(screen.getByText("Beta Finance")).toBeInTheDocument()
    expect(screen.getByText("Gamma Digest")).toBeInTheDocument()
  })

  it("filters by tag chip and copies the tag feed URL", async () => {
    render(
      <NewsletterList
        newsletters={mockNewsletters}
        onEditNewsletter={() => {}}
        masterFeedToken="master-xyz"
      />
    )

    expect(screen.queryByRole("button", { name: /Copy Tag Feed URL/i })).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole("button", { name: "tech" }))
    expect(screen.getByText("Alpha Tech")).toBeInTheDocument()
    expect(screen.getByText("Gamma Digest")).toBeInTheDocument()
    expect(screen.queryByText("Beta Finance")).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole("button", { name: /Copy Tag Feed URL/i }))
    await waitFor(() => {
      expect(navigator.clipboard.writeText).toHaveBeenCalledWith(
        expect.stringContaining("/api/feeds/tag/tech?token=master-xyz")
      )
    })
  })

  it("omits token from copied tag feed URL when auth is disabled", async () => {
    render(
      <NewsletterList
        newsletters={mockNewsletters}
        onEditNewsletter={() => {}}
        masterFeedToken="master-xyz"
        isAuthEnabled={false}
      />
    )

    fireEvent.click(screen.getByRole("button", { name: "tech" }))
    fireEvent.click(screen.getByRole("button", { name: /Copy Tag Feed URL/i }))

    await waitFor(() => {
      expect(navigator.clipboard.writeText).toHaveBeenCalledTimes(1)
      const copiedUrl = (navigator.clipboard.writeText as jest.Mock).mock.calls[0][0]
      expect(copiedUrl).toContain("/api/feeds/tag/tech")
      expect(copiedUrl).not.toContain("token=")
    })
  })

  it("switches copied tag feed URL format between Atom, RSS, and JSON", async () => {
    render(
      <NewsletterList
        newsletters={mockNewsletters}
        onEditNewsletter={() => {}}
        masterFeedToken="master-xyz"
      />
    )

    fireEvent.click(screen.getByRole("button", { name: "tech" }))
    const formatSelect = screen.getByLabelText("Tag feed format")
    expect(formatSelect).toHaveValue("atom")

    fireEvent.change(formatSelect, { target: { value: "rss" } })
    fireEvent.click(screen.getByRole("button", { name: /Copy Tag Feed URL/i }))
    await waitFor(() => {
      expect(navigator.clipboard.writeText).toHaveBeenLastCalledWith(
        expect.stringContaining("/api/feeds/tag/tech?token=master-xyz&format=rss")
      )
    })

    fireEvent.change(formatSelect, { target: { value: "json" } })
    fireEvent.click(screen.getByRole("button", { name: /Copy Tag Feed URL/i }))
    await waitFor(() => {
      expect(navigator.clipboard.writeText).toHaveBeenLastCalledWith(
        expect.stringContaining("/api/feeds/tag/tech?token=master-xyz&format=json")
      )
    })
  })

  it("sorts by name, most recent, and most entries", () => {
    render(
      <NewsletterList
        newsletters={mockNewsletters}
        onEditNewsletter={() => {}}
      />
    )

    const getOrder = () =>
      screen.getAllByTestId(/newsletter-card-/).map((el) => el.textContent)

    expect(getOrder()).toEqual(["Alpha Tech", "Beta Finance", "Gamma Digest"])

    const sortSelect = screen.getByLabelText("Sort newsletters")
    fireEvent.change(sortSelect, { target: { value: "recent" } })
    expect(getOrder()).toEqual(["Beta Finance", "Gamma Digest", "Alpha Tech"])

    fireEvent.change(sortSelect, { target: { value: "entries" } })
    expect(getOrder()).toEqual(["Beta Finance", "Alpha Tech", "Gamma Digest"])
  })

  it("filters stale newsletters using the Stale status filter", () => {
    const staleDate = new Date(Date.now() - 45 * 86_400_000).toISOString()
    const recentDate = new Date(Date.now() - 2 * 86_400_000).toISOString()
    const items: Newsletter[] = [
      {
        ...mockNewsletters[0],
        id: "stale-active",
        name: "Stale Active",
        is_active: true,
        last_received_at: staleDate,
      },
      {
        ...mockNewsletters[1],
        id: "stale-paused",
        name: "Stale Paused",
        is_active: false,
        last_received_at: staleDate,
      },
      {
        ...mockNewsletters[2],
        id: "fresh-active",
        name: "Fresh Active",
        is_active: true,
        last_received_at: recentDate,
      },
      {
        ...mockNewsletters[0],
        id: "never-received",
        name: "Never Received",
        is_active: true,
        last_received_at: null,
      },
    ]

    render(<NewsletterList newsletters={items} onEditNewsletter={() => {}} />)

    const staleBtn = screen.getByRole("button", { name: "Stale" })
    fireEvent.click(staleBtn)
    expect(staleBtn).toHaveAttribute("aria-pressed", "true")
    expect(screen.getByText("Stale Active")).toBeInTheDocument()
    expect(screen.queryByText("Stale Paused")).not.toBeInTheDocument()
    expect(screen.queryByText("Fresh Active")).not.toBeInTheDocument()
    expect(screen.queryByText("Never Received")).not.toBeInTheDocument()
  })

  it("toggles selection mode, selects visible newsletters, and triggers bulk Pause and Resume", async () => {
    const onBulkToggleActive = jest.fn().mockResolvedValue(undefined)
    render(
      <NewsletterList
        newsletters={mockNewsletters}
        onEditNewsletter={() => {}}
        onBulkToggleActive={onBulkToggleActive}
      />
    )

    expect(screen.queryByRole("region", { name: "Bulk actions" })).not.toBeInTheDocument()
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument()

    const selectBtn = screen.getByRole("button", { name: /^Select$/i })
    fireEvent.click(selectBtn)
    expect(selectBtn).toHaveAttribute("aria-pressed", "true")
    expect(screen.getByTestId("bulk-selected-count")).toHaveTextContent("0 selected")
    expect(screen.getByRole("button", { name: /^Pause$/i })).toBeDisabled()
    expect(screen.getByRole("button", { name: /^Resume$/i })).toBeDisabled()

    // Filter to "tech" tag (Alpha Tech and Gamma Digest) and select all visible
    fireEvent.click(screen.getByRole("button", { name: "tech" }))
    fireEvent.click(screen.getByRole("button", { name: /Select all visible/i }))
    expect(screen.getByTestId("bulk-selected-count")).toHaveTextContent("2 selected")
    expect(screen.getByRole("checkbox", { name: "Select Alpha Tech" })).toBeChecked()
    expect(screen.getByRole("checkbox", { name: "Select Gamma Digest" })).toBeChecked()

    fireEvent.click(screen.getByRole("button", { name: /^Pause$/i }))
    await waitFor(() => {
      expect(onBulkToggleActive).toHaveBeenCalledTimes(1)
      expect(onBulkToggleActive).toHaveBeenCalledWith(
        [mockNewsletters[0], mockNewsletters[2]],
        false
      )
      expect(screen.getByTestId("bulk-selected-count")).toHaveTextContent("0 selected")
    })

    // Select single item and Resume
    fireEvent.click(screen.getByRole("checkbox", { name: "Select Alpha Tech" }))
    expect(screen.getByTestId("bulk-selected-count")).toHaveTextContent("1 selected")
    fireEvent.click(screen.getByRole("button", { name: /^Resume$/i }))
    await waitFor(() => {
      expect(onBulkToggleActive).toHaveBeenLastCalledWith([mockNewsletters[0]], true)
    })

    // Clear selection and exit selection mode
    fireEvent.click(screen.getByRole("checkbox", { name: "Select Gamma Digest" }))
    expect(screen.getByTestId("bulk-selected-count")).toHaveTextContent("1 selected")
    fireEvent.click(screen.getByRole("button", { name: /Clear selection/i }))
    expect(screen.getByTestId("bulk-selected-count")).toHaveTextContent("0 selected")

    fireEvent.click(selectBtn)
    expect(screen.queryByRole("region", { name: "Bulk actions" })).not.toBeInTheDocument()
  })

  it("requires inline confirmation before triggering bulk delete", async () => {
    const onBulkDelete = jest.fn().mockResolvedValue(undefined)
    render(
      <NewsletterList
        newsletters={mockNewsletters}
        onEditNewsletter={() => {}}
        onBulkDelete={onBulkDelete}
      />
    )

    fireEvent.click(screen.getByRole("button", { name: /^Select$/i }))
    fireEvent.click(screen.getByRole("checkbox", { name: "Select Alpha Tech" }))
    fireEvent.click(screen.getByRole("checkbox", { name: "Select Beta Finance" }))

    fireEvent.click(screen.getByRole("button", { name: /^Delete$/i }))
    expect(onBulkDelete).not.toHaveBeenCalled()
    expect(screen.getByText("Delete 2 newsletters?")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /^Cancel$/i })).toHaveFocus()

    fireEvent.click(screen.getByRole("button", { name: /^Cancel$/i }))
    expect(onBulkDelete).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole("button", { name: /^Delete$/i }))
    fireEvent.click(screen.getByRole("button", { name: /Confirm Delete/i }))

    await waitFor(() => {
      expect(onBulkDelete).toHaveBeenCalledTimes(1)
      expect(onBulkDelete).toHaveBeenCalledWith([mockNewsletters[0], mockNewsletters[1]])
      expect(screen.getByTestId("bulk-selected-count")).toHaveTextContent("0 selected")
    })
  })
})
