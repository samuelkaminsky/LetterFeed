import React from "react"
import { render, screen, fireEvent, waitFor } from "@testing-library/react"
import "@testing-library/jest-dom"
import { EntriesDialog } from "../EntriesDialog"
import * as api from "@/lib/api"
import { toast } from "sonner"

jest.mock("@/lib/api", () => ({
  ...jest.requireActual("@/lib/api"),
  getNewsletterEntries: jest.fn(),
  deleteNewsletterEntry: jest.fn(),
  previewExtractHtml: jest.fn(),
  reextractNewsletterEntries: jest.fn(),
}))

jest.mock("sonner", () => ({
  toast: {
    success: jest.fn(),
    error: jest.fn(),
  },
}))

const mockedApi = api as jest.Mocked<typeof api>
const mockedToast = toast as jest.Mocked<typeof toast>

const mockNewsletter: api.Newsletter = {
  id: "nl-1",
  name: "Tech Weekly",
  slug: "tech-weekly",
  is_active: true,
  extract_content: true,
  senders: [{ id: "s-1", email: "news@tech.example.com" }],
  entries_count: 2,
}

const mockEntries: api.Entry[] = [
  {
    id: "e-1",
    newsletter_id: "nl-1",
    subject: "Issue #42: AI Compilers",
    body: "<html><body><nav>Menu</nav><article><p>Main content</p></article></body></html>",
    message_id: "<msg-1@tech.example.com>",
    received_at: "2026-12-18T12:00:00Z",
  },
  {
    id: "e-2",
    newsletter_id: "nl-1",
    subject: "Issue #41: Rust 2027",
    body: "<p>Second issue body</p>",
    message_id: "<msg-2@tech.example.com>",
    received_at: "2026-12-11T12:00:00Z",
  },
]

const BLOCKED_CSP =
  "default-src 'none'; img-src data:; style-src 'unsafe-inline';"
const ALLOWED_CSP =
  "default-src 'none'; img-src https: http: data:; style-src 'unsafe-inline';"

describe("EntriesDialog", () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockedApi.getNewsletterEntries.mockResolvedValue(mockEntries)
  })

  it("loads entries and renders selected entry inside a strictly sandboxed iframe with remote images blocked by default", async () => {
    render(
      <EntriesDialog
        newsletter={mockNewsletter}
        isOpen={true}
        onOpenChange={jest.fn()}
      />
    )

    await waitFor(() => {
      expect(mockedApi.getNewsletterEntries).toHaveBeenCalledWith("nl-1", 0, 20)
      expect(screen.getAllByText("Issue #42: AI Compilers").length).toBeGreaterThanOrEqual(1)
    })

    const iframe = screen.getByTitle("Preview of Issue #42: AI Compilers")
    expect(iframe).toHaveAttribute("sandbox", "")
    const srcdoc = iframe.getAttribute("srcdoc") ?? ""
    expect(srcdoc).toContain(`http-equiv="Content-Security-Policy" content="${BLOCKED_CSP}"`)
    expect(srcdoc).toContain(mockEntries[0].body)
    expect(screen.getByTestId("preview-mode-badge")).toHaveTextContent("Original HTML")
    expect(
      screen.queryByRole("button", { name: /Load Remote Images/i })
    ).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole("button", { name: /Issue #41: Rust 2027/i }))
    const secondSrcdoc =
      screen.getByTitle("Preview of Issue #41: Rust 2027").getAttribute("srcdoc") ?? ""
    expect(secondSrcdoc).toContain(BLOCKED_CSP)
    expect(secondSrcdoc).toContain("<p>Second issue body</p>")
  })

  it("blocks remote images by default, toggles CSP via Load/Hide Remote Images, and resets on entry or newsletter switch", async () => {
    const entriesWithImages: api.Entry[] = [
      {
        ...mockEntries[0],
        body: '<p>Hello <img src="https://tracker.example.com/pixel.gif" /><img src="data:image/png;base64,AAA" /></p>',
      },
      {
        ...mockEntries[1],
        body: '<p>Second <img src="http://cdn.example.com/banner.jpg" /></p>',
      },
    ]
    const inlineOnlyEntries: api.Entry[] = [
      {
        id: "e-inline",
        newsletter_id: "nl-2",
        subject: "Inline Only",
        body: '<p><img src="data:image/png;base64,BBB" /></p>',
        message_id: "<msg-inline@example.com>",
        received_at: "2026-12-19T12:00:00Z",
      },
    ]
    mockedApi.getNewsletterEntries
      .mockResolvedValueOnce(entriesWithImages)
      .mockResolvedValueOnce(inlineOnlyEntries)

    const { rerender } = render(
      <EntriesDialog
        newsletter={mockNewsletter}
        isOpen={true}
        onOpenChange={jest.fn()}
      />
    )

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Load Remote Images/i })).toBeInTheDocument()
    })

    const iframe = screen.getByTitle("Preview of Issue #42: AI Compilers")
    expect(iframe.getAttribute("srcdoc")).toContain(BLOCKED_CSP)

    // Enable remote images
    const loadBtn = screen.getByRole("button", { name: /Load Remote Images/i })
    expect(loadBtn).toHaveAttribute("aria-pressed", "false")
    fireEvent.click(loadBtn)

    const hideBtn = screen.getByRole("button", { name: /Hide Remote Images/i })
    expect(hideBtn).toHaveAttribute("aria-pressed", "true")
    expect(iframe.getAttribute("srcdoc")).toContain(ALLOWED_CSP)

    // Switching entries resets loadRemoteImages back to false
    fireEvent.click(screen.getByRole("button", { name: /Issue #41: Rust 2027/i }))
    expect(screen.getByRole("button", { name: /Load Remote Images/i })).toHaveAttribute(
      "aria-pressed",
      "false"
    )
    expect(
      screen.getByTitle("Preview of Issue #41: Rust 2027").getAttribute("srcdoc")
    ).toContain(BLOCKED_CSP)

    // Enable again, then switch newsletter -> resets to false and hides toggle when only data: images exist
    fireEvent.click(screen.getByRole("button", { name: /Load Remote Images/i }))
    expect(screen.getByRole("button", { name: /Hide Remote Images/i })).toBeInTheDocument()

    rerender(
      <EntriesDialog
        newsletter={{ ...mockNewsletter, id: "nl-2", name: "Inline Newsletter" }}
        isOpen={true}
        onOpenChange={jest.fn()}
      />
    )

    await waitFor(() => {
      expect(screen.getByTitle("Preview of Inline Only")).toBeInTheDocument()
    })
    expect(screen.getByTitle("Preview of Inline Only").getAttribute("srcdoc")).toContain(
      BLOCKED_CSP
    )
    expect(
      screen.queryByRole("button", { name: /Load Remote Images|Hide Remote Images/i })
    ).not.toBeInTheDocument()
  })

  it("calls previewExtractHtml and toggles between extracted and raw sanitized previews", async () => {
    mockedApi.previewExtractHtml.mockResolvedValueOnce({
      raw_sanitized: "<div>Raw sanitized body</div>",
      extracted: "<article>Clean extracted body</article>",
    })

    render(
      <EntriesDialog
        newsletter={mockNewsletter}
        isOpen={true}
        onOpenChange={jest.fn()}
      />
    )

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Test Readability Extraction/i })).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole("button", { name: /Test Readability Extraction/i }))

    await waitFor(() => {
      expect(mockedApi.previewExtractHtml).toHaveBeenCalledWith(mockEntries[0].body)
      expect(screen.getByTestId("preview-mode-badge")).toHaveTextContent("Extracted (Readability)")
    })

    const iframe = screen.getByTitle("Preview of Issue #42: AI Compilers")
    expect(iframe).toHaveAttribute("sandbox", "")
    expect(iframe.getAttribute("srcdoc")).toContain("<article>Clean extracted body</article>")

    fireEvent.click(screen.getByRole("button", { name: "Raw Sanitized" }))
    expect(screen.getByTestId("preview-mode-badge")).toHaveTextContent("Raw (Sanitized)")
    expect(iframe.getAttribute("srcdoc")).toContain("<div>Raw sanitized body</div>")

    fireEvent.click(screen.getByRole("button", { name: "Extracted" }))
    expect(screen.getByTestId("preview-mode-badge")).toHaveTextContent("Extracted (Readability)")
    expect(iframe.getAttribute("srcdoc")).toContain("<article>Clean extracted body</article>")
  })

  it("initializes header and footer cutoffs from newsletter and re-runs preview when either changes", async () => {
    const newsletterWithCutoff: api.Newsletter = {
      ...mockNewsletter,
      strip_before_text: "View in browser",
      strip_after_text: "Forwarded this email?",
    }
    mockedApi.previewExtractHtml
      .mockResolvedValueOnce({
        raw_sanitized: "<div>Raw with initial cutoffs</div>",
        extracted: "<article>Extracted with initial cutoffs</article>",
      })
      .mockResolvedValueOnce({
        raw_sanitized: "<div>Raw with custom cutoffs</div>",
        extracted: "<article>Extracted with custom cutoffs</article>",
      })
      .mockResolvedValueOnce({
        raw_sanitized: "<div>Raw with no cutoff</div>",
        extracted: "<article>Extracted with no cutoff</article>",
      })

    render(
      <EntriesDialog
        newsletter={newsletterWithCutoff}
        isOpen={true}
        onOpenChange={jest.fn()}
      />
    )

    await waitFor(() => {
      expect(screen.getByLabelText("Test header cutoff")).toHaveValue("View in browser")
      expect(screen.getByLabelText("Test footer cutoff")).toHaveValue("Forwarded this email?")
    })

    fireEvent.click(screen.getByRole("button", { name: /Test Readability Extraction/i }))
    await waitFor(() => {
      expect(mockedApi.previewExtractHtml).toHaveBeenLastCalledWith(
        mockEntries[0].body,
        {
          stripBeforeText: "View in browser",
          stripAfterText: "Forwarded this email?",
        }
      )
      expect(
        screen.getByTitle("Preview of Issue #42: AI Compilers").getAttribute("srcdoc")
      ).toContain("<article>Extracted with initial cutoffs</article>")
    })

    // Switch to Raw Sanitized, then change both cutoffs -> button becomes Apply Preview and re-fetches
    fireEvent.click(screen.getByRole("button", { name: "Raw Sanitized" }))
    fireEvent.change(screen.getByLabelText("Test header cutoff"), {
      target: { value: "  Read online  " },
    })
    fireEvent.change(screen.getByLabelText("Test footer cutoff"), {
      target: { value: "  Unsubscribe here  " },
    })

    const applyBtn = screen.getByRole("button", { name: /Apply Preview/i })
    fireEvent.click(applyBtn)
    await waitFor(() => {
      expect(mockedApi.previewExtractHtml).toHaveBeenLastCalledWith(
        mockEntries[0].body,
        {
          stripBeforeText: "Read online",
          stripAfterText: "Unsubscribe here",
        }
      )
      expect(
        screen.getByTitle("Preview of Issue #42: AI Compilers").getAttribute("srcdoc")
      ).toContain("<div>Raw with custom cutoffs</div>")
    })

    // Clearing both cutoffs re-runs preview without options argument
    fireEvent.change(screen.getByLabelText("Test header cutoff"), {
      target: { value: "" },
    })
    fireEvent.change(screen.getByLabelText("Test footer cutoff"), {
      target: { value: "" },
    })
    fireEvent.click(screen.getByRole("button", { name: /Apply Preview/i }))
    await waitFor(() => {
      expect(mockedApi.previewExtractHtml).toHaveBeenLastCalledWith(mockEntries[0].body)
      expect(
        screen.getByTitle("Preview of Issue #42: AI Compilers").getAttribute("srcdoc")
      ).toContain("<div>Raw with no cutoff</div>")
    })
  })

  it("requires inline confirmation before deleting an entry and notifies parent", async () => {
    const onEntryDeleted = jest.fn()
    mockedApi.deleteNewsletterEntry.mockResolvedValueOnce({ deleted: true, id: "e-1" })

    render(
      <EntriesDialog
        newsletter={mockNewsletter}
        isOpen={true}
        onOpenChange={jest.fn()}
        onEntryDeleted={onEntryDeleted}
      />
    )

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Delete Entry/i })).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole("button", { name: /Delete Entry/i }))
    expect(mockedApi.deleteNewsletterEntry).not.toHaveBeenCalled()
    expect(screen.getByText("Delete entry?")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /^Cancel$/i })).toHaveFocus()

    fireEvent.click(screen.getByRole("button", { name: /^Cancel$/i }))
    expect(mockedApi.deleteNewsletterEntry).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole("button", { name: /Delete Entry/i }))
    fireEvent.click(screen.getByRole("button", { name: /Confirm Delete/i }))

    await waitFor(() => {
      expect(mockedApi.deleteNewsletterEntry).toHaveBeenCalledWith("nl-1", "e-1")
      expect(onEntryDeleted).toHaveBeenCalledTimes(1)
      expect(mockedToast.success).toHaveBeenCalledWith("Entry deleted.")
    })

    expect(screen.queryByTitle("Preview of Issue #42: AI Compilers")).not.toBeInTheDocument()
    expect(screen.getByTitle("Preview of Issue #41: Rust 2027")).toBeInTheDocument()
  })

  it("ignores stale previewExtractHtml response after switching newsletters", async () => {
    let resolveStaleExtract!: (value: api.PreviewExtractResponse) => void
    mockedApi.previewExtractHtml.mockImplementationOnce(
      () =>
        new Promise<api.PreviewExtractResponse>((resolve) => {
          resolveStaleExtract = resolve
        })
    )

    const secondNewsletter: api.Newsletter = {
      ...mockNewsletter,
      id: "nl-2",
      name: "Systems Monthly",
      slug: "systems-monthly",
    }
    const secondEntries: api.Entry[] = [
      {
        id: "e-1",
        newsletter_id: "nl-2",
        subject: "Issue #1: Memory Allocators",
        body: "<p>Second newsletter original body</p>",
        message_id: "<msg-1@systems.example.com>",
        received_at: "2026-12-19T12:00:00Z",
      },
    ]

    mockedApi.getNewsletterEntries
      .mockResolvedValueOnce(mockEntries)
      .mockResolvedValueOnce(secondEntries)

    const { rerender } = render(
      <EntriesDialog
        newsletter={mockNewsletter}
        isOpen={true}
        onOpenChange={jest.fn()}
      />
    )

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Test Readability Extraction/i })).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole("button", { name: /Test Readability Extraction/i }))
    expect(mockedApi.previewExtractHtml).toHaveBeenCalledTimes(1)

    rerender(
      <EntriesDialog
        newsletter={secondNewsletter}
        isOpen={true}
        onOpenChange={jest.fn()}
      />
    )

    await waitFor(() => {
      expect(
        screen.getByTitle("Preview of Issue #1: Memory Allocators").getAttribute("srcdoc")
      ).toContain("<p>Second newsletter original body</p>")
    })

    resolveStaleExtract({
      raw_sanitized: "<div>STALE RAW</div>",
      extracted: "<article>STALE EXTRACTED</article>",
    })

    // Flush microtasks and confirm the stale preview did not overwrite the new newsletter entry
    await waitFor(() => {
      expect(screen.getByTestId("preview-mode-badge")).toHaveTextContent("Original HTML")
      expect(
        screen.getByTitle("Preview of Issue #1: Memory Allocators").getAttribute("srcdoc")
      ).toContain("<p>Second newsletter original body</p>")
    })
  })

  it("does not toast stale previewExtractHtml error after closing dialog", async () => {
    let rejectStaleExtract!: (reason?: unknown) => void
    mockedApi.previewExtractHtml.mockImplementationOnce(
      () =>
        new Promise<api.PreviewExtractResponse>((_, reject) => {
          rejectStaleExtract = reject
        })
    )

    const { rerender } = render(
      <EntriesDialog
        newsletter={mockNewsletter}
        isOpen={true}
        onOpenChange={jest.fn()}
      />
    )

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Test Readability Extraction/i })).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole("button", { name: /Test Readability Extraction/i }))

    rerender(
      <EntriesDialog
        newsletter={mockNewsletter}
        isOpen={false}
        onOpenChange={jest.fn()}
      />
    )

    rejectStaleExtract(new Error("Late failure"))
    await Promise.resolve()
    await Promise.resolve()

    expect(mockedToast.error).not.toHaveBeenCalled()
  })

  it("cancels pending extraction state and preserves previewMode when switching entries within the same newsletter", async () => {
    let resolveEntryA!: (value: api.PreviewExtractResponse) => void
    mockedApi.previewExtractHtml
      .mockResolvedValueOnce({
        raw_sanitized: "<div>Entry B raw</div>",
        extracted: "<article>Entry B extracted</article>",
      })
      .mockImplementationOnce(
        () =>
          new Promise<api.PreviewExtractResponse>((resolve) => {
            resolveEntryA = resolve
          })
      )

    render(
      <EntriesDialog
        newsletter={mockNewsletter}
        isOpen={true}
        onOpenChange={jest.fn()}
      />
    )

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Issue #41: Rust 2027/i })).toBeInTheDocument()
    })

    // Cache Entry B's preview and switch it to Raw Sanitized mode
    fireEvent.click(screen.getByRole("button", { name: /Issue #41: Rust 2027/i }))
    fireEvent.click(screen.getByRole("button", { name: /Test Readability Extraction/i }))
    await waitFor(() => {
      expect(screen.getByTestId("preview-mode-badge")).toHaveTextContent("Extracted (Readability)")
    })
    fireEvent.click(screen.getByRole("button", { name: "Raw Sanitized" }))
    expect(screen.getByTestId("preview-mode-badge")).toHaveTextContent("Raw (Sanitized)")

    // Switch to Entry A and start a slow extraction
    fireEvent.click(screen.getByRole("button", { name: /Issue #42: AI Compilers/i }))
    fireEvent.click(screen.getByRole("button", { name: /Test Readability Extraction/i }))
    expect(screen.getByRole("button", { name: /Test Readability Extraction/i })).toBeDisabled()

    // Switch back to Entry B while Entry A's request is still pending
    fireEvent.click(screen.getByRole("button", { name: /Issue #41: Rust 2027/i }))
    const toggleBtn = screen.getByRole("button", { name: /Show Extracted/i })
    expect(toggleBtn).toBeEnabled()
    expect(screen.getByTestId("preview-mode-badge")).toHaveTextContent("Raw (Sanitized)")
    expect(
      screen.getByTitle("Preview of Issue #41: Rust 2027").getAttribute("srcdoc")
    ).toContain("<div>Entry B raw</div>")

    // Late resolution of Entry A must not flip Entry B out of Raw (Sanitized)
    resolveEntryA({
      raw_sanitized: "<div>Entry A stale raw</div>",
      extracted: "<article>Entry A stale extracted</article>",
    })

    await waitFor(() => {
      expect(screen.getByTestId("preview-mode-badge")).toHaveTextContent("Raw (Sanitized)")
      expect(
        screen.getByTitle("Preview of Issue #41: Rust 2027").getAttribute("srcdoc")
      ).toContain("<div>Entry B raw</div>")
      expect(screen.getByRole("button", { name: /Show Extracted/i })).toBeEnabled()
    })
  })

  it("shows Open original link only for http/https canonical URLs", async () => {
    mockedApi.getNewsletterEntries.mockResolvedValueOnce([
      { ...mockEntries[0], url: "https://tech.example.com/issues/42" },
      { ...mockEntries[1], url: "javascript:alert(1)" },
    ])

    render(
      <EntriesDialog
        newsletter={mockNewsletter}
        isOpen={true}
        onOpenChange={jest.fn()}
      />
    )

    await waitFor(() => {
      expect(screen.getByRole("link", { name: /Open original/i })).toHaveAttribute(
        "href",
        "https://tech.example.com/issues/42"
      )
    })
    const link = screen.getByRole("link", { name: /Open original/i })
    expect(link).toHaveAttribute("target", "_blank")
    expect(link).toHaveAttribute("rel", "noopener noreferrer")

    fireEvent.click(screen.getByRole("button", { name: /Issue #41: Rust 2027/i }))
    expect(screen.queryByRole("link", { name: /Open original/i })).not.toBeInTheDocument()
  })

  it("requires confirmation before re-extracting all entries, reloads entries, and notifies parent", async () => {
    const onEntryDeleted = jest.fn()
    mockedApi.reextractNewsletterEntries.mockResolvedValueOnce({
      processed: 2,
      updated: 2,
      failed: 0,
    })
    mockedApi.getNewsletterEntries
      .mockResolvedValueOnce(mockEntries)
      .mockResolvedValueOnce([
        { ...mockEntries[0], body: "<article>Re-extracted issue 42</article>" },
        { ...mockEntries[1], body: "<article>Re-extracted issue 41</article>" },
      ])

    render(
      <EntriesDialog
        newsletter={mockNewsletter}
        isOpen={true}
        onOpenChange={jest.fn()}
        onEntryDeleted={onEntryDeleted}
      />
    )

    await waitFor(() => {
      expect(
        screen.getByRole("button", { name: /Apply Extraction to All Entries/i })
      ).toBeInTheDocument()
    })

    fireEvent.click(
      screen.getByRole("button", { name: /Apply Extraction to All Entries/i })
    )
    expect(mockedApi.reextractNewsletterEntries).not.toHaveBeenCalled()
    expect(screen.getByText("Re-extract all entries?")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /^Cancel$/i })).toHaveFocus()

    fireEvent.click(screen.getByRole("button", { name: /^Cancel$/i }))
    expect(mockedApi.reextractNewsletterEntries).not.toHaveBeenCalled()

    fireEvent.click(
      screen.getByRole("button", { name: /Apply Extraction to All Entries/i })
    )
    fireEvent.click(screen.getByRole("button", { name: /Confirm Re-extract/i }))

    await waitFor(() => {
      expect(mockedApi.reextractNewsletterEntries).toHaveBeenCalledWith("nl-1")
      expect(mockedToast.success).toHaveBeenCalledWith(
        "Re-extracted 2 of 2 entries."
      )
      expect(onEntryDeleted).toHaveBeenCalledTimes(1)
      expect(mockedApi.getNewsletterEntries).toHaveBeenCalledTimes(2)
      expect(
        screen.getByTitle("Preview of Issue #42: AI Compilers").getAttribute("srcdoc")
      ).toContain("<article>Re-extracted issue 42</article>")
    })
  })

  it("reports partial failures via error toast when re-extracting entries", async () => {
    mockedApi.reextractNewsletterEntries.mockResolvedValueOnce({
      processed: 5,
      updated: 3,
      failed: 2,
    })

    render(
      <EntriesDialog
        newsletter={mockNewsletter}
        isOpen={true}
        onOpenChange={jest.fn()}
      />
    )

    await waitFor(() => {
      expect(
        screen.getByRole("button", { name: /Apply Extraction to All Entries/i })
      ).toBeInTheDocument()
    })

    fireEvent.click(
      screen.getByRole("button", { name: /Apply Extraction to All Entries/i })
    )
    fireEvent.click(screen.getByRole("button", { name: /Confirm Re-extract/i }))

    await waitFor(() => {
      expect(mockedToast.error).toHaveBeenCalledWith(
        "Re-extracted 3 of 5 entries, 2 failed."
      )
    })
  })
})
