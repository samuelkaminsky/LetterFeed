import React from "react"
import { render, screen, fireEvent, waitFor } from "@testing-library/react"
import "@testing-library/jest-dom"
import { EntrySearchDialog } from "../EntrySearchDialog"
import * as api from "@/lib/api"

jest.mock("@/lib/api", () => ({
  ...jest.requireActual("@/lib/api"),
  searchEntries: jest.fn(),
}))

const mockedApi = api as jest.Mocked<typeof api>

const BLOCKED_CSP =
  "default-src 'none'; img-src data:; style-src 'unsafe-inline';"
const ALLOWED_CSP =
  "default-src 'none'; img-src https: http: data:; style-src 'unsafe-inline';"

const mockNewsletters: api.Newsletter[] = [
  {
    id: "nl-1",
    name: "Tech Weekly",
    slug: "tech-weekly",
    is_active: true,
    extract_content: true,
    senders: [{ id: "s-1", email: "news@tech.example.com" }],
    entries_count: 10,
  },
  {
    id: "nl-2",
    name: "Design Dispatch",
    slug: "design-dispatch",
    is_active: true,
    extract_content: false,
    senders: [{ id: "s-2", email: "hi@design.example.com" }],
    entries_count: 4,
  },
]

const mockHits: api.EntrySearchResult[] = [
  {
    id: "hit-1",
    newsletter_id: "nl-1",
    newsletter_name: "Tech Weekly",
    subject: "AI Compilers Deep Dive",
    snippet: "...exploring AI compilers and IR lowering...",
    body: '<article><p>AI compilers article</p><img src="https://cdn.example.com/chart.png" /></article>',
    received_at: "2026-12-20T12:00:00Z",
    url: "https://tech.example.com/ai-compilers",
  },
  {
    id: "hit-2",
    newsletter_id: "nl-2",
    newsletter_name: "Design Dispatch",
    subject: "Typography Systems",
    snippet: "...variable fonts and optical sizing...",
    body: "<p>Typography notes without remote images</p>",
    received_at: "2026-12-19T09:00:00Z",
    url: "javascript:alert(1)",
  },
]

describe("EntrySearchDialog", () => {
  beforeEach(() => {
    jest.clearAllMocks()
  })

  it("searches entries, renders hits with snippets and sandboxed preview, blocks remote images by default, and filters safe links", async () => {
    mockedApi.searchEntries.mockResolvedValueOnce({
      query: "compilers",
      total: 2,
      limit: 20,
      offset: 0,
      results: mockHits,
    })

    render(
      <EntrySearchDialog
        isOpen={true}
        onOpenChange={jest.fn()}
        newsletters={mockNewsletters}
      />
    )

    const input = screen.getByLabelText("Search entries")
    fireEvent.change(input, { target: { value: "  compilers  " } })
    fireEvent.submit(input.closest("form")!)

    await waitFor(() => {
      expect(mockedApi.searchEntries).toHaveBeenCalledWith("compilers", {
        newsletterId: undefined,
        limit: 20,
        offset: 0,
      })
      expect(screen.getByRole("status")).toHaveTextContent(
        'Showing 2 of 2 matches for "compilers"'
      )
    })

    expect(screen.getByText("...exploring AI compilers and IR lowering...")).toBeInTheDocument()
    const openOriginal = screen.getByRole("link", { name: /Open original/i })
    expect(openOriginal).toHaveAttribute("href", "https://tech.example.com/ai-compilers")
    expect(openOriginal).toHaveAttribute("target", "_blank")
    expect(openOriginal).toHaveAttribute("rel", "noopener noreferrer")

    const iframe = screen.getByTitle("Preview of AI Compilers Deep Dive")
    expect(iframe).toHaveAttribute("sandbox", "")
    expect(iframe.getAttribute("srcdoc")).toContain(BLOCKED_CSP)
    expect(iframe.getAttribute("srcdoc")).toContain("AI compilers article")

    // Toggle remote images on
    const loadImgBtn = screen.getByRole("button", { name: /Load Remote Images/i })
    expect(loadImgBtn).toHaveAttribute("aria-pressed", "false")
    fireEvent.click(loadImgBtn)
    expect(screen.getByRole("button", { name: /Hide Remote Images/i })).toHaveAttribute(
      "aria-pressed",
      "true"
    )
    expect(iframe.getAttribute("srcdoc")).toContain(ALLOWED_CSP)

    // Switch to second hit -> resets remote images toggle and omits unsafe javascript: URL
    fireEvent.click(screen.getByRole("button", { name: /Typography Systems/i }))
    expect(screen.queryByRole("link", { name: /Open original/i })).not.toBeInTheDocument()
    expect(
      screen.queryByRole("button", { name: /Load Remote Images|Hide Remote Images/i })
    ).not.toBeInTheDocument()
    const secondIframe = screen.getByTitle("Preview of Typography Systems")
    expect(secondIframe.getAttribute("srcdoc")).toContain(BLOCKED_CSP)
    expect(secondIframe.getAttribute("srcdoc")).toContain("Typography notes without remote images")
  })

  it("filters by newsletter and paginates with Load More when results.length < total", async () => {
    mockedApi.searchEntries
      .mockResolvedValueOnce({
        query: "rust",
        total: 2,
        limit: 20,
        offset: 0,
        results: [mockHits[0]],
      })
      .mockResolvedValueOnce({
        query: "rust",
        total: 2,
        limit: 20,
        offset: 1,
        results: [mockHits[1]],
      })

    render(
      <EntrySearchDialog
        isOpen={true}
        onOpenChange={jest.fn()}
        newsletters={mockNewsletters}
      />
    )

    fireEvent.change(screen.getByLabelText("Filter by newsletter"), {
      target: { value: "nl-1" },
    })
    fireEvent.change(screen.getByLabelText("Search entries"), {
      target: { value: "rust" },
    })
    fireEvent.click(screen.getByRole("button", { name: /^Search$/i }))

    await waitFor(() => {
      expect(mockedApi.searchEntries).toHaveBeenCalledWith("rust", {
        newsletterId: "nl-1",
        limit: 20,
        offset: 0,
      })
      expect(screen.getByRole("button", { name: /Load More/i })).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole("button", { name: /Load More/i }))

    await waitFor(() => {
      expect(mockedApi.searchEntries).toHaveBeenLastCalledWith("rust", {
        newsletterId: "nl-1",
        limit: 20,
        offset: 1,
      })
      expect(screen.getByRole("status")).toHaveTextContent(
        'Showing 2 of 2 matches for "rust"'
      )
    })
    expect(screen.queryByRole("button", { name: /Load More/i })).not.toBeInTheDocument()
  })

  it("shows empty state and error alert cleanly", async () => {
    const consoleError = jest.spyOn(console, "error").mockImplementation(() => {})
    mockedApi.searchEntries
      .mockResolvedValueOnce({
        query: "nothing",
        total: 0,
        limit: 20,
        offset: 0,
        results: [],
      })
      .mockRejectedValueOnce(new Error("Search index unavailable"))

    try {
      render(
        <EntrySearchDialog
          isOpen={true}
          onOpenChange={jest.fn()}
          newsletters={mockNewsletters}
        />
      )

      fireEvent.change(screen.getByLabelText("Search entries"), {
        target: { value: "nothing" },
      })
      fireEvent.click(screen.getByRole("button", { name: /^Search$/i }))

      await waitFor(() => {
        expect(screen.getByText('No matches found for "nothing".')).toBeInTheDocument()
      })

      fireEvent.change(screen.getByLabelText("Search entries"), {
        target: { value: "broken" },
      })
      fireEvent.click(screen.getByRole("button", { name: /^Search$/i }))

      await waitFor(() => {
        expect(screen.getByRole("alert")).toHaveTextContent("Search index unavailable")
      })
    } finally {
      consoleError.mockRestore()
    }
  })

  it("resets loading state on close/reopen mid-search and ignores stale in-flight response", async () => {
    let resolveStaleSearch!: (value: api.EntrySearchResponse) => void
    mockedApi.searchEntries.mockImplementationOnce(
      () =>
        new Promise<api.EntrySearchResponse>((resolve) => {
          resolveStaleSearch = resolve
        })
    )

    const { rerender } = render(
      <EntrySearchDialog
        isOpen={true}
        onOpenChange={jest.fn()}
        newsletters={mockNewsletters}
      />
    )

    fireEvent.change(screen.getByLabelText("Search entries"), {
      target: { value: "slow query" },
    })
    fireEvent.click(screen.getByRole("button", { name: /^Search$/i }))
    expect(screen.getByText("Searching entries...")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /Searching\.\.\./i })).toBeDisabled()

    // Close dialog while request is still in flight, then reopen
    rerender(
      <EntrySearchDialog
        isOpen={false}
        onOpenChange={jest.fn()}
        newsletters={mockNewsletters}
      />
    )
    rerender(
      <EntrySearchDialog
        isOpen={true}
        onOpenChange={jest.fn()}
        newsletters={mockNewsletters}
      />
    )

    expect(screen.queryByText("Searching entries...")).not.toBeInTheDocument()
    expect(screen.getByRole("button", { name: /^Search$/i })).toBeEnabled()
    expect(screen.getByLabelText("Filter by newsletter")).toBeEnabled()

    // Late resolution of the cancelled request must not inject stale results
    resolveStaleSearch({
      query: "slow query",
      total: 1,
      limit: 20,
      offset: 0,
      results: [mockHits[0]],
    })
    await Promise.resolve()
    await Promise.resolve()

    expect(screen.queryByText("AI Compilers Deep Dive")).not.toBeInTheDocument()
  })
})
