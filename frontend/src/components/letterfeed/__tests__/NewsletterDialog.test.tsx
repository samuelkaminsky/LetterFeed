import React from "react"
import { render, screen, fireEvent, waitFor } from "@testing-library/react"
import "@testing-library/jest-dom"
import { NewsletterDialog } from "../NewsletterDialog"
import { Newsletter } from "@/lib/api"
import * as api from "@/lib/api"
import { toast } from "sonner"

// Mock the API module
jest.mock("@/lib/api", () => ({
  ...jest.requireActual("@/lib/api"),
  createNewsletter: jest.fn(),
  updateNewsletter: jest.fn(),
  deleteNewsletter: jest.fn(),
  rotateNewsletterId: jest.fn(),
  backfillNewsletter: jest.fn(),
  reprocessNewsletter: jest.fn(),
}))

jest.mock("sonner", () => ({
  toast: {
    error: jest.fn(),
    success: jest.fn(),
  },
}))

const mockedApi = api as jest.Mocked<typeof api>
const mockedToast = toast as jest.Mocked<typeof toast>

const SENDER_PLACEHOLDER = /newsletter@example\.com or \*@example\.com/i

const mockNewsletter: Newsletter = {
  id: "1",
  name: "Existing Newsletter",
  slug: "existing-newsletter",
  is_active: true,
  extract_content: false,
  senders: [{ id: "1", email: "current@example.com" }],
  entries_count: 5,
  search_folder: "",
  move_to_folder: "",
  tags: ["tech"],
  subject_filter: "Weekly",
  list_id_filter: "news.example.com",
}

describe("NewsletterDialog", () => {
  const handleOpenChange = jest.fn()
  const handleSuccess = jest.fn()

  beforeEach(() => {
    jest.clearAllMocks()
  })

  describe("Add Mode", () => {
    it("allows user to fill out the form including tags and filters and submit", async () => {
      mockedApi.createNewsletter.mockResolvedValueOnce({
        id: "2",
        name: "My New Newsletter",
        slug: "my-new-newsletter",
        is_active: true,
        extract_content: false,
        senders: [{ id: "2", email: "test@example.com" }],
        entries_count: 0,
        tags: ["tech", "ai"],
        subject_filter: "Digest",
        list_id_filter: "list.example.com",
      })

      render(<NewsletterDialog isOpen={true} folderOptions={["INBOX", "Archive"]} onOpenChange={handleOpenChange} onSuccess={handleSuccess} />)

      expect(screen.getByText("Register New Newsletter")).toBeInTheDocument()
      expect(screen.getByLabelText(/Active \(check for new emails\)/i)).toBeChecked()
      expect(screen.getByLabelText(/Folder to Search/i)).toHaveAttribute("id", "search_folder")
      expect(screen.getByLabelText(/Move To Folder/i)).toHaveAttribute("id", "move_to_folder")

      fireEvent.change(screen.getByLabelText(/Newsletter Name/i), { target: { value: "My New Newsletter" } })
      fireEvent.change(screen.getByLabelText(/Custom URL/i), { target: { value: "my-new-newsletter" } })
      fireEvent.change(screen.getByLabelText(/Tags/i), { target: { value: "tech, ai, TECH" } })
      fireEvent.change(screen.getByPlaceholderText(SENDER_PLACEHOLDER), { target: { value: "test@example.com" } })
      fireEvent.change(screen.getByLabelText(/Subject Filter/i), { target: { value: "Digest" } })
      fireEvent.change(screen.getByLabelText(/List-ID Filter/i), { target: { value: "list.example.com" } })

      fireEvent.click(screen.getByRole("button", { name: /Register Newsletter/i }))

      await waitFor(() => {
        expect(mockedApi.createNewsletter).toHaveBeenCalledWith({
          name: "My New Newsletter",
          slug: "my-new-newsletter",
          is_active: true,
          sender_emails: ["test@example.com"],
          search_folder: null,
          move_to_folder: null,
          mark_as_read: null,
          keep_in_folder: false,
          extract_content: false,
          tags: ["tech", "ai"],
          subject_filter: "Digest",
          list_id_filter: "list.example.com",
          icon_url: null,
          strip_after_text: null,
          subject_strip_prefix: null,
        })
        expect(handleSuccess).toHaveBeenCalledTimes(1)
        expect(handleOpenChange).toHaveBeenCalledWith(false)
      })
    })

    it("accepts wildcard sender patterns using text input type", async () => {
      mockedApi.createNewsletter.mockResolvedValueOnce({
        id: "10",
        name: "Wildcard News",
        slug: null,
        is_active: true,
        extract_content: false,
        senders: [{ id: "1", email: "*@example.com" }],
        entries_count: 0,
      })

      render(<NewsletterDialog isOpen={true} folderOptions={[]} onOpenChange={handleOpenChange} onSuccess={handleSuccess} />)

      const senderInput = screen.getByPlaceholderText(SENDER_PLACEHOLDER)
      expect(senderInput).toHaveAttribute("type", "text")

      fireEvent.change(screen.getByLabelText(/Newsletter Name/i), { target: { value: "Wildcard News" } })
      fireEvent.change(senderInput, { target: { value: "*@example.com" } })
      fireEvent.click(screen.getByRole("button", { name: /Register Newsletter/i }))

      await waitFor(() => {
        expect(mockedApi.createNewsletter).toHaveBeenCalledWith(
          expect.objectContaining({
            sender_emails: ["*@example.com"],
          })
        )
      })
    })

    it("rejects submission if any non-empty email is invalid instead of dropping it", async () => {
      render(<NewsletterDialog isOpen={true} folderOptions={[]} onOpenChange={handleOpenChange} onSuccess={handleSuccess} />)

      fireEvent.change(screen.getByLabelText(/Newsletter Name/i), { target: { value: "Valid Name" } })
      fireEvent.click(screen.getByRole("button", { name: /Add Another Email/i }))

      const emailInputs = screen.getAllByPlaceholderText(SENDER_PLACEHOLDER)
      fireEvent.change(emailInputs[0], { target: { value: "valid@example.com" } })
      fireEvent.change(emailInputs[1], { target: { value: "not-an-email" } })

      fireEvent.click(screen.getByRole("button", { name: /Register Newsletter/i }))

      await waitFor(() => {
        expect(mockedToast.error).toHaveBeenCalledWith(expect.stringContaining("not-an-email"))
      })
      expect(mockedApi.createNewsletter).not.toHaveBeenCalled()
    })

    it("trims and deduplicates valid email addresses", async () => {
      mockedApi.createNewsletter.mockResolvedValueOnce({
        id: "3",
        name: "Deduped",
        slug: null,
        is_active: false,
        extract_content: false,
        senders: [{ id: "1", email: "news@example.com" }],
        entries_count: 0,
      })

      render(<NewsletterDialog isOpen={true} folderOptions={[]} onOpenChange={handleOpenChange} onSuccess={handleSuccess} />)

      fireEvent.change(screen.getByLabelText(/Newsletter Name/i), { target: { value: "Deduped" } })
      fireEvent.click(screen.getByRole("button", { name: /Add Another Email/i }))

      const emailInputs = screen.getAllByPlaceholderText(SENDER_PLACEHOLDER)
      fireEvent.change(emailInputs[0], { target: { value: "  news@example.com  " } })
      fireEvent.change(emailInputs[1], { target: { value: "NEWS@example.com" } })
      fireEvent.click(screen.getByLabelText(/Active \(check for new emails\)/i))

      fireEvent.click(screen.getByRole("button", { name: /Register Newsletter/i }))

      await waitFor(() => {
        expect(mockedApi.createNewsletter).toHaveBeenCalledWith(
          expect.objectContaining({
            is_active: false,
            sender_emails: ["news@example.com"],
          })
        )
      })
    })

    it("shows helper note under Custom URL when auth is enabled and hides it when disabled", () => {
      const { rerender } = render(
        <NewsletterDialog isOpen={true} folderOptions={[]} isAuthEnabled={true} onOpenChange={() => {}} onSuccess={() => {}} />
      )
      expect(screen.getByText(/Custom slug URLs are disabled when authentication is enabled/i)).toBeInTheDocument()
      expect(screen.getByLabelText(/Custom URL/i)).toBeEnabled()

      rerender(
        <NewsletterDialog isOpen={true} folderOptions={[]} isAuthEnabled={false} onOpenChange={() => {}} onSuccess={() => {}} />
      )
      expect(screen.queryByText(/Custom slug URLs are disabled when authentication is enabled/i)).not.toBeInTheDocument()
      expect(screen.getByLabelText(/Custom URL/i)).toBeEnabled()
    })

    it("allows adding and removing email fields", () => {
      render(<NewsletterDialog isOpen={true} folderOptions={[]} onOpenChange={() => {}} onSuccess={() => {}} />)
      expect(screen.getAllByPlaceholderText(SENDER_PLACEHOLDER)).toHaveLength(1)
      fireEvent.click(screen.getByRole("button", { name: /Add Another Email/i }))
      expect(screen.getAllByPlaceholderText(SENDER_PLACEHOLDER)).toHaveLength(2)
      fireEvent.click(screen.getAllByRole("button", { name: /Remove/i })[0])
      expect(screen.getAllByPlaceholderText(SENDER_PLACEHOLDER)).toHaveLength(1)
    })

    it("disables action buttons while submitting", async () => {
      let resolveCreate!: (value: Newsletter) => void
      mockedApi.createNewsletter.mockImplementation(
        () =>
          new Promise<Newsletter>((resolve) => {
            resolveCreate = resolve
          })
      )

      render(<NewsletterDialog isOpen={true} folderOptions={[]} onOpenChange={handleOpenChange} onSuccess={handleSuccess} />)
      fireEvent.change(screen.getByLabelText(/Newsletter Name/i), { target: { value: "Slow Submit" } })
      fireEvent.change(screen.getByPlaceholderText(SENDER_PLACEHOLDER), { target: { value: "slow@example.com" } })

      fireEvent.click(screen.getByRole("button", { name: /Register Newsletter/i }))

      const savingButton = screen.getByRole("button", { name: /Registering/i })
      expect(savingButton).toBeDisabled()
      expect(screen.getByRole("button", { name: /Cancel/i })).toBeDisabled()

      resolveCreate({
        id: "9",
        name: "Slow Submit",
        slug: null,
        is_active: true,
        extract_content: false,
        senders: [{ id: "1", email: "slow@example.com" }],
        entries_count: 0,
      })

      await waitFor(() => {
        expect(handleSuccess).toHaveBeenCalledTimes(1)
      })
    })
  })

  describe("Edit Mode", () => {
    it("renders with initial newsletter data and allows updates", async () => {
      mockedApi.updateNewsletter.mockResolvedValueOnce({ ...mockNewsletter, name: "Updated Name" })

      render(
        <NewsletterDialog
          newsletter={mockNewsletter}
          isOpen={true}
          folderOptions={["INBOX", "Archive"]}
          onOpenChange={handleOpenChange}
          onSuccess={handleSuccess}
        />
      )

      expect(screen.getByText("Edit Newsletter")).toBeInTheDocument()
      const nameInput = screen.getByLabelText(/Newsletter Name/i)
      const slugInput = screen.getByLabelText(/Custom URL/i)
      expect(nameInput).toHaveValue("Existing Newsletter")
      expect(slugInput).toHaveValue("existing-newsletter")
      expect(screen.getByLabelText(/Tags/i)).toHaveValue("tech")
      expect(screen.getByLabelText(/Subject Filter/i)).toHaveValue("Weekly")
      expect(screen.getByLabelText(/List-ID Filter/i)).toHaveValue("news.example.com")
      expect(screen.getByDisplayValue("current@example.com")).toBeInTheDocument()
      expect(screen.getByLabelText(/Active \(check for new emails\)/i)).toBeChecked()

      fireEvent.change(nameInput, { target: { value: "Updated Name" } })
      fireEvent.click(screen.getByRole("button", { name: /Save Changes/i }))

      await waitFor(() => {
        expect(mockedApi.updateNewsletter).toHaveBeenCalledWith("1", {
          name: "Updated Name",
          slug: "existing-newsletter",
          is_active: true,
          sender_emails: ["current@example.com"],
          search_folder: null,
          move_to_folder: null,
          mark_as_read: null,
          keep_in_folder: false,
          extract_content: false,
          tags: ["tech"],
          subject_filter: "Weekly",
          list_id_filter: "news.example.com",
          icon_url: null,
          strip_after_text: null,
          subject_strip_prefix: null,
        })
        expect(handleSuccess).toHaveBeenCalledTimes(1)
        expect(handleOpenChange).toHaveBeenCalledWith(false)
      })
    })

    it("reflects inactive state in edit mode", () => {
      render(
        <NewsletterDialog
          newsletter={{ ...mockNewsletter, is_active: false }}
          isOpen={true}
          folderOptions={[]}
          onOpenChange={handleOpenChange}
          onSuccess={handleSuccess}
        />
      )
      expect(screen.getByLabelText(/Active \(check for new emails\)/i)).not.toBeChecked()
    })

    it("requires inline confirmation before calling rotateNewsletterId", async () => {
      mockedApi.rotateNewsletterId.mockResolvedValueOnce({ ...mockNewsletter, id: "rotated-1" })

      render(
        <NewsletterDialog
          newsletter={mockNewsletter}
          isOpen={true}
          folderOptions={["INBOX", "Archive"]}
          onOpenChange={handleOpenChange}
          onSuccess={handleSuccess}
        />
      )

      fireEvent.click(screen.getByRole("button", { name: /Rotate Feed URL/i }))
      expect(mockedApi.rotateNewsletterId).not.toHaveBeenCalled()
      expect(screen.getByRole("button", { name: /Cancel Rotate/i })).toHaveFocus()

      fireEvent.click(screen.getByRole("button", { name: /Cancel Rotate/i }))
      expect(mockedApi.rotateNewsletterId).not.toHaveBeenCalled()

      fireEvent.click(screen.getByRole("button", { name: /Rotate Feed URL/i }))
      fireEvent.click(screen.getByRole("button", { name: /Confirm Rotate/i }))

      await waitFor(() => {
        expect(mockedApi.rotateNewsletterId).toHaveBeenCalledWith("1")
        expect(mockedToast.success).toHaveBeenCalledWith("Feed URL rotated!")
        expect(handleSuccess).toHaveBeenCalledTimes(1)
        expect(handleOpenChange).toHaveBeenCalledWith(false)
      })
    })

    it("requires inline confirmation before calling deleteNewsletter", async () => {
      mockedApi.deleteNewsletter.mockResolvedValueOnce(undefined)

      render(
        <NewsletterDialog
          newsletter={mockNewsletter}
          isOpen={true}
          folderOptions={["INBOX", "Archive"]}
          onOpenChange={handleOpenChange}
          onSuccess={handleSuccess}
        />
      )

      fireEvent.click(screen.getByRole("button", { name: /Delete Newsletter/i }))
      expect(mockedApi.deleteNewsletter).not.toHaveBeenCalled()
      expect(screen.getByText(/Delete “Existing Newsletter”\?/)).toBeInTheDocument()
      expect(screen.getByRole("button", { name: /Cancel Confirm/i })).toHaveFocus()

      fireEvent.click(screen.getByRole("button", { name: /Cancel Confirm/i }))
      expect(mockedApi.deleteNewsletter).not.toHaveBeenCalled()
      expect(screen.getByRole("button", { name: /Delete Newsletter/i })).toBeInTheDocument()

      fireEvent.click(screen.getByRole("button", { name: /Delete Newsletter/i }))
      fireEvent.click(screen.getByRole("button", { name: /Confirm Delete/i }))

      await waitFor(() => {
        expect(mockedApi.deleteNewsletter).toHaveBeenCalledWith("1")
        expect(handleSuccess).toHaveBeenCalledTimes(1)
        expect(handleOpenChange).toHaveBeenCalledWith(false)
      })
    })

    it("backfills recent emails, disables actions while in flight, and summarizes counts", async () => {
      let resolveBackfill!: (value: api.BackfillResponse) => void
      mockedApi.backfillNewsletter.mockImplementationOnce(
        () =>
          new Promise<api.BackfillResponse>((resolve) => {
            resolveBackfill = resolve
          })
      )

      render(
        <NewsletterDialog
          newsletter={mockNewsletter}
          isOpen={true}
          folderOptions={["INBOX", "Archive"]}
          onOpenChange={handleOpenChange}
          onSuccess={handleSuccess}
        />
      )

      const daysInput = screen.getByLabelText("Days")
      const limitInput = screen.getByLabelText("Max Emails")
      expect(daysInput).toHaveValue(7)
      expect(limitInput).toHaveValue(10)

      fireEvent.change(daysInput, { target: { value: "14" } })
      fireEvent.change(limitInput, { target: { value: "25" } })
      fireEvent.click(screen.getByRole("button", { name: /Backfill Recent Emails/i }))

      expect(screen.getByRole("button", { name: /Backfilling/i })).toBeDisabled()
      expect(screen.getByRole("button", { name: /Save Changes/i })).toBeDisabled()
      expect(screen.getByRole("button", { name: /Cancel/i })).toBeDisabled()
      expect(screen.getByRole("button", { name: /Delete Newsletter/i })).toBeDisabled()

      resolveBackfill({ checked: 12, ingested: 3, skipped_existing: 9 })

      await waitFor(() => {
        expect(mockedApi.backfillNewsletter).toHaveBeenCalledWith("1", {
          days: 14,
          limit: 25,
        })
        expect(mockedToast.success).toHaveBeenCalledWith(
          "Backfill complete: checked 12, ingested 3, skipped 9 existing."
        )
        expect(handleSuccess).toHaveBeenCalledTimes(1)
        expect(handleOpenChange).not.toHaveBeenCalled()
      })
    })

    it("validates backfill days and max emails bounds before calling API", async () => {
      render(
        <NewsletterDialog
          newsletter={mockNewsletter}
          isOpen={true}
          folderOptions={[]}
          onOpenChange={handleOpenChange}
          onSuccess={handleSuccess}
        />
      )

      fireEvent.change(screen.getByLabelText("Days"), { target: { value: "91" } })
      fireEvent.click(screen.getByRole("button", { name: /Backfill Recent Emails/i }))
      expect(mockedApi.backfillNewsletter).not.toHaveBeenCalled()
      expect(mockedToast.error).toHaveBeenCalledWith("Days must be a whole number between 1 and 90.")

      fireEvent.change(screen.getByLabelText("Days"), { target: { value: "7" } })
      fireEvent.change(screen.getByLabelText("Max Emails"), { target: { value: "0" } })
      fireEvent.click(screen.getByRole("button", { name: /Backfill Recent Emails/i }))
      expect(mockedApi.backfillNewsletter).not.toHaveBeenCalled()
      expect(mockedToast.error).toHaveBeenCalledWith("Max emails must be a whole number between 1 and 50.")
    })

    it("prefills create mode from initialValues and submits mark_as_read and keep_in_folder", async () => {
      mockedApi.createNewsletter.mockResolvedValueOnce({
        ...mockNewsletter,
        id: "new-1",
      })

      render(
        <NewsletterDialog
          initialValues={{
            name: "Discovered Digest",
            sender_emails: ["digest@example.com"],
            list_id_filter: "digest.example.com",
            search_folder: "Newsletters",
            move_to_folder: "Archive",
            mark_as_read: false,
            keep_in_folder: false,
          }}
          isOpen={true}
          folderOptions={["INBOX", "Newsletters", "Archive"]}
          onOpenChange={handleOpenChange}
          onSuccess={handleSuccess}
        />
      )

      expect(screen.getByLabelText(/Newsletter Name/i)).toHaveValue("Discovered Digest")
      expect(screen.getByDisplayValue("digest@example.com")).toBeInTheDocument()
      expect(screen.getByLabelText(/List-ID Filter/i)).toHaveValue("digest.example.com")
      expect(screen.getByLabelText(/Move To Folder/i)).toBeEnabled()

      const keepCheckbox = screen.getByLabelText(/Keep in search folder/i)
      expect(keepCheckbox).not.toBeChecked()
      fireEvent.click(keepCheckbox)
      expect(keepCheckbox).toBeChecked()
      expect(screen.getByLabelText(/Move To Folder/i)).toBeDisabled()

      fireEvent.click(screen.getByRole("button", { name: /Register Newsletter/i }))

      await waitFor(() => {
        expect(mockedApi.createNewsletter).toHaveBeenCalledWith(
          expect.objectContaining({
            name: "Discovered Digest",
            sender_emails: ["digest@example.com"],
            list_id_filter: "digest.example.com",
            search_folder: "Newsletters",
            move_to_folder: null,
            mark_as_read: false,
            keep_in_folder: true,
          })
        )
      })
    })

    it("calls onBackfillSuccess instead of onSuccess when provided", async () => {
      const handleBackfillSuccess = jest.fn()
      mockedApi.backfillNewsletter.mockResolvedValueOnce({
        checked: 3,
        ingested: 2,
        skipped_existing: 1,
      })

      render(
        <NewsletterDialog
          newsletter={{ ...mockNewsletter, mark_as_read: true, keep_in_folder: true }}
          isOpen={true}
          folderOptions={["INBOX", "Archive"]}
          onOpenChange={handleOpenChange}
          onSuccess={handleSuccess}
          onBackfillSuccess={handleBackfillSuccess}
        />
      )

      expect(screen.getByLabelText(/Keep in search folder/i)).toBeChecked()
      expect(screen.getByLabelText(/Move To Folder/i)).toBeDisabled()
      expect(screen.getByLabelText(/Mark as Read/i)).toHaveTextContent("Always mark as read")

      fireEvent.click(screen.getByRole("button", { name: /Backfill Recent Emails/i }))

      await waitFor(() => {
        expect(handleBackfillSuccess).toHaveBeenCalledTimes(1)
        expect(handleSuccess).not.toHaveBeenCalled()
        expect(handleOpenChange).not.toHaveBeenCalled()
      })
    })

    it("reprocesses feed from IMAP, disables actions while in flight, and keeps dialog open", async () => {
      let resolveReprocess!: (value: api.ReprocessResponse) => void
      const handleReprocessSuccess = jest.fn()
      mockedApi.reprocessNewsletter.mockImplementationOnce(
        () =>
          new Promise<api.ReprocessResponse>((resolve) => {
            resolveReprocess = resolve
          })
      )

      render(
        <NewsletterDialog
          newsletter={mockNewsletter}
          isOpen={true}
          folderOptions={["INBOX", "Archive"]}
          onOpenChange={handleOpenChange}
          onSuccess={handleSuccess}
          onReprocessSuccess={handleReprocessSuccess}
        />
      )

      const daysInput = screen.getByLabelText("Reprocess Days")
      const limitInput = screen.getByLabelText("Reprocess Max Emails")
      expect(daysInput).toHaveValue(30)
      expect(limitInput).toHaveValue(25)

      fireEvent.change(daysInput, { target: { value: "45" } })
      fireEvent.change(limitInput, { target: { value: "60" } })
      fireEvent.click(screen.getByRole("button", { name: /Reprocess Feed/i }))

      expect(screen.getByRole("button", { name: /Reprocessing\.\.\./i })).toBeDisabled()
      expect(screen.getByRole("button", { name: /Save Changes/i })).toBeDisabled()
      expect(screen.getByRole("button", { name: /Backfill Recent Emails/i })).toBeDisabled()

      resolveReprocess({
        checked: 10,
        updated: 6,
        ingested: 2,
        folders_scanned: ["INBOX", "Archive"],
      })

      await waitFor(() => {
        expect(mockedApi.reprocessNewsletter).toHaveBeenCalledWith("1", {
          days: 45,
          limit: 60,
        })
        expect(mockedToast.success).toHaveBeenCalledWith(
          "Reprocess complete: updated 6, added 2 (checked 10)."
        )
        expect(handleReprocessSuccess).toHaveBeenCalledTimes(1)
        expect(handleSuccess).not.toHaveBeenCalled()
        expect(handleOpenChange).not.toHaveBeenCalled()
      })
    })

    it("validates reprocess days and max emails bounds before calling API", async () => {
      render(
        <NewsletterDialog
          newsletter={mockNewsletter}
          isOpen={true}
          folderOptions={[]}
          onOpenChange={handleOpenChange}
          onSuccess={handleSuccess}
        />
      )

      fireEvent.change(screen.getByLabelText("Reprocess Days"), { target: { value: "91" } })
      fireEvent.click(screen.getByRole("button", { name: /Reprocess Feed/i }))
      expect(mockedApi.reprocessNewsletter).not.toHaveBeenCalled()
      expect(mockedToast.error).toHaveBeenCalledWith(
        "Reprocess days must be a whole number between 1 and 90."
      )

      fireEvent.change(screen.getByLabelText("Reprocess Days"), { target: { value: "30" } })
      fireEvent.change(screen.getByLabelText("Reprocess Max Emails"), { target: { value: "101" } })
      fireEvent.click(screen.getByRole("button", { name: /Reprocess Feed/i }))
      expect(mockedApi.reprocessNewsletter).not.toHaveBeenCalled()
      expect(mockedToast.error).toHaveBeenCalledWith(
        "Reprocess max emails must be a whole number between 1 and 100."
      )
    })

    it("hides the Reprocess Feed section in add mode", () => {
      render(
        <NewsletterDialog
          isOpen={true}
          folderOptions={[]}
          onOpenChange={handleOpenChange}
          onSuccess={handleSuccess}
        />
      )
      expect(screen.queryByText("Reprocess Feed from IMAP")).not.toBeInTheDocument()
    })

    it("submits trimmed icon_url, strip_after_text, and subject_strip_prefix in add mode", async () => {
      mockedApi.createNewsletter.mockResolvedValueOnce({
        ...mockNewsletter,
        id: "new-v4",
      })

      render(
        <NewsletterDialog
          isOpen={true}
          folderOptions={[]}
          onOpenChange={handleOpenChange}
          onSuccess={handleSuccess}
        />
      )

      const iconInput = screen.getByLabelText(/Feed Icon URL \(optional\)/i)
      const cutoffInput = screen.getByLabelText(/Footer Cutoff Text \(optional\)/i)
      const prefixInput = screen.getByLabelText(/Subject Prefix to Strip \(optional\)/i)

      expect(iconInput).toHaveAttribute("id", "icon_url")
      expect(cutoffInput).toHaveAttribute("id", "strip_after_text")
      expect(cutoffInput).toHaveAttribute("maxLength", "200")
      expect(prefixInput).toHaveAttribute("id", "subject_strip_prefix")
      expect(prefixInput).toHaveAttribute("maxLength", "120")

      fireEvent.change(screen.getByLabelText(/Newsletter Name/i), { target: { value: "Polished News" } })
      fireEvent.change(screen.getByPlaceholderText(SENDER_PLACEHOLDER), {
        target: { value: "news@polished.example.com" },
      })
      fireEvent.change(iconInput, { target: { value: "  https://polished.example.com/favicon.ico  " } })
      fireEvent.change(cutoffInput, { target: { value: "  Forwarded this email?  " } })
      fireEvent.change(prefixInput, { target: { value: "  [Weekly Digest]  " } })

      fireEvent.click(screen.getByRole("button", { name: /Register Newsletter/i }))

      await waitFor(() => {
        expect(mockedApi.createNewsletter).toHaveBeenCalledWith(
          expect.objectContaining({
            icon_url: "https://polished.example.com/favicon.ico",
            strip_after_text: "Forwarded this email?",
            subject_strip_prefix: "[Weekly Digest]",
          })
        )
      })
    })

    it("prefills and updates icon_url, strip_after_text, and subject_strip_prefix in edit mode", async () => {
      mockedApi.updateNewsletter.mockResolvedValueOnce({
        ...mockNewsletter,
        icon_url: null,
        strip_after_text: "Unsubscribe",
        subject_strip_prefix: "[Digest]",
      })

      render(
        <NewsletterDialog
          newsletter={{
            ...mockNewsletter,
            icon_url: "https://example.com/old.ico",
            strip_after_text: "Forwarded this email?",
            subject_strip_prefix: "[Old]",
          }}
          isOpen={true}
          folderOptions={[]}
          onOpenChange={handleOpenChange}
          onSuccess={handleSuccess}
        />
      )

      const iconInput = screen.getByLabelText(/Feed Icon URL \(optional\)/i)
      const cutoffInput = screen.getByLabelText(/Footer Cutoff Text \(optional\)/i)
      const prefixInput = screen.getByLabelText(/Subject Prefix to Strip \(optional\)/i)

      expect(iconInput).toHaveValue("https://example.com/old.ico")
      expect(cutoffInput).toHaveValue("Forwarded this email?")
      expect(prefixInput).toHaveValue("[Old]")

      fireEvent.change(iconInput, { target: { value: "   " } })
      fireEvent.change(cutoffInput, { target: { value: "Unsubscribe" } })
      fireEvent.change(prefixInput, { target: { value: "[Digest]" } })

      fireEvent.click(screen.getByRole("button", { name: /Save Changes/i }))

      await waitFor(() => {
        expect(mockedApi.updateNewsletter).toHaveBeenCalledWith(
          "1",
          expect.objectContaining({
            icon_url: null,
            strip_after_text: "Unsubscribe",
            subject_strip_prefix: "[Digest]",
          })
        )
      })
    })

    it.each([
      "javascript:alert(1)",
      "ftp://example.com/favicon.ico",
      "http://",
      `https://example.com/${"a".repeat(490)}`,
    ])("rejects invalid icon_url on submit: %s", async (badUrl) => {
      render(
        <NewsletterDialog
          isOpen={true}
          folderOptions={[]}
          onOpenChange={handleOpenChange}
          onSuccess={handleSuccess}
        />
      )

      fireEvent.change(screen.getByLabelText(/Newsletter Name/i), { target: { value: "Bad Icon" } })
      fireEvent.change(screen.getByPlaceholderText(SENDER_PLACEHOLDER), {
        target: { value: "news@example.com" },
      })
      fireEvent.change(screen.getByLabelText(/Feed Icon URL \(optional\)/i), {
        target: { value: badUrl },
      })

      fireEvent.click(screen.getByRole("button", { name: /Register Newsletter/i }))

      await waitFor(() => {
        expect(mockedToast.error).toHaveBeenCalledWith(
          expect.stringMatching(/Feed Icon URL/i)
        )
      })
      expect(mockedApi.createNewsletter).not.toHaveBeenCalled()
    })
  })
})
