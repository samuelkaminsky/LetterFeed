import {
  getAuthStatus,
  getNewsletters,
  createNewsletter,
  updateNewsletter,
  deleteNewsletter,
  rotateNewsletterId,
  backfillNewsletter,
  startAsyncBackfill,
  reprocessNewsletter,
  startAsyncReprocess,
  getNewsletterJob,
  searchEntries,
  getNewsletterEntries,
  deleteNewsletterEntry,
  previewExtractHtml,
  reextractNewsletterEntries,
  exportNewsletterConfig,
  importNewsletterConfig,
  discoverInboxSenders,
  getDatabaseStats,
  getSettings,
  updateSettings,
  getImapFolders,
  testImapConnection,
  processEmails,
  getSyncStatus,
  rotateMasterFeedToken,
  getBackupDownloadUrl,
  getFeedUrl,
  getMasterFeedUrl,
  getTagFeedUrl,
  setUnauthorizedHandler,
  login,
  logout,
  verifyAuth,
  NewsletterCreate,
  NewsletterUpdate,
  SettingsCreate,
  Newsletter,
} from "../api"
import { toast } from "sonner"

// Mock the global fetch function
global.fetch = jest.fn()

// Mock the toast object
jest.mock("sonner", () => ({
  toast: {
    error: jest.fn(),
  },
}))

const mockFetch = <T,>(data: T, ok = true, statusText = "OK") => {
  ;(fetch as jest.Mock).mockResolvedValueOnce({
    ok,
    json: () => Promise.resolve(data),
    statusText,
    status: ok ? 200 : 400,
  })
}

const mockFetchError = (data: unknown = {}, statusText = "Bad Request", status = 400) => {
  ;(fetch as jest.Mock).mockResolvedValueOnce({
    ok: false,
    json: () => Promise.resolve(data),
    statusText,
    status,
  })
}

describe("API Functions", () => {
  const API_BASE_URL = '/api'

  beforeEach(() => {
    ;(fetch as jest.Mock).mockClear()
    ;(toast.error as jest.Mock).mockClear()
  })

  describe("getAuthStatus", () => {
    it("should return auth_enabled and optional authenticated boolean", async () => {
      mockFetch({ auth_enabled: true, authenticated: true })

      const status = await getAuthStatus()
      expect(status).toEqual({ auth_enabled: true, authenticated: true })
      expect(fetch).toHaveBeenCalledWith(`${API_BASE_URL}/auth/status`, {
        credentials: "same-origin",
      })
    })
  })

  describe("login", () => {
    it("should login successfully and trigger fetching", async () => {
      const mockToken = { access_token: "test-token", token_type: "bearer" }
      mockFetch(mockToken)

      await login("user", "pass")

      expect(fetch).toHaveBeenCalledWith(`${API_BASE_URL}/auth/login`, {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: new URLSearchParams({ username: "user", password: "pass" }),
        credentials: "same-origin",
      })
      expect(toast.error).not.toHaveBeenCalled()
    })

    it("appends remember_me=true only when rememberMe is true", async () => {
      mockFetch({ access_token: "test-token", token_type: "bearer" })
      await login("user", "pass", false)
      expect(fetch).toHaveBeenLastCalledWith(`${API_BASE_URL}/auth/login`, {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: new URLSearchParams({ username: "user", password: "pass" }),
        credentials: "same-origin",
      })

      mockFetch({ access_token: "test-token", token_type: "bearer" })
      await login("user", "pass", true)
      expect(fetch).toHaveBeenLastCalledWith(`${API_BASE_URL}/auth/login`, {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: new URLSearchParams({ username: "user", password: "pass", remember_me: "true" }),
        credentials: "same-origin",
      })
    })

    it("should throw a toasted error if login fails", async () => {
      mockFetchError({ detail: "Incorrect username or password" }, "Unauthorized", 401)

      let caught: unknown
      try {
        await login("user", "wrong-pass")
      } catch (err) {
        caught = err
      }
      expect(caught).toBeInstanceOf(Error)
      expect((caught as Error).message).toBe("Incorrect username or password")
      expect(caught).toHaveProperty("toasted", true)
      expect(toast.error).toHaveBeenCalledWith("Incorrect username or password")
    })
  })

  describe("error handling", () => {
    it("formats FastAPI 422 validation error arrays into a readable string", async () => {
      mockFetchError(
        {
          detail: [
            { loc: ["body", "name"], msg: "Field required", type: "missing" },
            { loc: ["body", "email_check_interval"], msg: "Input should be greater than or equal to 1" },
          ],
        },
        "Unprocessable Entity",
        422
      )

      const expected = "Field required; Input should be greater than or equal to 1"
      let caught: unknown
      try {
        await createNewsletter({
          name: "",
          sender_emails: [],
          extract_content: false,
        })
      } catch (err) {
        caught = err
      }
      expect(caught).toBeInstanceOf(Error)
      expect((caught as Error).message).toBe(expected)
      expect(caught).toHaveProperty("toasted", true)
      expect(toast.error).toHaveBeenCalledWith(expected)
    })

    it("does not mutate the caller's payload or options objects", async () => {
      const payload: NewsletterCreate = {
        name: "Immutable",
        sender_emails: ["a@example.com"],
        extract_content: false,
      }
      const frozenPayload = Object.freeze(payload)
      mockFetch({ id: "1", ...payload, slug: null, is_active: true, senders: [], entries_count: 0 })

      await expect(createNewsletter(frozenPayload)).resolves.toBeDefined()
    })

    it("falls back to HTTP status code when statusText is empty (HTTP/2) and labels gateway timeouts", async () => {
      ;(fetch as jest.Mock).mockResolvedValueOnce({
        ok: false,
        json: () => Promise.reject(new SyntaxError("Unexpected token")),
        statusText: "",
        status: 500,
      })

      await expect(reprocessNewsletter("nl-1")).rejects.toThrow(
        "Failed to reprocess newsletter feed: HTTP 500"
      )
      expect(toast.error).toHaveBeenLastCalledWith(
        "Failed to reprocess newsletter feed: HTTP 500"
      )

      ;(fetch as jest.Mock).mockResolvedValueOnce({
        ok: false,
        json: () => Promise.reject(new SyntaxError("Unexpected token")),
        statusText: "",
        status: 524,
      })

      await expect(reprocessNewsletter("nl-1")).rejects.toThrow(
        "Failed to reprocess newsletter feed: Request timed out (HTTP 524)"
      )
    })
  })

  describe("logout", () => {
    it("should post to /auth/logout successfully", async () => {
      mockFetch({ message: "Successfully logged out" })

      await logout()

      expect(fetch).toHaveBeenCalledWith(`${API_BASE_URL}/auth/logout`, {
        method: "POST",
        credentials: "same-origin",
      })
      expect(toast.error).not.toHaveBeenCalled()
    })
  })

  describe("verifyAuth", () => {
    it("should return true if verification succeeds", async () => {
      ;(fetch as jest.Mock).mockResolvedValueOnce({
        ok: true,
      })

      const isValid = await verifyAuth()
      expect(isValid).toBe(true)
      expect(fetch).toHaveBeenCalledWith(`${API_BASE_URL}/auth/verify`, {
        credentials: "same-origin",
      })
    })

    it("should return false if verification fails", async () => {
      ;(fetch as jest.Mock).mockResolvedValueOnce({
        ok: false,
      })

      const isValid = await verifyAuth()
      expect(isValid).toBe(false)
    })
  })

  describe("getNewsletters", () => {
    it("should fetch newsletters successfully with same-origin credentials", async () => {
      const mockNewsletters = [{ id: 1, name: "Newsletter 1" }]
      mockFetch(mockNewsletters)

      const newsletters = await getNewsletters()
      expect(newsletters).toEqual(mockNewsletters)
      expect(fetch).toHaveBeenCalledWith(`${API_BASE_URL}/newsletters`, {
        credentials: "same-origin",
      })
      expect(toast.error).not.toHaveBeenCalled()
    })
  })

  describe("createNewsletter", () => {
    it("should create a newsletter successfully", async () => {
      const newNewsletter: NewsletterCreate = { name: "New Newsletter", sender_emails: ["test@example.com"], extract_content: false }
      const createdNewsletter = {
        id: "3",
        ...newNewsletter,
        is_active: true,
        senders: [{ id: "1", email: "test@example.com", newsletter_id: "3" }],
        entries_count: 0,
      }
      mockFetch(createdNewsletter)

      const result = await createNewsletter(newNewsletter)
      expect(result).toEqual(createdNewsletter)
      expect(fetch).toHaveBeenCalledWith(`${API_BASE_URL}/newsletters`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(newNewsletter),
        credentials: "same-origin",
      })
      expect(toast.error).not.toHaveBeenCalled()
    })
  })

  describe("updateNewsletter", () => {
    it("should update a newsletter successfully", async () => {
      const updatedNewsletter: NewsletterUpdate = { name: "Updated Newsletter", sender_emails: ["updated@example.com"], extract_content: true }
      const newsletterId = "1"
      const returnedNewsletter = {
        id: newsletterId,
        ...updatedNewsletter,
        is_active: true,
        senders: [{ id: "1", email: "updated@example.com" }],
        entries_count: 12,
      }
      mockFetch(returnedNewsletter)

      const result = await updateNewsletter(newsletterId, updatedNewsletter)
      expect(result).toEqual(returnedNewsletter)
      expect(fetch).toHaveBeenCalledWith(`${API_BASE_URL}/newsletters/${newsletterId}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(updatedNewsletter),
        credentials: "same-origin",
      })
      expect(toast.error).not.toHaveBeenCalled()
    })
  })

  describe("deleteNewsletter", () => {
    it("should delete a newsletter successfully", async () => {
      const newsletterId = "1"
      mockFetch({}, true)

      await deleteNewsletter(newsletterId)
      expect(fetch).toHaveBeenCalledWith(`${API_BASE_URL}/newsletters/${newsletterId}`, {
        method: "DELETE",
        credentials: "same-origin",
      })
      expect(toast.error).not.toHaveBeenCalled()
    })
  })

  describe("getSettings", () => {
    it("should fetch settings successfully", async () => {
      const mockSettings = {
        id: 1,
        imap_server: "imap.example.com",
        imap_username: "user@example.com",
        search_folder: "INBOX",
        move_to_folder: null,
        mark_as_read: true,
        email_check_interval: 60,
        auto_add_new_senders: false,
        locked_fields: [],
      }
      mockFetch(mockSettings)

      const settings = await getSettings()
      expect(settings).toEqual(mockSettings)
      expect(fetch).toHaveBeenCalledWith(`${API_BASE_URL}/imap/settings`, {
        credentials: "same-origin",
      })
      expect(toast.error).not.toHaveBeenCalled()
    })
  })

  describe("updateSettings", () => {
    it("should update settings successfully", async () => {
      const newSettings: SettingsCreate = {
        imap_server: "new.imap.com",
        imap_username: "newuser@example.com",
        imap_password: "password",
        search_folder: "Archive",
        move_to_folder: "Processed",
        mark_as_read: false,
        email_check_interval: 120,
        auto_add_new_senders: true,
      }
      const updatedSettings = { id: 1, ...newSettings, locked_fields: [] }
      mockFetch(updatedSettings)

      const result = await updateSettings(newSettings)
      expect(result).toEqual(updatedSettings)
      expect(fetch).toHaveBeenCalledWith(`${API_BASE_URL}/imap/settings`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(newSettings),
        credentials: "same-origin",
      })
      expect(toast.error).not.toHaveBeenCalled()
    })
  })

  describe("getImapFolders", () => {
    it("should fetch IMAP folders successfully", async () => {
      const mockFolders = ["INBOX", "Sent", "Archive"]
      mockFetch(mockFolders)

      const folders = await getImapFolders()
      expect(folders).toEqual(mockFolders)
      expect(fetch).toHaveBeenCalledWith(`${API_BASE_URL}/imap/folders`, {
        credentials: "same-origin",
      })
      expect(toast.error).not.toHaveBeenCalled()
    })
  })

  describe("testImapConnection", () => {
    it("should test IMAP connection successfully", async () => {
      const mockResponse = { message: "Connection successful" }
      mockFetch(mockResponse)

      const result = await testImapConnection()
      expect(result).toEqual(mockResponse)
      expect(fetch).toHaveBeenCalledWith(`${API_BASE_URL}/imap/test`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: undefined,
        credentials: "same-origin",
      })
      expect(toast.error).not.toHaveBeenCalled()
    })

    it("suppresses toast notifications by default on connection test failure", async () => {
      mockFetchError({ detail: "Invalid credentials" }, "Bad Request", 400)

      await expect(testImapConnection()).rejects.toThrow("Invalid credentials")
      expect(toast.error).not.toHaveBeenCalled()
    })

    it("shows toast notifications when suppressToast is explicitly false", async () => {
      mockFetchError({ detail: "Invalid credentials" }, "Bad Request", 400)

      await expect(testImapConnection(undefined, { suppressToast: false })).rejects.toThrow("Invalid credentials")
      expect(toast.error).toHaveBeenCalledWith("Invalid credentials")
    })
  })

  describe("processEmails", () => {
    it("should process emails successfully", async () => {
      const mockResponse = { message: "Emails processed" }
      mockFetch(mockResponse)

      const result = await processEmails()
      expect(result).toEqual(mockResponse)
      expect(fetch).toHaveBeenCalledWith(`${API_BASE_URL}/imap/process`, {
        method: "POST",
        credentials: "same-origin",
      })
      expect(toast.error).not.toHaveBeenCalled()
    })
  })

  describe("getFeedUrl", () => {
    it("should return the correct feed URL using id even if slug is available when auth is enabled", () => {
      const newsletter: Newsletter = {
        id: "123",
        slug: "my-newsletter",
        name: "Test",
        is_active: true,
        senders: [],
        entries_count: 0,
        extract_content: false,
      }
      const expectedUrl = `${API_BASE_URL}/feeds/123`
      expect(getFeedUrl(newsletter)).toBe(expectedUrl)
      expect(getFeedUrl(newsletter, true)).toBe(expectedUrl)
    })

    it("should return the slug URL when auth is disabled and slug is available", () => {
      const newsletter: Newsletter = {
        id: "123",
        slug: "my-newsletter",
        name: "Test",
        is_active: true,
        senders: [],
        entries_count: 0,
        extract_content: false,
      }
      expect(getFeedUrl(newsletter, false)).toBe(`${API_BASE_URL}/feeds/my-newsletter`)
    })

    it("should return the correct feed URL using id when slug is not available", () => {
      const newsletter: Newsletter = {
        id: "123",
        slug: null,
        name: "Test",
        is_active: true,
        senders: [],
        entries_count: 0,
        extract_content: false,
      }
      const expectedUrl = `${API_BASE_URL}/feeds/123`
      expect(getFeedUrl(newsletter)).toBe(expectedUrl)
      expect(getFeedUrl(newsletter, false)).toBe(expectedUrl)
    })

    it("appends format query param only when format is not atom", () => {
      const newsletter: Newsletter = {
        id: "123",
        slug: "my-newsletter",
        name: "Test",
        is_active: true,
        senders: [],
        entries_count: 0,
        extract_content: false,
      }
      expect(getFeedUrl(newsletter, true, "atom")).toBe(`${API_BASE_URL}/feeds/123`)
      expect(getFeedUrl(newsletter, true, "rss")).toBe(`${API_BASE_URL}/feeds/123?format=rss`)
      expect(getFeedUrl(newsletter, false, "json")).toBe(`${API_BASE_URL}/feeds/my-newsletter?format=json`)
    })
  })

  describe("getMasterFeedUrl and getTagFeedUrl", () => {
    it("formats master feed URLs with optional token and format", () => {
      expect(getMasterFeedUrl()).toBe(`${API_BASE_URL}/feeds/all`)
      expect(getMasterFeedUrl("tok-1")).toBe(`${API_BASE_URL}/feeds/all?token=tok-1`)
      expect(getMasterFeedUrl(null, "rss")).toBe(`${API_BASE_URL}/feeds/all?format=rss`)
      expect(getMasterFeedUrl("tok-1", "json")).toBe(`${API_BASE_URL}/feeds/all?token=tok-1&format=json`)
    })

    it("formats tag feed URLs with encoded tag, optional token, and format", () => {
      expect(getTagFeedUrl("ai news")).toBe(`${API_BASE_URL}/feeds/tag/ai%20news`)
      expect(getTagFeedUrl("tech", "tok-1")).toBe(`${API_BASE_URL}/feeds/tag/tech?token=tok-1`)
      expect(getTagFeedUrl("tech", "tok-1", "rss")).toBe(`${API_BASE_URL}/feeds/tag/tech?token=tok-1&format=rss`)
      expect(getTagFeedUrl("tech", null, "json")).toBe(`${API_BASE_URL}/feeds/tag/tech?format=json`)
      expect(getTagFeedUrl("tech", "tok-1", "atom", false)).toBe(`${API_BASE_URL}/feeds/tag/tech`)
      expect(getTagFeedUrl("tech", "tok-1", "rss", false)).toBe(`${API_BASE_URL}/feeds/tag/tech?format=rss`)
    })
  })

  describe("new Wave 2 API helpers", () => {
    it("fetches sync status", async () => {
      const status = {
        is_running: false,
        last_run_at: "2026-12-18T12:00:00Z",
        last_success_at: "2026-12-18T12:00:00Z",
        last_status: "success" as const,
        last_error: null,
        last_emails_processed: 4,
        next_run_at: null,
      }
      mockFetch(status)

      await expect(getSyncStatus()).resolves.toEqual(status)
      expect(fetch).toHaveBeenCalledWith(`${API_BASE_URL}/imap/status`, {
        credentials: "same-origin",
      })
    })

    it("rotates master feed token", async () => {
      mockFetch({ master_feed_token: "new-token" })

      await expect(rotateMasterFeedToken()).resolves.toEqual({ master_feed_token: "new-token" })
      expect(fetch).toHaveBeenCalledWith(`${API_BASE_URL}/imap/master-feed-token/rotate`, {
        method: "POST",
        credentials: "same-origin",
      })
    })

    it("rotates newsletter ID", async () => {
      const updated = {
        id: "new-id",
        name: "Test",
        slug: null,
        is_active: true,
        extract_content: false,
        senders: [],
        entries_count: 0,
      }
      mockFetch(updated)

      await expect(rotateNewsletterId("old-id")).resolves.toEqual(updated)
      expect(fetch).toHaveBeenCalledWith(`${API_BASE_URL}/newsletters/old-id/rotate-id`, {
        method: "POST",
        credentials: "same-origin",
      })
    })

    it("backfills newsletter emails with default and custom options", async () => {
      const response = { checked: 5, ingested: 2, skipped_existing: 3 }
      mockFetch(response)

      await expect(backfillNewsletter("nl/1")).resolves.toEqual(response)
      expect(fetch).toHaveBeenLastCalledWith(`${API_BASE_URL}/newsletters/nl%2F1/backfill`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ days: 7, limit: 10 }),
        credentials: "same-origin",
      })

      mockFetch(response)
      await expect(backfillNewsletter("nl-1", { days: 30, limit: 25 })).resolves.toEqual(response)
      expect(fetch).toHaveBeenLastCalledWith(`${API_BASE_URL}/newsletters/nl-1/backfill`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ days: 30, limit: 25 }),
        credentials: "same-origin",
      })
    })

    it("reprocesses newsletter emails with default and custom options", async () => {
      const response = {
        checked: 8,
        updated: 5,
        ingested: 2,
        folders_scanned: ["INBOX", "Archive"],
      }
      mockFetch(response)

      await expect(reprocessNewsletter("nl/1")).resolves.toEqual(response)
      expect(fetch).toHaveBeenLastCalledWith(`${API_BASE_URL}/newsletters/nl%2F1/reprocess`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ days: 30, limit: 25 }),
        credentials: "same-origin",
      })

      mockFetch(response)
      await expect(reprocessNewsletter("nl-1", { days: 60, limit: 50 })).resolves.toEqual(response)
      expect(fetch).toHaveBeenLastCalledWith(`${API_BASE_URL}/newsletters/nl-1/reprocess`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ days: 60, limit: 50 }),
        credentials: "same-origin",
      })
    })

    it("fetches and deletes newsletter entries", async () => {
      mockFetch([])
      await getNewsletterEntries("nl-1", 20, 10)
      expect(fetch).toHaveBeenCalledWith(`${API_BASE_URL}/newsletters/nl-1/entries?skip=20&limit=10`, {
        credentials: "same-origin",
      })

      mockFetch({ deleted: true, id: "e-1" })
      await expect(deleteNewsletterEntry("nl-1", "e-1")).resolves.toEqual({ deleted: true, id: "e-1" })
      expect(fetch).toHaveBeenCalledWith(`${API_BASE_URL}/newsletters/nl-1/entries/e-1`, {
        method: "DELETE",
        credentials: "same-origin",
      })
    })

    it("calls previewExtractHtml with optional strip_after_text and returns backup download URL", async () => {
      const response = { raw_sanitized: "<p>raw</p>", extracted: "<p>clean</p>" }
      mockFetch(response)

      await expect(previewExtractHtml("<div>raw</div>")).resolves.toEqual(response)
      expect(fetch).toHaveBeenLastCalledWith(`${API_BASE_URL}/newsletters/preview-extract`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ html: "<div>raw</div>" }),
        credentials: "same-origin",
      })

      mockFetch(response)
      await expect(previewExtractHtml("<div>raw</div>", "   ")).resolves.toEqual(response)
      expect(fetch).toHaveBeenLastCalledWith(`${API_BASE_URL}/newsletters/preview-extract`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ html: "<div>raw</div>" }),
        credentials: "same-origin",
      })

      mockFetch(response)
      await expect(previewExtractHtml("<div>raw</div>", "  Unsubscribe  ")).resolves.toEqual(response)
      expect(fetch).toHaveBeenLastCalledWith(`${API_BASE_URL}/newsletters/preview-extract`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ html: "<div>raw</div>", strip_after_text: "Unsubscribe" }),
        credentials: "same-origin",
      })

      mockFetch(response)
      await expect(
        previewExtractHtml("<div>raw</div>", {
          stripBeforeText: "  View in browser  ",
          stripAfterText: "  Unsubscribe  ",
        })
      ).resolves.toEqual(response)
      expect(fetch).toHaveBeenLastCalledWith(`${API_BASE_URL}/newsletters/preview-extract`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          html: "<div>raw</div>",
          strip_after_text: "Unsubscribe",
          strip_before_text: "View in browser",
        }),
        credentials: "same-origin",
      })

      mockFetch(response)
      await expect(
        previewExtractHtml("<div>raw</div>", { stripBeforeText: "  ", stripAfterText: null })
      ).resolves.toEqual(response)
      expect(fetch).toHaveBeenLastCalledWith(`${API_BASE_URL}/newsletters/preview-extract`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ html: "<div>raw</div>" }),
        credentials: "same-origin",
      })

      expect(getBackupDownloadUrl()).toBe(`${API_BASE_URL}/imap/backup`)
    })

    it("searches entries and starts/polls async backfill and reprocess jobs", async () => {
      const searchResponse = {
        query: "compilers",
        total: 1,
        limit: 20,
        offset: 0,
        results: [
          {
            id: "e-1",
            newsletter_id: "nl-1",
            newsletter_name: "Tech Weekly",
            subject: "Compilers",
            snippet: "...compilers...",
            body: "<p>Compilers</p>",
            received_at: "2026-12-20T12:00:00Z",
            url: null,
          },
        ],
      }
      mockFetch(searchResponse)
      await expect(
        searchEntries("  compilers  ", { newsletterId: "nl-1", limit: 20, offset: 0 })
      ).resolves.toEqual(searchResponse)
      expect(fetch).toHaveBeenLastCalledWith(
        `${API_BASE_URL}/entries/search?q=compilers&newsletter_id=nl-1&limit=20&offset=0`,
        { credentials: "same-origin" }
      )

      const jobStatus = {
        job_id: "abc123def456",
        kind: "backfill" as const,
        newsletter_id: "nl/1",
        status: "running" as const,
        checked: 0,
        updated: 0,
        ingested: 0,
        skipped_existing: 0,
        folders_scanned: [],
        current_folder: "INBOX",
        error: null,
        started_at: "2026-12-22T15:00:00Z",
        finished_at: null,
      }
      mockFetch(jobStatus)
      await expect(startAsyncBackfill("nl/1", { days: 14, limit: 20 })).resolves.toEqual(jobStatus)
      expect(fetch).toHaveBeenLastCalledWith(`${API_BASE_URL}/newsletters/nl%2F1/backfill/async`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ days: 14, limit: 20 }),
        credentials: "same-origin",
      })

      const reprocessJob = { ...jobStatus, kind: "reprocess" as const }
      mockFetch(reprocessJob)
      await expect(startAsyncReprocess("nl-1")).resolves.toEqual(reprocessJob)
      expect(fetch).toHaveBeenLastCalledWith(`${API_BASE_URL}/newsletters/nl-1/reprocess/async`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ days: 30, limit: 25 }),
        credentials: "same-origin",
      })

      mockFetch(reprocessJob)
      await expect(getNewsletterJob("abc123def456")).resolves.toEqual(reprocessJob)
      expect(fetch).toHaveBeenLastCalledWith(
        `${API_BASE_URL}/newsletters/jobs/abc123def456`,
        { credentials: "same-origin" }
      )

      // getNewsletterJob suppresses toasts on error
      mockFetchError({ detail: "Job not found" }, "Not Found", 404)
      await expect(getNewsletterJob("missing")).rejects.toThrow("Job not found")
      expect(toast.error).not.toHaveBeenCalled()
    })

    it("discovers inbox senders with default and custom options", async () => {
      const response = {
        folder: "INBOX",
        scanned_messages: 10,
        candidates: [
          {
            email: "news@example.com",
            name: "News",
            count: 3,
            latest_subject: "Hello",
            latest_date: "2026-12-18T10:00:00Z",
            list_id: "news.example.com",
            has_unsubscribe: true,
          },
        ],
      }
      mockFetch(response)
      await expect(discoverInboxSenders()).resolves.toEqual(response)
      expect(fetch).toHaveBeenLastCalledWith(
        `${API_BASE_URL}/imap/discover?days=30&limit=50`,
        { credentials: "same-origin" }
      )

      mockFetch(response)
      await expect(
        discoverInboxSenders({ days: 7, folder: "Newsletters", limit: 25 })
      ).resolves.toEqual(response)
      expect(fetch).toHaveBeenLastCalledWith(
        `${API_BASE_URL}/imap/discover?days=7&folder=Newsletters&limit=25`,
        { credentials: "same-origin" }
      )
    })

    it("fetches database stats suppressing toast by default", async () => {
      const stats = {
        database_size_bytes: 2048,
        total_newsletters: 3,
        active_newsletters: 2,
        paused_newsletters: 1,
        total_entries: 42,
        oldest_entry_at: "2026-10-01T00:00:00Z",
        newest_entry_at: "2026-12-20T00:00:00Z",
        feed_retention_days: 90,
      }
      mockFetch(stats)
      await expect(getDatabaseStats()).resolves.toEqual(stats)
      expect(fetch).toHaveBeenLastCalledWith(`${API_BASE_URL}/imap/stats`, {
        credentials: "same-origin",
      })

      mockFetchError({ detail: "Unavailable" }, "Internal Server Error", 500)
      await expect(getDatabaseStats()).rejects.toThrow("Unavailable")
      expect(toast.error).not.toHaveBeenCalled()
    })

    it("exports and imports newsletter config and re-extracts entries", async () => {
      const exported = {
        version: 1,
        exported_at: "2026-12-20T00:00:00Z",
        newsletters: [{ name: "Daily", sender_emails: ["daily@example.com"] }],
      }
      mockFetch(exported)
      await expect(exportNewsletterConfig()).resolves.toEqual(exported)
      expect(fetch).toHaveBeenLastCalledWith(`${API_BASE_URL}/newsletters/export`, {
        credentials: "same-origin",
      })

      const importResult = { created: 1, skipped: 0, errors: [] }
      mockFetch(importResult)
      await expect(importNewsletterConfig(exported.newsletters, false)).resolves.toEqual(
        importResult
      )
      expect(fetch).toHaveBeenLastCalledWith(`${API_BASE_URL}/newsletters/import`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          newsletters: exported.newsletters,
          skip_existing: false,
        }),
        credentials: "same-origin",
      })

      const reextractResult = { processed: 5, updated: 4, failed: 1 }
      mockFetch(reextractResult)
      await expect(reextractNewsletterEntries("nl/1")).resolves.toEqual(
        reextractResult
      )
      expect(fetch).toHaveBeenLastCalledWith(
        `${API_BASE_URL}/newsletters/nl%2F1/reextract-entries`,
        {
          method: "POST",
          credentials: "same-origin",
        }
      )
    })
  })

  describe("unauthorized 401 handler", () => {
    afterEach(() => {
      setUnauthorizedHandler(null)
    })

    it("invokes handler once on repeated 401s for protected endpoints and skips auth-exempt URLs", async () => {
      const handler = jest.fn()
      setUnauthorizedHandler(handler)

      mockFetchError({ detail: "Unauthorized" }, "Unauthorized", 401)
      await expect(getNewsletters()).rejects.toThrow("Unauthorized")
      expect(handler).toHaveBeenCalledTimes(1)
      expect(toast.error).toHaveBeenCalledTimes(1)

      // Duplicate 401 should not trigger another redirect or toast
      mockFetchError({ detail: "Unauthorized" }, "Unauthorized", 401)
      await expect(getSettings()).rejects.toThrow("Unauthorized")
      expect(handler).toHaveBeenCalledTimes(1)
      expect(toast.error).toHaveBeenCalledTimes(1)

      // Exempt auth endpoints should never invoke the handler
      setUnauthorizedHandler(handler)
      mockFetchError({ detail: "Bad creds" }, "Unauthorized", 401)
      await expect(login("u", "p")).rejects.toThrow("Bad creds")
      expect(handler).toHaveBeenCalledTimes(1)

      mockFetchError({ detail: "No session" }, "Unauthorized", 401)
      await expect(getAuthStatus()).rejects.toThrow("No session")
      expect(handler).toHaveBeenCalledTimes(1)
    })

    it("resets deduplication after successful login", async () => {
      const handler = jest.fn()
      setUnauthorizedHandler(handler)

      mockFetchError({ detail: "Expired" }, "Unauthorized", 401)
      await expect(getNewsletters()).rejects.toThrow("Expired")
      expect(handler).toHaveBeenCalledTimes(1)

      mockFetch({ access_token: "fresh" })
      await login("user", "pass")

      mockFetchError({ detail: "Expired again" }, "Unauthorized", 401)
      await expect(getNewsletters()).rejects.toThrow("Expired again")
      expect(handler).toHaveBeenCalledTimes(2)
    })
  })
})
