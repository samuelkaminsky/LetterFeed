import { useEffect, useRef, useState, type ChangeEvent } from "react"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Checkbox } from "@/components/ui/checkbox"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Loader2, CheckCircle, XCircle, Download, Upload } from "lucide-react"
import {
  Settings as AppSettings,
  SettingsCreate,
  type DatabaseStats,
  type NewsletterConfigItem,
  exportNewsletterConfig,
  getBackupDownloadUrl,
  getDatabaseStats,
  importNewsletterConfig,
  updateSettings,
  testImapConnection,
} from "@/lib/api"
import { formatDateTime, isToastedError } from "@/lib/utils"
import { signalCurrentUserDetails } from "@/lib/passkeys"
import { PasskeysSection, type PasskeyServerMeta } from "./PasskeysSection"
import { toast } from "sonner"

function formatBytes(bytes: number | null): string {
  if (bytes === null || bytes < 0 || !Number.isFinite(bytes)) {
    return "Unknown"
  }
  if (bytes < 1024) {
    return `${bytes} B`
  }
  if (bytes < 1024 * 1024) {
    return `${(bytes / 1024).toFixed(1)} KB`
  }
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

function isNewsletterConfigItem(value: unknown): value is NewsletterConfigItem {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    return false
  }
  return (
    "name" in value &&
    typeof value.name === "string" &&
    "sender_emails" in value &&
    Array.isArray(value.sender_emails)
  )
}

function parseImportPayload(parsed: unknown): NewsletterConfigItem[] | null {
  let rawItems: unknown
  if (Array.isArray(parsed)) {
    rawItems = parsed
  } else if (
    parsed &&
    typeof parsed === "object" &&
    "newsletters" in parsed &&
    Array.isArray(parsed.newsletters)
  ) {
    rawItems = parsed.newsletters
  } else {
    return null
  }
  if (!Array.isArray(rawItems) || !rawItems.every(isNewsletterConfigItem)) {
    return null
  }
  return rawItems
}

function readFileText(file: File): Promise<string> {
  if (typeof file.text === "function") {
    return file.text()
  }
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(typeof reader.result === "string" ? reader.result : "")
    reader.onerror = () => reject(reader.error ?? new Error("Failed to read file."))
    reader.readAsText(file)
  })
}

const toFormState = (settings: AppSettings): SettingsCreate => ({
  imap_server: settings.imap_server,
  imap_port: settings.imap_port ?? 993,
  imap_use_starttls: settings.imap_use_starttls ?? false,
  imap_idle_enabled: settings.imap_idle_enabled ?? false,
  imap_username: settings.imap_username,
  imap_password: "",
  search_folder: settings.search_folder,
  move_to_folder: settings.move_to_folder ?? null,
  mark_as_read: settings.mark_as_read,
  email_check_interval: settings.email_check_interval,
  auto_add_new_senders: settings.auto_add_new_senders,
  auth_username: settings.auth_username ?? "",
  auth_password: "",
})

const buildSettingsPayload = (currentSettings: SettingsCreate): SettingsCreate => {
  const payload: SettingsCreate = { ...currentSettings }
  if (payload.imap_password === "") {
    delete payload.imap_password
  }
  const trimmedAuthUsername = payload.auth_username?.trim() ?? ""
  if (trimmedAuthUsername === "") {
    payload.auth_username = null
    if (payload.auth_password === "") {
      payload.auth_password = null
    }
  } else {
    payload.auth_username = trimmedAuthUsername
    if (payload.auth_password === "") {
      delete payload.auth_password
    }
  }
  return payload
}

interface SettingsDialogProps {
  settings: AppSettings
  folderOptions: string[]
  isOpen: boolean
  onOpenChange: (isOpen: boolean) => void
  onSuccess: () => void
}

export function SettingsDialog({
  settings,
  folderOptions,
  isOpen,
  onOpenChange,
  onSuccess,
}: SettingsDialogProps) {
  const [currentSettings, setCurrentSettings] = useState<SettingsCreate>(() =>
    toFormState(settings)
  )
  const [isSaving, setIsSaving] = useState(false)
  const [testConnectionStatus, setTestConnectionStatus] = useState<
    "idle" | "loading" | "success" | "error"
  >("idle")
  const [testConnectionMessage, setTestConnectionMessage] = useState("")
  const [stats, setStats] = useState<DatabaseStats | null>(null)
  const [isLoadingStats, setIsLoadingStats] = useState(isOpen)
  const [isExportingConfig, setIsExportingConfig] = useState(false)
  const [isImportingConfig, setIsImportingConfig] = useState(false)
  const [passkeyMeta, setPasskeyMeta] = useState<PasskeyServerMeta | null>(null)
  const [isEditingPasskey, setIsEditingPasskey] = useState(false)
  const [cancelPasskeyEditToken, setCancelPasskeyEditToken] = useState(0)
  const importInputRef = useRef<HTMLInputElement | null>(null)

  const isBusy = isSaving || isExportingConfig || isImportingConfig

  // Re-seed the form when the parent passes fresh settings or re-opens the dialog.
  // Done during render instead of in an effect.
  const [prevProps, setPrevProps] = useState({ settings, isOpen })
  if (prevProps.settings !== settings || prevProps.isOpen !== isOpen) {
    setPrevProps({ settings, isOpen })
    if (isOpen || prevProps.settings !== settings) {
      setCurrentSettings(toFormState(settings))
      setIsSaving(false)
      setTestConnectionStatus("idle")
      setTestConnectionMessage("")
    }
    if (isOpen && !prevProps.isOpen) {
      setStats(null)
      setIsLoadingStats(true)
      setIsExportingConfig(false)
      setIsImportingConfig(false)
      setIsEditingPasskey(false)
    }
  }

  useEffect(() => {
    if (!isOpen) return
    let active = true
    getDatabaseStats({ suppressToast: true })
      .then((data) => {
        if (!active) return
        setStats(data)
      })
      .catch((error: unknown) => {
        if (!active) return
        console.error("Failed to fetch database stats:", error)
      })
      .finally(() => {
        if (active) {
          setIsLoadingStats(false)
        }
      })
    return () => {
      active = false
    }
  }, [isOpen])

  const handleSettingsChange = <K extends keyof SettingsCreate>(
    key: K,
    value: SettingsCreate[K]
  ) => {
    setCurrentSettings((prev) => ({ ...prev, [key]: value }))
  }

  const handleSave = async () => {
    setIsSaving(true)
    try {
      const payload = buildSettingsPayload(currentSettings)
      const previousUsername = settings.auth_username?.trim() ?? ""
      const updated = await updateSettings(payload)
      const nextUsername = updated.auth_username?.trim() ?? ""
      if (passkeyMeta && nextUsername && nextUsername !== previousUsername) {
        await signalCurrentUserDetails(passkeyMeta.rpId, passkeyMeta.userId, nextUsername)
      }
      toast.success("Settings saved successfully!")
      onOpenChange(false)
      onSuccess()
    } catch (error) {
      console.error("Failed to save settings:", error)
      if (!isToastedError(error)) {
        toast.error("Failed to save settings.")
      }
    } finally {
      setIsSaving(false)
    }
  }

  const handleTestConnection = async () => {
    setTestConnectionStatus("loading")
    try {
      const payload = buildSettingsPayload(currentSettings)
      const result = await testImapConnection(payload, { suppressToast: true })
      setTestConnectionStatus("success")
      setTestConnectionMessage(result.message)
    } catch (error: unknown) {
      setTestConnectionStatus("error")
      if (error instanceof Error) {
        setTestConnectionMessage(error.message || "Connection failed")
      } else {
        setTestConnectionMessage("An unknown error occurred")
      }
    }
  }

  const handleExportConfig = async () => {
    setIsExportingConfig(true)
    try {
      const payload = await exportNewsletterConfig()
      const blob = new Blob([JSON.stringify(payload, null, 2)], {
        type: "application/json",
      })
      const url = URL.createObjectURL(blob)
      const link = document.createElement("a")
      link.href = url
      link.download = "letterfeed-config.json"
      document.body.appendChild(link)
      link.click()
      link.remove()
      URL.revokeObjectURL(url)
      toast.success(`Exported ${payload.newsletters.length} newsletter(s).`)
    } catch (error) {
      console.error("Failed to export configuration:", error)
      if (!isToastedError(error)) {
        toast.error(
          error instanceof Error ? error.message : "Failed to export configuration."
        )
      }
    } finally {
      setIsExportingConfig(false)
    }
  }

  const handleImportFileChange = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]
    event.target.value = ""
    if (!file) return

    let parsed: unknown
    try {
      const text = await readFileText(file)
      parsed = JSON.parse(text)
    } catch {
      toast.error("Invalid JSON file.")
      return
    }

    const newsletters = parseImportPayload(parsed)
    if (!newsletters) {
      toast.error(
        "Invalid config file: expected a JSON array or an object with a newsletters array."
      )
      return
    }

    setIsImportingConfig(true)
    try {
      const result = await importNewsletterConfig(newsletters, true)
      const errorSuffix =
        result.errors.length > 0
          ? `, ${result.errors.length} error(s): ${result.errors.slice(0, 2).join("; ")}`
          : ""
      const summary = `Imported ${result.created} created, ${result.skipped} skipped${errorSuffix}.`
      if (result.errors.length > 0) {
        toast.error(summary)
      } else {
        toast.success(summary)
      }
      onSuccess()
    } catch (error) {
      console.error("Failed to import configuration:", error)
      if (!isToastedError(error)) {
        toast.error(
          error instanceof Error ? error.message : "Failed to import configuration."
        )
      }
    } finally {
      setIsImportingConfig(false)
    }
  }

  return (
    <Dialog
      open={isOpen}
      onOpenChange={(open) => {
        if (!isBusy) {
          onOpenChange(open)
        }
      }}
    >
      <DialogContent
        className="sm:max-w-[600px] max-h-[90vh] overflow-y-auto"
        onEscapeKeyDown={(event) => {
          if (isEditingPasskey) {
            event.preventDefault()
            setCancelPasskeyEditToken((n) => n + 1)
          }
        }}
      >
        <DialogHeader>
          <DialogTitle>Settings</DialogTitle>
          <DialogDescription>
            Fields are locked if they are set by environment variables.
          </DialogDescription>
        </DialogHeader>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-x-8 gap-y-6 py-4">
          {/* IMAP Configuration */}
          <div className="space-y-4">
            <h3 className="text-lg font-medium">
              IMAP Configuration
            </h3>
            <div className="space-y-2">
              <Label htmlFor="imap-server">IMAP Server</Label>
              <Input
                id="imap-server"
                value={currentSettings.imap_server}
                onChange={(e) =>
                  handleSettingsChange("imap_server", e.target.value)
                }
                placeholder="imap.gmail.com"
                disabled={isSaving || settings.locked_fields.includes("imap_server")}
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="imap-port">IMAP Port</Label>
              <Input
                id="imap-port"
                type="number"
                min={1}
                max={65535}
                value={currentSettings.imap_port ?? 993}
                onChange={(e) => {
                  const parsed = Number.parseInt(e.target.value, 10)
                  handleSettingsChange("imap_port", Number.isNaN(parsed) ? 993 : parsed)
                }}
                placeholder="993"
                aria-describedby="imap-port-hint"
                disabled={isSaving || settings.locked_fields.includes("imap_port")}
              />
              <p id="imap-port-hint" className="text-xs text-muted-foreground">
                993 (SSL) / 143 (STARTTLS)
              </p>
            </div>
            <div className="flex items-center space-x-2">
              <Checkbox
                id="imap-use-starttls"
                checked={currentSettings.imap_use_starttls ?? false}
                onCheckedChange={(checked) =>
                  handleSettingsChange("imap_use_starttls", !!checked)
                }
                disabled={isSaving || settings.locked_fields.includes("imap_use_starttls")}
              />
              <Label htmlFor="imap-use-starttls" className="text-sm font-normal">
                Use STARTTLS
              </Label>
            </div>
            <div className="flex items-center space-x-2">
              <Checkbox
                id="imap_idle_enabled"
                checked={currentSettings.imap_idle_enabled ?? false}
                onCheckedChange={(checked) =>
                  handleSettingsChange("imap_idle_enabled", !!checked)
                }
                disabled={isSaving || settings.locked_fields.includes("imap_idle_enabled")}
              />
              <Label htmlFor="imap_idle_enabled" className="text-sm font-normal">
                Enable IMAP IDLE (instant push)
              </Label>
            </div>
            <div className="space-y-2">
              <Label htmlFor="imap-username">IMAP Username</Label>
              <Input
                id="imap-username"
                value={currentSettings.imap_username}
                onChange={(e) =>
                  handleSettingsChange("imap_username", e.target.value)
                }
                placeholder="your-email@gmail.com"
                disabled={isSaving || settings.locked_fields.includes("imap_username")}
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="imap-password">IMAP Password</Label>
              <Input
                id="imap-password"
                type="password"
                value={currentSettings.imap_password ?? ""}
                onChange={(e) =>
                  handleSettingsChange("imap_password", e.target.value)
                }
                placeholder="Your password or app password"
                disabled={isSaving || settings.locked_fields.includes("imap_password")}
              />
            </div>
            <div className="pt-2">
              <Button
                type="button"
                onClick={handleTestConnection}
                disabled={isSaving || testConnectionStatus === "loading"}
                variant="outline"
                size="sm"
              >
                {testConnectionStatus === "loading" && (
                  <Loader2 className="w-4 h-4 mr-2 motion-safe:animate-spin" />
                )}
                Test Connection
              </Button>
              {testConnectionStatus !== "idle" && (
                <div
                  data-testid="connection-status"
                  role="status"
                  aria-live="polite"
                  className={`mt-2 flex items-center text-sm ${
                    testConnectionStatus === "success"
                      ? "text-green-600 dark:text-green-400"
                      : "text-red-600 dark:text-red-400"
                  }`}
                >
                  {testConnectionStatus === "success" && (
                    <CheckCircle className="w-4 h-4 mr-2 shrink-0" />
                  )}
                  {testConnectionStatus === "error" && (
                    <XCircle className="w-4 h-4 mr-2 shrink-0" />
                  )}
                  {testConnectionMessage}
                </div>
              )}
            </div>
          </div>

          {/* Email Processing */}
          <div className="space-y-4">
            <h3 className="text-lg font-medium">
              Email Processing
            </h3>
            <div className="space-y-2">
              <Label htmlFor="search-folder">Folder to Search</Label>
              <Select
                value={currentSettings.search_folder}
                onValueChange={(value) =>
                  handleSettingsChange("search_folder", value)
                }
                disabled={isSaving || settings.locked_fields.includes("search_folder")}
              >
                <SelectTrigger id="search-folder">
                  <SelectValue placeholder="Select folder" />
                </SelectTrigger>
                <SelectContent>
                  {folderOptions.map((folder) => (
                    <SelectItem key={folder} value={folder}>
                      {folder}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-2">
              <Label htmlFor="move-folder">Move to Folder</Label>
              <Select
                value={currentSettings.move_to_folder || "None"}
                onValueChange={(value) =>
                  handleSettingsChange(
                    "move_to_folder",
                    value === "None" ? null : value
                  )
                }
                disabled={isSaving || settings.locked_fields.includes("move_to_folder")}
              >
                <SelectTrigger id="move-folder">
                  <SelectValue placeholder="Select folder or leave empty" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="None">Auto-detect Archive (Default)</SelectItem>
                  {folderOptions.map((folder) => (
                    <SelectItem key={folder} value={folder}>
                      {folder}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-2">
              <Label htmlFor="check-interval">Check Interval (minutes)</Label>
              <Input
                id="check-interval"
                type="number"
                min="1"
                max="1440"
                value={currentSettings.email_check_interval}
                onChange={(e) =>
                  handleSettingsChange(
                    "email_check_interval",
                    Number.parseInt(e.target.value) || 15
                  )
                }
                placeholder="15"
                disabled={isSaving || settings.locked_fields.includes("email_check_interval")}
              />
            </div>
            <div className="flex items-center space-x-2 pt-2">
              <Checkbox
                id="mark-read"
                checked={currentSettings.mark_as_read}
                onCheckedChange={(checked) =>
                  handleSettingsChange("mark_as_read", !!checked)
                }
                disabled={isSaving || settings.locked_fields.includes("mark_as_read")}
              />
              <Label htmlFor="mark-read" className="text-sm font-normal">
                Mark emails as read
              </Label>
            </div>
            <div className="flex items-center space-x-2">
              <Checkbox
                id="auto-add"
                checked={currentSettings.auto_add_new_senders}
                onCheckedChange={(checked) =>
                  handleSettingsChange("auto_add_new_senders", !!checked)
                }
                disabled={isSaving || settings.locked_fields.includes("auto_add_new_senders")}
              />
              <Label htmlFor="auto-add" className="text-sm font-normal">
                Auto-add new senders
              </Label>
            </div>
          </div>

          {/* Authentication */}
          <div className="space-y-4 md:col-span-2 border-t pt-4">
            <h3 className="text-lg font-medium">Authentication</h3>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div className="space-y-2">
                <Label htmlFor="auth-username">Auth Username</Label>
                <Input
                  id="auth-username"
                  value={currentSettings.auth_username ?? ""}
                  onChange={(e) =>
                    handleSettingsChange("auth_username", e.target.value)
                  }
                  placeholder="Leave empty to disable auth"
                  autoComplete="off"
                  disabled={isSaving || settings.locked_fields.includes("auth_username")}
                />
              </div>
              <div className="space-y-2">
                <Label htmlFor="auth-password">Auth Password</Label>
                <Input
                  id="auth-password"
                  type="password"
                  value={currentSettings.auth_password ?? ""}
                  onChange={(e) =>
                    handleSettingsChange("auth_password", e.target.value)
                  }
                  placeholder={
                    currentSettings.auth_username
                      ? "Leave blank to keep existing"
                      : "Set password"
                  }
                  autoComplete="new-password"
                  disabled={isSaving || settings.locked_fields.includes("auth_password")}
                />
              </div>
            </div>
            <PasskeysSection
              isOpen={isOpen}
              isAuthConfigured={Boolean(settings.auth_username?.trim())}
              disabled={isBusy}
              onMetaLoaded={setPasskeyMeta}
              onEditingChange={setIsEditingPasskey}
              cancelEditToken={cancelPasskeyEditToken}
            />
          </div>

          {/* Backup & Storage */}
          <div className="space-y-4 md:col-span-2 border-t pt-4">
            <h3 className="text-lg font-medium">Backup &amp; Storage</h3>

            {isLoadingStats ? (
              <div className="flex items-center gap-2 text-xs text-muted-foreground">
                <Loader2 className="w-3.5 h-3.5 motion-safe:animate-spin" />
                <span>Loading storage statistics...</span>
              </div>
            ) : stats ? (
              <dl className="grid grid-cols-2 sm:grid-cols-3 gap-3 rounded-md border border-border bg-muted/30 p-3 text-xs">
                <div>
                  <dt className="text-muted-foreground">Database Size</dt>
                  <dd className="font-medium text-foreground mt-0.5">
                    {formatBytes(stats.database_size_bytes)}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground">Newsletters</dt>
                  <dd className="font-medium text-foreground mt-0.5">
                    {stats.active_newsletters} active / {stats.paused_newsletters} paused
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground">Total Entries</dt>
                  <dd className="font-medium text-foreground mt-0.5">
                    {stats.total_entries}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground">Oldest Entry</dt>
                  <dd className="font-medium text-foreground mt-0.5">
                    {stats.oldest_entry_at ? formatDateTime(stats.oldest_entry_at) : "None"}
                  </dd>
                </div>
                <div>
                  <dt className="text-muted-foreground">Retention</dt>
                  <dd className="font-medium text-foreground mt-0.5">
                    {stats.feed_retention_days != null
                      ? `${stats.feed_retention_days} days`
                      : "Unlimited"}
                  </dd>
                </div>
              </dl>
            ) : (
              <p className="text-xs text-muted-foreground">
                Storage statistics are currently unavailable.
              </p>
            )}

            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
              <p className="text-sm text-muted-foreground">
                Download a consistent SQLite snapshot of your newsletters, entries, and settings.
              </p>
              <Button asChild variant="outline" size="sm" className="shrink-0 self-start sm:self-auto">
                <a href={getBackupDownloadUrl()} download>
                  <Download className="w-4 h-4 mr-2" />
                  Download Database Backup
                </a>
              </Button>
            </div>

            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
              <p className="text-sm text-muted-foreground">
                Export or import newsletter definitions as JSON without entry history.
              </p>
              <div className="flex flex-wrap items-center gap-2 shrink-0 self-start sm:self-auto">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={handleExportConfig}
                  disabled={isBusy}
                >
                  <Download className="w-4 h-4 mr-2" />
                  {isExportingConfig ? "Exporting..." : "Export Config (JSON)"}
                </Button>
                <input
                  ref={importInputRef}
                  type="file"
                  accept="application/json,.json"
                  onChange={handleImportFileChange}
                  className="hidden"
                  data-testid="import-config-input"
                />
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => importInputRef.current?.click()}
                  disabled={isBusy}
                >
                  <Upload className="w-4 h-4 mr-2" />
                  {isImportingConfig ? "Importing..." : "Import Config (JSON)"}
                </Button>
              </div>
            </div>
          </div>
        </div>
        <DialogFooter>
          <Button
            type="button"
            variant="outline"
            onClick={() => onOpenChange(false)}
            disabled={isBusy}
          >
            Cancel
          </Button>
          <Button type="button" onClick={handleSave} disabled={isBusy}>
            {isSaving ? "Saving..." : "Save Settings"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
