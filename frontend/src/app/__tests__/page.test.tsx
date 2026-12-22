import React from "react"
import { render, screen, fireEvent, waitFor } from "@testing-library/react"
import "@testing-library/jest-dom"
import HomePage from "@/app/page"
import * as api from "@/lib/api"
import { useAuth } from "@/hooks/useAuth"
import { toast } from "sonner"

jest.mock("@/lib/api", () => ({
  ...jest.requireActual("@/lib/api"),
  getNewsletters: jest.fn(),
  getSettings: jest.fn(),
  getImapFolders: jest.fn(),
  getSyncStatus: jest.fn(),
  updateNewsletter: jest.fn(),
  deleteNewsletter: jest.fn(),
  processEmails: jest.fn(),
  discoverInboxSenders: jest.fn(),
  backfillNewsletter: jest.fn(),
  reprocessNewsletter: jest.fn(),
  startAsyncBackfill: jest.fn(),
  startAsyncReprocess: jest.fn(),
  getNewsletterJob: jest.fn(),
  searchEntries: jest.fn(),
}))

jest.mock("@/hooks/useAuth")
jest.mock("next/navigation", () => ({
  useRouter: () => ({
    push: jest.fn(),
  }),
}))
jest.mock("sonner", () => ({
  toast: {
    success: jest.fn(),
    error: jest.fn(),
  },
}))

const mockedApi = api as jest.Mocked<typeof api>
const mockedUseAuth = useAuth as jest.Mock
const mockedToast = toast as jest.Mocked<typeof toast>

function makeJobStatus(
  overrides: Partial<api.NewsletterJobStatus> & Pick<api.NewsletterJobStatus, "kind" | "status">
): api.NewsletterJobStatus {
  return {
    job_id: "job-1",
    newsletter_id: "nl-1",
    checked: 0,
    updated: 0,
    ingested: 0,
    skipped_existing: 0,
    folders_scanned: [],
    current_folder: null,
    error: null,
    started_at: "2026-12-22T15:00:00Z",
    finished_at: overrides.status === "running" ? null : "2026-12-22T15:00:05Z",
    ...overrides,
  }
}

const mockSettings: api.Settings = {
  id: 1,
  imap_server: "imap.example.com",
  imap_username: "user@example.com",
  search_folder: "INBOX",
  move_to_folder: null,
  mark_as_read: false,
  email_check_interval: 15,
  auto_add_new_senders: false,
  locked_fields: [],
  master_feed_token: "master-123",
}

const mockSyncStatus: api.SyncStatus = {
  is_running: false,
  last_run_at: "2026-12-18T14:00:00Z",
  last_success_at: "2026-12-18T14:00:00Z",
  last_status: "success",
  last_error: null,
  last_emails_processed: 5,
  next_run_at: null,
}

const mockNewsletters: api.Newsletter[] = [
  {
    id: "nl-1",
    name: "Weekly Digest",
    slug: "weekly-digest",
    is_active: true,
    extract_content: false,
    senders: [{ id: "s-1", email: "digest@example.com" }],
    entries_count: 3,
  },
]

describe("Dashboard Page", () => {
  beforeEach(() => {
    jest.clearAllMocks()
    mockedUseAuth.mockReturnValue({
      isAuthenticated: true,
      isAuthEnabled: false,
      isLoading: false,
      logout: jest.fn(),
      login: jest.fn(),
    })
    mockedApi.getNewsletters.mockResolvedValue(mockNewsletters)
    mockedApi.getSettings.mockResolvedValue(mockSettings)
    mockedApi.getSyncStatus.mockResolvedValue(mockSyncStatus)
    mockedApi.getImapFolders.mockResolvedValue(["INBOX", "Archive"])
    mockedApi.processEmails.mockResolvedValue({ message: "Done" })
  })

  it("renders dashboard with sync status without calling getImapFolders on initial load and passes isAuthEnabled to cards", async () => {
    render(<HomePage />)

    await waitFor(() => {
      expect(screen.getByText("Weekly Digest")).toBeInTheDocument()
    })

    expect(mockedApi.getNewsletters).toHaveBeenCalledTimes(1)
    expect(mockedApi.getSettings).toHaveBeenCalledTimes(1)
    expect(mockedApi.getSyncStatus).toHaveBeenCalledTimes(1)
    expect(mockedApi.getImapFolders).not.toHaveBeenCalled()
    expect(screen.getByText("Sync healthy")).toBeInTheDocument()
    expect(screen.getByText(/\/api\/feeds\/weekly-digest$/)).toBeInTheDocument()
  })

  it("loads IMAP folders lazily when opening a dialog and refreshes newsletters after Process Now", async () => {
    render(<HomePage />)

    await waitFor(() => {
      expect(screen.getByText("Weekly Digest")).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole("button", { name: /Add Newsletter/i }))
    await waitFor(() => {
      expect(mockedApi.getImapFolders).toHaveBeenCalledTimes(1)
    })

    fireEvent.click(screen.getByRole("button", { name: /Cancel/i }))
    fireEvent.click(screen.getByRole("button", { name: /Process Now/i }))

    await waitFor(() => {
      expect(mockedApi.processEmails).toHaveBeenCalledTimes(1)
      expect(mockedApi.getNewsletters).toHaveBeenCalledTimes(2)
    })
  })

  it("opens Discover dialog and prefills Add Newsletter dialog on 1-click Add", async () => {
    mockedApi.discoverInboxSenders.mockResolvedValueOnce({
      folder: "Newsletters",
      scanned_messages: 12,
      candidates: [
        {
          email: "hello@substack.example.com",
          name: "Substack Dispatch",
          count: 3,
          latest_subject: "Latest",
          latest_date: "2026-12-19T12:00:00Z",
          list_id: "dispatch.example.com",
          has_unsubscribe: true,
        },
      ],
    })

    render(<HomePage />)
    await waitFor(() => {
      expect(screen.getByText("Weekly Digest")).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole("button", { name: /Discover/i }))
    await waitFor(() => {
      expect(screen.getByText("Discover Newsletters")).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole("button", { name: /Scan Inbox/i }))
    await waitFor(() => {
      expect(screen.getByText("Substack Dispatch")).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole("button", { name: /^Add$/i }))
    await waitFor(() => {
      expect(screen.getByText("Register New Newsletter")).toBeInTheDocument()
      expect(screen.getByLabelText(/Newsletter Name/i)).toHaveValue("Substack Dispatch")
      expect(screen.getByDisplayValue("hello@substack.example.com")).toBeInTheDocument()
      expect(screen.getByLabelText(/List-ID Filter/i)).toHaveValue("dispatch.example.com")
    })
  })

  it("opens Search Entries dialog from Header and executes search", async () => {
    mockedApi.searchEntries.mockResolvedValueOnce({
      query: "digest",
      total: 1,
      limit: 20,
      offset: 0,
      results: [
        {
          id: "entry-1",
          newsletter_id: "nl-1",
          newsletter_name: "Weekly Digest",
          subject: "Digest #10",
          snippet: "...weekly digest summary...",
          body: "<p>Full digest body</p>",
          received_at: "2026-12-20T12:00:00Z",
          url: null,
        },
      ],
    })

    render(<HomePage />)
    await waitFor(() => {
      expect(screen.getByText("Weekly Digest")).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole("button", { name: /Search Entries/i }))
    const input = await screen.findByLabelText("Search entries")
    fireEvent.change(input, { target: { value: "digest" } })
    fireEvent.click(screen.getByRole("button", { name: /^Search$/i }))

    await waitFor(() => {
      expect(mockedApi.searchEntries).toHaveBeenCalledWith("digest", {
        newsletterId: undefined,
        limit: 20,
        offset: 0,
      })
      expect(screen.getByText("...weekly digest summary...")).toBeInTheDocument()
    })
  })

  it("keeps edit dialog open after async backfill and preserves mark_as_read, keep_in_folder, and strip_before_text on pause/resume", async () => {
    const detailedNewsletter: api.Newsletter = {
      ...mockNewsletters[0],
      mark_as_read: false,
      keep_in_folder: true,
      icon_url: "https://example.com/favicon.ico",
      strip_before_text: "View in browser",
      strip_after_text: "Forwarded this email?",
      subject_strip_prefix: "[Weekly]",
    }
    mockedApi.getNewsletters.mockResolvedValue([detailedNewsletter])
    mockedApi.startAsyncBackfill.mockResolvedValueOnce(
      makeJobStatus({
        job_id: "bf-1",
        kind: "backfill",
        status: "completed",
        checked: 4,
        ingested: 1,
        skipped_existing: 3,
      })
    )
    mockedApi.updateNewsletter.mockResolvedValueOnce({
      ...detailedNewsletter,
      is_active: false,
    })

    render(<HomePage />)
    await waitFor(() => {
      expect(screen.getByText("Weekly Digest")).toBeInTheDocument()
    })

    // Pause preserves mark_as_read, keep_in_folder, icon_url, strip_before_text, strip_after_text, and subject_strip_prefix
    fireEvent.click(screen.getByRole("button", { name: /Pause Newsletter/i }))
    await waitFor(() => {
      expect(mockedApi.updateNewsletter).toHaveBeenCalledWith(
        "nl-1",
        expect.objectContaining({
          is_active: false,
          mark_as_read: false,
          keep_in_folder: true,
          icon_url: "https://example.com/favicon.ico",
          strip_before_text: "View in browser",
          strip_after_text: "Forwarded this email?",
          subject_strip_prefix: "[Weekly]",
        })
      )
    })

    // Edit backfill refreshes dashboard data without closing the edit dialog
    fireEvent.click(screen.getByRole("button", { name: /Edit Newsletter/i }))
    await waitFor(() => {
      expect(screen.getByText("Edit Newsletter")).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole("button", { name: /Backfill Recent Emails/i }))
    await waitFor(() => {
      expect(mockedApi.startAsyncBackfill).toHaveBeenCalledTimes(1)
      expect(mockedApi.getNewsletters).toHaveBeenCalledTimes(3)
    })
    expect(screen.getByText("Edit Newsletter")).toBeInTheDocument()
  })

  it("reprocesses a newsletter from the card button via async job polling and refreshes dashboard data", async () => {
    jest.useFakeTimers()
    mockedApi.startAsyncReprocess.mockResolvedValueOnce(
      makeJobStatus({
        job_id: "card-rp-1",
        kind: "reprocess",
        status: "running",
        current_folder: "INBOX",
        checked: 2,
        updated: 1,
      })
    )
    mockedApi.getNewsletterJob.mockResolvedValueOnce(
      makeJobStatus({
        job_id: "card-rp-1",
        kind: "reprocess",
        status: "completed",
        checked: 7,
        updated: 4,
        ingested: 1,
        folders_scanned: ["INBOX", "Archive"],
      })
    )

    try {
      render(<HomePage />)
      await waitFor(() => {
        expect(screen.getByText("Weekly Digest")).toBeInTheDocument()
      })

      fireEvent.click(screen.getByRole("button", { name: /^Reprocess$/i }))

      await waitFor(() => {
        expect(mockedApi.startAsyncReprocess).toHaveBeenCalledWith("nl-1")
        expect(screen.getByRole("button", { name: /Reprocessing\.\.\./i })).toBeDisabled()
      })

      jest.advanceTimersByTime(1500)

      await waitFor(() => {
        expect(mockedApi.getNewsletterJob).toHaveBeenCalledWith("card-rp-1")
        expect(mockedToast.success).toHaveBeenCalledWith(
          "Reprocessed Weekly Digest: 4 updated, 1 added (checked 7)."
        )
        expect(mockedApi.getNewsletters).toHaveBeenCalledTimes(2)
      })

      // Edit dialog reprocess keeps edit dialog open and refreshes data
      mockedApi.startAsyncReprocess.mockResolvedValueOnce(
        makeJobStatus({
          job_id: "dlg-rp-1",
          kind: "reprocess",
          status: "completed",
          checked: 5,
          updated: 2,
          ingested: 0,
          folders_scanned: ["INBOX"],
        })
      )
      fireEvent.click(screen.getByRole("button", { name: /Edit Newsletter/i }))
      await waitFor(() => {
        expect(screen.getByText("Edit Newsletter")).toBeInTheDocument()
      })

      fireEvent.click(screen.getByRole("button", { name: /Reprocess Feed/i }))
      await waitFor(() => {
        expect(mockedApi.startAsyncReprocess).toHaveBeenLastCalledWith("nl-1", {
          days: 30,
          limit: 25,
        })
        expect(mockedApi.getNewsletters).toHaveBeenCalledTimes(3)
      })
      expect(screen.getByText("Edit Newsletter")).toBeInTheDocument()
    } finally {
      jest.useRealTimers()
    }
  })

  it("bulk pauses newsletters with summary toast and refreshes dashboard data once", async () => {
    const twoNewsletters: api.Newsletter[] = [
      mockNewsletters[0],
      {
        id: "nl-2",
        name: "Daily Briefing",
        slug: "daily-briefing",
        is_active: true,
        extract_content: true,
        senders: [{ id: "s-2", email: "brief@example.com" }],
        entries_count: 5,
      },
    ]
    mockedApi.getNewsletters.mockResolvedValue(twoNewsletters)
    mockedApi.updateNewsletter.mockResolvedValue({ ...twoNewsletters[0], is_active: false })

    render(<HomePage />)
    await waitFor(() => {
      expect(screen.getByText("Weekly Digest")).toBeInTheDocument()
      expect(screen.getByText("Daily Briefing")).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole("button", { name: /^Select$/i }))
    fireEvent.click(screen.getByRole("button", { name: /Select all visible/i }))
    fireEvent.click(screen.getByRole("button", { name: /^Pause$/i }))

    await waitFor(() => {
      expect(mockedApi.updateNewsletter).toHaveBeenCalledTimes(2)
      expect(mockedApi.updateNewsletter).toHaveBeenCalledWith(
        "nl-1",
        expect.objectContaining({ is_active: false }),
        { suppressToast: true }
      )
      expect(mockedToast.success).toHaveBeenCalledWith("Paused 2 newsletters.")
      expect(mockedApi.getNewsletters).toHaveBeenCalledTimes(2)
    })
  })

  it("bulk deletes with inline confirmation, reports partial failures, and refreshes once", async () => {
    const twoNewsletters: api.Newsletter[] = [
      mockNewsletters[0],
      {
        id: "nl-2",
        name: "Daily Briefing",
        slug: "daily-briefing",
        is_active: false,
        extract_content: false,
        senders: [{ id: "s-2", email: "brief@example.com" }],
        entries_count: 1,
      },
    ]
    mockedApi.getNewsletters.mockResolvedValue(twoNewsletters)
    mockedApi.deleteNewsletter
      .mockResolvedValueOnce(undefined)
      .mockRejectedValueOnce(new Error("Delete failed"))

    render(<HomePage />)
    await waitFor(() => {
      expect(screen.getByText("Weekly Digest")).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole("button", { name: /^Select$/i }))
    fireEvent.click(screen.getByRole("button", { name: /Select all visible/i }))
    fireEvent.click(screen.getByRole("button", { name: /^Delete$/i }))
    expect(mockedApi.deleteNewsletter).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole("button", { name: /Confirm Delete/i }))

    await waitFor(() => {
      expect(mockedApi.deleteNewsletter).toHaveBeenCalledTimes(2)
      expect(mockedApi.deleteNewsletter).toHaveBeenCalledWith("nl-1", { suppressToast: true })
      expect(mockedApi.deleteNewsletter).toHaveBeenCalledWith("nl-2", { suppressToast: true })
      expect(mockedToast.error).toHaveBeenCalledWith(
        "Deleted 1 of 2 newsletters; 1 failed."
      )
      expect(mockedApi.getNewsletters).toHaveBeenCalledTimes(2)
    })
  })
})
