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

  it("keeps edit dialog open after backfill and preserves mark_as_read, keep_in_folder, and v4 fields on pause/resume", async () => {
    const detailedNewsletter: api.Newsletter = {
      ...mockNewsletters[0],
      mark_as_read: false,
      keep_in_folder: true,
      icon_url: "https://example.com/favicon.ico",
      strip_after_text: "Forwarded this email?",
      subject_strip_prefix: "[Weekly]",
    }
    mockedApi.getNewsletters.mockResolvedValue([detailedNewsletter])
    mockedApi.backfillNewsletter.mockResolvedValueOnce({
      checked: 4,
      ingested: 1,
      skipped_existing: 3,
    })
    mockedApi.updateNewsletter.mockResolvedValueOnce({
      ...detailedNewsletter,
      is_active: false,
    })

    render(<HomePage />)
    await waitFor(() => {
      expect(screen.getByText("Weekly Digest")).toBeInTheDocument()
    })

    // Pause preserves mark_as_read, keep_in_folder, icon_url, strip_after_text, and subject_strip_prefix
    fireEvent.click(screen.getByRole("button", { name: /Pause Newsletter/i }))
    await waitFor(() => {
      expect(mockedApi.updateNewsletter).toHaveBeenCalledWith(
        "nl-1",
        expect.objectContaining({
          is_active: false,
          mark_as_read: false,
          keep_in_folder: true,
          icon_url: "https://example.com/favicon.ico",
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
      expect(mockedApi.backfillNewsletter).toHaveBeenCalledTimes(1)
      expect(mockedApi.getNewsletters).toHaveBeenCalledTimes(3)
    })
    expect(screen.getByText("Edit Newsletter")).toBeInTheDocument()
  })

  it("reprocesses a newsletter from the card button and refreshes dashboard data", async () => {
    mockedApi.reprocessNewsletter.mockResolvedValueOnce({
      checked: 7,
      updated: 4,
      ingested: 1,
      folders_scanned: ["INBOX", "Archive"],
    })

    render(<HomePage />)
    await waitFor(() => {
      expect(screen.getByText("Weekly Digest")).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole("button", { name: /^Reprocess$/i }))

    await waitFor(() => {
      expect(mockedApi.reprocessNewsletter).toHaveBeenCalledWith("nl-1")
      expect(mockedApi.getNewsletters).toHaveBeenCalledTimes(2)
    })

    // Edit dialog reprocess keeps edit dialog open and refreshes data
    mockedApi.reprocessNewsletter.mockResolvedValueOnce({
      checked: 5,
      updated: 2,
      ingested: 0,
      folders_scanned: ["INBOX"],
    })
    fireEvent.click(screen.getByRole("button", { name: /Edit Newsletter/i }))
    await waitFor(() => {
      expect(screen.getByText("Edit Newsletter")).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole("button", { name: /Reprocess Feed/i }))
    await waitFor(() => {
      expect(mockedApi.reprocessNewsletter).toHaveBeenLastCalledWith("nl-1", {
        days: 30,
        limit: 25,
      })
      expect(mockedApi.getNewsletters).toHaveBeenCalledTimes(3)
    })
    expect(screen.getByText("Edit Newsletter")).toBeInTheDocument()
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
