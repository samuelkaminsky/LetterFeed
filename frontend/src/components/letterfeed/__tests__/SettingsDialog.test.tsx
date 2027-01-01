import React from "react"
import { render, screen, fireEvent, waitFor } from "@testing-library/react"
import "@testing-library/jest-dom"
import { SettingsDialog } from "../SettingsDialog"
import { Settings } from "@/lib/api"
import * as api from "@/lib/api"
import * as passkeysLib from "@/lib/passkeys"
import { toast } from "sonner"

// Mock the API module
jest.mock("@/lib/api", () => ({
  ...jest.requireActual("@/lib/api"),
  updateSettings: jest.fn(),
  testImapConnection: jest.fn(),
  getDatabaseStats: jest.fn(),
  exportNewsletterConfig: jest.fn(),
  importNewsletterConfig: jest.fn(),
  getPasskeys: jest.fn(),
}))

jest.mock("@/lib/passkeys", () => ({
  ...jest.requireActual("@/lib/passkeys"),
  signalCurrentUserDetails: jest.fn(),
}))

// Mock the toast module
jest.mock("sonner", () => ({
  toast: {
    success: jest.fn(),
    error: jest.fn(),
  },
}))

const mockedApi = api as jest.Mocked<typeof api>
const mockedPasskeys = passkeysLib as jest.Mocked<typeof passkeysLib>

const mockStats: api.DatabaseStats = {
  database_size_bytes: 2 * 1024 * 1024,
  total_newsletters: 4,
  active_newsletters: 3,
  paused_newsletters: 1,
  total_entries: 120,
  oldest_entry_at: "2026-10-01T12:00:00Z",
  newest_entry_at: "2026-12-20T12:00:00Z",
  feed_retention_days: 90,
}

const mockSettings: Settings = {
  id: 1,
  imap_server: "imap.example.com",
  imap_username: "user@example.com",
  search_folder: "INBOX",
  move_to_folder: "Archive",
  mark_as_read: true,
  email_check_interval: 30,
  auto_add_new_senders: false,
  auth_username: "admin",
  locked_fields: ["imap_server", "auth_password"],
  master_feed_token: "secret-master-token",
}

const mockFolderOptions = ["INBOX", "Sent", "Archive", "Spam"]

describe("SettingsDialog", () => {
  const handleOpenChange = jest.fn()
  const handleSuccess = jest.fn()
  const consoleError = jest.spyOn(console, "error").mockImplementation(() => {})

  beforeEach(() => {
    jest.clearAllMocks()
    consoleError.mockClear()
    mockedApi.getDatabaseStats.mockResolvedValue(mockStats)
    mockedApi.getPasskeys.mockResolvedValue({
      rp_id: "localhost",
      user_id: "dGVzdC11c2VyLTE",
      username: "admin",
      passkeys: [],
    })
  })

  afterAll(() => {
    consoleError.mockRestore()
  })

  it("renders settings, respects locked fields, and associates select labels", () => {
    render(
      <SettingsDialog
        settings={mockSettings}
        folderOptions={mockFolderOptions}
        isOpen={true}
        onOpenChange={handleOpenChange}
        onSuccess={handleSuccess}
      />
    )

    expect(screen.getByLabelText(/IMAP Server/i)).toBeDisabled()
    expect(screen.getByLabelText(/IMAP Username/i)).toBeEnabled()
    expect(screen.getByLabelText(/Auth Username/i)).toBeEnabled()
    expect(screen.getByLabelText(/Auth Password/i)).toBeDisabled()
    expect(screen.getByLabelText(/Folder to Search/i)).toHaveAttribute("id", "search-folder")
    expect(screen.getByLabelText(/Move to Folder/i)).toHaveAttribute("id", "move-folder")

    expect(screen.getByLabelText(/IMAP Username/i)).toHaveValue(
      mockSettings.imap_username
    )
    expect(screen.getByLabelText(/Auth Username/i)).toHaveValue("admin")
    expect(screen.getByLabelText(/Mark emails as read/i)).toBeChecked()
  })

  it("uses Auto-detect Archive (Default) label when move_to_folder is unset", () => {
    render(
      <SettingsDialog
        settings={{ ...mockSettings, move_to_folder: null }}
        folderOptions={mockFolderOptions}
        isOpen={true}
        onOpenChange={handleOpenChange}
        onSuccess={handleSuccess}
      />
    )

    expect(screen.getByText("Auto-detect Archive (Default)")).toBeInTheDocument()
  })

  it("excludes response-only fields and strips empty auth_password when auth_username is set", async () => {
    mockedApi.updateSettings.mockResolvedValueOnce(mockSettings)

    render(
      <SettingsDialog
        settings={mockSettings}
        folderOptions={mockFolderOptions}
        isOpen={true}
        onOpenChange={handleOpenChange}
        onSuccess={handleSuccess}
      />
    )

    fireEvent.change(screen.getByLabelText(/IMAP Username/i), {
      target: { value: "new.user@example.com" },
    })

    fireEvent.click(screen.getByRole("button", { name: /Save Settings/i }))

    await waitFor(() => {
      expect(mockedApi.updateSettings).toHaveBeenCalledTimes(1)
    })

    const savedPayload = mockedApi.updateSettings.mock.calls[0][0]
    expect(savedPayload).toEqual(
      expect.objectContaining({
        imap_username: "new.user@example.com",
        auth_username: "admin",
      })
    )
    expect(savedPayload).not.toHaveProperty("id")
    expect(savedPayload).not.toHaveProperty("locked_fields")
    expect(savedPayload).not.toHaveProperty("master_feed_token")
    expect(savedPayload).not.toHaveProperty("imap_password")
    expect(savedPayload).not.toHaveProperty("auth_password")
    expect(toast.success).toHaveBeenCalledWith("Settings saved successfully!")
    expect(handleSuccess).toHaveBeenCalledTimes(1)
    expect(handleOpenChange).toHaveBeenCalledWith(false)
  })

  it("clears auth_username and auth_password when auth_username is cleared", async () => {
    mockedApi.updateSettings.mockResolvedValueOnce({ ...mockSettings, auth_username: null })

    render(
      <SettingsDialog
        settings={mockSettings}
        folderOptions={mockFolderOptions}
        isOpen={true}
        onOpenChange={handleOpenChange}
        onSuccess={handleSuccess}
      />
    )

    fireEvent.change(screen.getByLabelText(/Auth Username/i), {
      target: { value: "" },
    })

    fireEvent.click(screen.getByRole("button", { name: /Save Settings/i }))

    await waitFor(() => {
      expect(mockedApi.updateSettings).toHaveBeenCalledWith(
        expect.objectContaining({
          auth_username: null,
          auth_password: null,
        })
      )
    })
  })

  it("disables save button while saving is in progress", async () => {
    let resolveUpdate!: (value: Settings) => void
    mockedApi.updateSettings.mockImplementation(
      () =>
        new Promise<Settings>((resolve) => {
          resolveUpdate = resolve
        })
    )

    render(
      <SettingsDialog
        settings={mockSettings}
        folderOptions={mockFolderOptions}
        isOpen={true}
        onOpenChange={handleOpenChange}
        onSuccess={handleSuccess}
      />
    )

    fireEvent.click(screen.getByRole("button", { name: /Save Settings/i }))

    expect(screen.getByRole("button", { name: /Saving/i })).toBeDisabled()
    expect(screen.getByRole("button", { name: /Cancel/i })).toBeDisabled()

    resolveUpdate(mockSettings)
    await waitFor(() => {
      expect(handleSuccess).toHaveBeenCalledTimes(1)
    })
  })

  it("shows an error toast if saving settings fails with an untoasted error", async () => {
    mockedApi.updateSettings.mockRejectedValueOnce(new Error("Failed to save"))

    render(
      <SettingsDialog
        settings={mockSettings}
        folderOptions={mockFolderOptions}
        isOpen={true}
        onOpenChange={handleOpenChange}
        onSuccess={handleSuccess}
      />
    )

    fireEvent.click(screen.getByRole("button", { name: /Save Settings/i }))

    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith("Failed to save settings.")
      expect(handleSuccess).not.toHaveBeenCalled()
    })
  })

  it("does not duplicate toast when saving fails with an already-toasted error", async () => {
    const toastedError = Object.assign(new Error("Validation failed"), { toasted: true })
    mockedApi.updateSettings.mockRejectedValueOnce(toastedError)

    render(
      <SettingsDialog
        settings={mockSettings}
        folderOptions={mockFolderOptions}
        isOpen={true}
        onOpenChange={handleOpenChange}
        onSuccess={handleSuccess}
      />
    )

    fireEvent.click(screen.getByRole("button", { name: /Save Settings/i }))

    await waitFor(() => {
      expect(mockedApi.updateSettings).toHaveBeenCalledTimes(1)
    })
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Save Settings/i })).toBeEnabled()
    })
    expect(toast.error).not.toHaveBeenCalled()
  })

  it("handles successful connection test", async () => {
    mockedApi.testImapConnection.mockResolvedValueOnce({
      message: "Connection successful!",
    })

    render(
      <SettingsDialog
        settings={mockSettings}
        folderOptions={mockFolderOptions}
        isOpen={true}
        onOpenChange={handleOpenChange}
        onSuccess={handleSuccess}
      />
    )

    fireEvent.click(screen.getByRole("button", { name: /Test Connection/i }))

    await waitFor(() => {
      expect(mockedApi.testImapConnection).toHaveBeenCalledWith(
        expect.not.objectContaining({ id: expect.anything() }),
        { suppressToast: true }
      )
      expect(screen.getByText("Connection successful!")).toBeInTheDocument()
      expect(screen.getByTestId("connection-status")).toHaveClass(
        "text-green-600"
      )
    })
  })

  it("handles failed connection test", async () => {
    mockedApi.testImapConnection.mockRejectedValueOnce(
      new Error("Authentication failed")
    )

    render(
      <SettingsDialog
        settings={mockSettings}
        folderOptions={mockFolderOptions}
        isOpen={true}
        onOpenChange={handleOpenChange}
        onSuccess={handleSuccess}
      />
    )

    fireEvent.click(screen.getByRole("button", { name: /Test Connection/i }))

    await waitFor(() => {
      expect(screen.getByText("Authentication failed")).toBeInTheDocument()
      expect(screen.getByTestId("connection-status")).toHaveClass("text-red-600")
    })
  })

  it("renders a Download Database Backup link pointing to /api/imap/backup", () => {
    render(
      <SettingsDialog
        settings={mockSettings}
        folderOptions={mockFolderOptions}
        isOpen={true}
        onOpenChange={handleOpenChange}
        onSuccess={handleSuccess}
      />
    )

    const backupLink = screen.getByRole("link", { name: /Download Database Backup/i })
    expect(backupLink).toHaveAttribute("href", "/api/imap/backup")
    expect(backupLink).toHaveAttribute("download")
  })

  it("renders IMAP port and STARTTLS controls, respects locked_fields, and submits custom values", async () => {
    const customSettings: Settings = {
      ...mockSettings,
      imap_port: 143,
      imap_use_starttls: true,
      locked_fields: [],
    }
    mockedApi.updateSettings.mockResolvedValueOnce(customSettings)

    const { rerender } = render(
      <SettingsDialog
        settings={customSettings}
        folderOptions={mockFolderOptions}
        isOpen={true}
        onOpenChange={handleOpenChange}
        onSuccess={handleSuccess}
      />
    )

    const portInput = screen.getByLabelText(/IMAP Port/i)
    const starttlsCheckbox = screen.getByLabelText(/Use STARTTLS/i)
    expect(portInput).toHaveValue(143)
    expect(portInput).toHaveAttribute("min", "1")
    expect(portInput).toHaveAttribute("max", "65535")
    expect(starttlsCheckbox).toBeChecked()
    expect(screen.getByText("993 (SSL) / 143 (STARTTLS)")).toBeInTheDocument()

    fireEvent.change(portInput, { target: { value: "1143" } })
    fireEvent.click(starttlsCheckbox)
    fireEvent.click(screen.getByRole("button", { name: /Save Settings/i }))

    await waitFor(() => {
      expect(mockedApi.updateSettings).toHaveBeenCalledWith(
        expect.objectContaining({
          imap_port: 1143,
          imap_use_starttls: false,
        })
      )
    })

    rerender(
      <SettingsDialog
        settings={{
          ...mockSettings,
          imap_port: undefined,
          imap_use_starttls: undefined,
          locked_fields: ["imap_port", "imap_use_starttls"],
        }}
        folderOptions={mockFolderOptions}
        isOpen={true}
        onOpenChange={handleOpenChange}
        onSuccess={handleSuccess}
      />
    )

    expect(screen.getByLabelText(/IMAP Port/i)).toHaveValue(993)
    expect(screen.getByLabelText(/IMAP Port/i)).toBeDisabled()
    expect(screen.getByLabelText(/Use STARTTLS/i)).not.toBeChecked()
    expect(screen.getByLabelText(/Use STARTTLS/i)).toBeDisabled()
  })

  it("renders database stats under Backup & Storage", async () => {
    const { rerender } = render(
      <SettingsDialog
        settings={mockSettings}
        folderOptions={mockFolderOptions}
        isOpen={true}
        onOpenChange={handleOpenChange}
        onSuccess={handleSuccess}
      />
    )

    expect(screen.getByText("Backup & Storage")).toBeInTheDocument()
    await waitFor(() => {
      expect(mockedApi.getDatabaseStats).toHaveBeenCalledWith({ suppressToast: true })
      expect(screen.getByText("2.00 MB")).toBeInTheDocument()
      expect(screen.getByText("3 active / 1 paused")).toBeInTheDocument()
      expect(screen.getByText("120")).toBeInTheDocument()
      expect(screen.getByText("90 days")).toBeInTheDocument()
    })

    mockedApi.getDatabaseStats.mockResolvedValueOnce({
      ...mockStats,
      database_size_bytes: 1536,
      oldest_entry_at: null,
      feed_retention_days: null,
    })
    rerender(
      <SettingsDialog
        settings={mockSettings}
        folderOptions={mockFolderOptions}
        isOpen={false}
        onOpenChange={handleOpenChange}
        onSuccess={handleSuccess}
      />
    )
    rerender(
      <SettingsDialog
        settings={mockSettings}
        folderOptions={mockFolderOptions}
        isOpen={true}
        onOpenChange={handleOpenChange}
        onSuccess={handleSuccess}
      />
    )

    await waitFor(() => {
      expect(screen.getByText("1.5 KB")).toBeInTheDocument()
      expect(screen.getByText("None")).toBeInTheDocument()
      expect(screen.getByText("Unlimited")).toBeInTheDocument()
    })
  })

  it("exports newsletter config JSON as letterfeed-config.json", async () => {
    mockedApi.exportNewsletterConfig.mockResolvedValueOnce({
      version: 1,
      exported_at: "2026-12-20T00:00:00Z",
      newsletters: [{ name: "Daily", sender_emails: ["daily@example.com"] }],
    })
    const createObjectURL = jest.fn(() => "blob:config")
    const revokeObjectURL = jest.fn()
    Object.assign(URL, { createObjectURL, revokeObjectURL })
    const click = jest
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(function (this: HTMLAnchorElement) {
        expect(this.download).toBe("letterfeed-config.json")
        expect(this.href).toBe("blob:config")
      })

    try {
      render(
        <SettingsDialog
          settings={mockSettings}
          folderOptions={mockFolderOptions}
          isOpen={true}
          onOpenChange={handleOpenChange}
          onSuccess={handleSuccess}
        />
      )

      fireEvent.click(screen.getByRole("button", { name: /Export Config \(JSON\)/i }))

      await waitFor(() => {
        expect(mockedApi.exportNewsletterConfig).toHaveBeenCalledTimes(1)
        expect(click).toHaveBeenCalledTimes(1)
        expect(revokeObjectURL).toHaveBeenCalledWith("blob:config")
        expect(toast.success).toHaveBeenCalledWith("Exported 1 newsletter(s).")
      })
    } finally {
      click.mockRestore()
    }
  })

  it("imports newsletter config JSON from object and array payloads and rejects invalid files", async () => {
    mockedApi.importNewsletterConfig
      .mockResolvedValueOnce({ created: 1, skipped: 0, errors: [] })
      .mockResolvedValueOnce({ created: 0, skipped: 1, errors: ["Bad entry"] })

    render(
      <SettingsDialog
        settings={mockSettings}
        folderOptions={mockFolderOptions}
        isOpen={true}
        onOpenChange={handleOpenChange}
        onSuccess={handleSuccess}
      />
    )

    const input = screen.getByTestId("import-config-input") as HTMLInputElement

    // Invalid JSON
    const badJsonFile = new File(["not json"], "bad.json", {
      type: "application/json",
    })
    fireEvent.change(input, { target: { files: [badJsonFile] } })
    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith("Invalid JSON file.")
    })
    expect(mockedApi.importNewsletterConfig).not.toHaveBeenCalled()

    // Valid JSON, invalid shape
    const badShapeFile = new File([JSON.stringify({ wrong: true })], "bad-shape.json", {
      type: "application/json",
    })
    fireEvent.change(input, { target: { files: [badShapeFile] } })
    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith(
        "Invalid config file: expected a JSON array or an object with a newsletters array."
      )
    })
    expect(mockedApi.importNewsletterConfig).not.toHaveBeenCalled()

    // Export envelope format
    const validItems = [{ name: "Weekly", sender_emails: ["weekly@example.com"] }]
    const envelopeFile = new File(
      [JSON.stringify({ version: 1, exported_at: "2026-12-20T00:00:00Z", newsletters: validItems })],
      "config.json",
      { type: "application/json" }
    )
    fireEvent.change(input, { target: { files: [envelopeFile] } })
    await waitFor(() => {
      expect(mockedApi.importNewsletterConfig).toHaveBeenCalledWith(validItems, true)
      expect(toast.success).toHaveBeenCalledWith("Imported 1 created, 0 skipped.")
      expect(handleSuccess).toHaveBeenCalledTimes(1)
    })

    // Raw array format with partial error
    const arrayFile = new File([JSON.stringify(validItems)], "array.json", {
      type: "application/json",
    })
    fireEvent.change(input, { target: { files: [arrayFile] } })
    await waitFor(() => {
      expect(mockedApi.importNewsletterConfig).toHaveBeenCalledTimes(2)
      expect(toast.error).toHaveBeenCalledWith(
        "Imported 0 created, 1 skipped, 1 error(s): Bad entry."
      )
      expect(handleSuccess).toHaveBeenCalledTimes(2)
    })
  })

  it("renders IMAP IDLE toggle, submits updated value, and respects locked_fields", async () => {
    mockedApi.updateSettings.mockResolvedValueOnce({
      ...mockSettings,
      imap_idle_enabled: true,
    })

    const { rerender } = render(
      <SettingsDialog
        settings={{ ...mockSettings, locked_fields: [] }}
        folderOptions={mockFolderOptions}
        isOpen={true}
        onOpenChange={handleOpenChange}
        onSuccess={handleSuccess}
      />
    )

    const idleCheckbox = screen.getByLabelText(/Enable IMAP IDLE \(instant push\)/i)
    expect(idleCheckbox).toHaveAttribute("id", "imap_idle_enabled")
    expect(idleCheckbox).not.toBeChecked()
    expect(idleCheckbox).toBeEnabled()

    fireEvent.click(idleCheckbox)
    expect(idleCheckbox).toBeChecked()

    fireEvent.click(screen.getByRole("button", { name: /Save Settings/i }))
    await waitFor(() => {
      expect(mockedApi.updateSettings).toHaveBeenCalledWith(
        expect.objectContaining({
          imap_idle_enabled: true,
        })
      )
    })

    rerender(
      <SettingsDialog
        settings={{
          ...mockSettings,
          imap_idle_enabled: true,
          locked_fields: ["imap_idle_enabled"],
        }}
        folderOptions={mockFolderOptions}
        isOpen={true}
        onOpenChange={handleOpenChange}
        onSuccess={handleSuccess}
      />
    )

    const lockedIdleCheckbox = screen.getByLabelText(/Enable IMAP IDLE \(instant push\)/i)
    expect(lockedIdleCheckbox).toBeChecked()
    expect(lockedIdleCheckbox).toBeDisabled()
  })

  it("cancels passkey rename on Escape without closing dialog and syncs updated username via Signal API", async () => {
    mockedPasskeys.signalCurrentUserDetails.mockResolvedValue(undefined)

    mockedApi.getPasskeys.mockResolvedValue({
      rp_id: "letterfeed.example.com",
      user_id: "dGVzdC11c2VyLTE",
      username: "admin",
      passkeys: [
        {
          id: "dGVzdC1jcmVkLTE",
          name: "MacBook Touch ID",
          provider_name: "iCloud Keychain",
          aaguid: "fbfc3007-154e-4ecc-8c0b-6e020557d7bd",
          device_type: "multiDevice",
          backed_up: true,
          transports: ["internal"],
          created_at: "2027-01-01T10:00:00Z",
          last_used_at: null,
        },
      ],
    })
    mockedApi.updateSettings.mockResolvedValueOnce({
      ...mockSettings,
      auth_username: "sam",
    })

    render(
      <SettingsDialog
        settings={mockSettings}
        folderOptions={mockFolderOptions}
        isOpen={true}
        onOpenChange={handleOpenChange}
        onSuccess={handleSuccess}
      />
    )

    // Start inline passkey rename, press Escape -> cancels edit without closing dialog
    fireEvent.click(await screen.findByRole("button", { name: /Rename MacBook Touch ID/i }))
    expect(screen.getByLabelText("Edit passkey name")).toBeInTheDocument()
    fireEvent.keyDown(screen.getByLabelText("Edit passkey name"), { key: "Escape" })

    await waitFor(() => {
      expect(screen.queryByLabelText("Edit passkey name")).not.toBeInTheDocument()
    })
    expect(handleOpenChange).not.toHaveBeenCalledWith(false)

    // Change auth_username and save -> calls signalCurrentUserDetails with server rpId & userId
    fireEvent.change(screen.getByLabelText(/Auth Username/i), {
      target: { value: "sam" },
    })
    fireEvent.click(screen.getByRole("button", { name: /Save Settings/i }))

    await waitFor(() => {
      expect(mockedPasskeys.signalCurrentUserDetails).toHaveBeenCalledWith(
        "letterfeed.example.com",
        "dGVzdC11c2VyLTE",
        "sam"
      )
    })
  })
})
