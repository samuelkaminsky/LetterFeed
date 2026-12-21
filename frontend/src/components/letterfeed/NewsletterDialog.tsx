import { useState } from "react"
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
import { Plus, RefreshCw } from "lucide-react"
import {
  Newsletter,
  type NewsletterCreate,
  backfillNewsletter,
  reprocessNewsletter,
  createNewsletter,
  updateNewsletter,
  deleteNewsletter,
  rotateNewsletterId,
} from "@/lib/api"
import { Checkbox } from "@/components/ui/checkbox"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { isToastedError, isValidEmail, isValidHttpUrl, normalizeTags } from "@/lib/utils"
import { toast } from "sonner"

type MarkAsReadOption = "default" | "true" | "false"

interface NewsletterDialogProps {
  newsletter?: Newsletter | null
  initialValues?: Partial<NewsletterCreate> | null
  isOpen: boolean
  folderOptions: string[]
  isAuthEnabled?: boolean
  onOpenChange: (isOpen: boolean) => void
  onSuccess: () => void
  onBackfillSuccess?: () => void
  onReprocessSuccess?: () => void
}

const toMarkAsReadOption = (value?: boolean | null): MarkAsReadOption => {
  if (value === true) return "true"
  if (value === false) return "false"
  return "default"
}

const getInitialState = (
  newsletter: Newsletter | null | undefined,
  initialValues?: Partial<NewsletterCreate> | null
) => {
  if (newsletter) {
    return {
      name: newsletter.name,
      slug: newsletter.slug || "",
      is_active: newsletter.is_active,
      emails: newsletter.senders.length > 0 ? newsletter.senders.map((s) => s.email) : [""],
      search_folder: newsletter.search_folder || "",
      move_to_folder: newsletter.move_to_folder || "",
      mark_as_read: toMarkAsReadOption(newsletter.mark_as_read),
      keep_in_folder: Boolean(newsletter.keep_in_folder),
      extract_content: newsletter.extract_content,
      tags: newsletter.tags ? newsletter.tags.join(", ") : "",
      subject_filter: newsletter.subject_filter || "",
      list_id_filter: newsletter.list_id_filter || "",
      icon_url: newsletter.icon_url || "",
      strip_after_text: newsletter.strip_after_text || "",
      subject_strip_prefix: newsletter.subject_strip_prefix || "",
    }
  }
  return {
    name: initialValues?.name ?? "",
    slug: initialValues?.slug ?? "",
    is_active: initialValues?.is_active ?? true,
    emails:
      initialValues?.sender_emails && initialValues.sender_emails.length > 0
        ? [...initialValues.sender_emails]
        : [""],
    search_folder: initialValues?.search_folder ?? "",
    move_to_folder: initialValues?.move_to_folder ?? "",
    mark_as_read: toMarkAsReadOption(initialValues?.mark_as_read),
    keep_in_folder: Boolean(initialValues?.keep_in_folder),
    extract_content: Boolean(initialValues?.extract_content),
    tags: initialValues?.tags ? initialValues.tags.join(", ") : "",
    subject_filter: initialValues?.subject_filter ?? "",
    list_id_filter: initialValues?.list_id_filter ?? "",
    icon_url: initialValues?.icon_url ?? "",
    strip_after_text: initialValues?.strip_after_text ?? "",
    subject_strip_prefix: initialValues?.subject_strip_prefix ?? "",
  }
}

export function NewsletterDialog({
  newsletter,
  initialValues,
  isOpen,
  folderOptions,
  isAuthEnabled = true,
  onOpenChange,
  onSuccess,
  onBackfillSuccess,
  onReprocessSuccess,
}: NewsletterDialogProps) {
  const isEditMode = !!newsletter
  const [formData, setFormData] = useState(() => getInitialState(newsletter, initialValues))
  const [isSubmitting, setIsSubmitting] = useState(false)
  const [isConfirmingDelete, setIsConfirmingDelete] = useState(false)
  const [isConfirmingRotate, setIsConfirmingRotate] = useState(false)
  const [isRotating, setIsRotating] = useState(false)
  const [backfillDays, setBackfillDays] = useState("7")
  const [backfillLimit, setBackfillLimit] = useState("10")
  const [isBackfilling, setIsBackfilling] = useState(false)
  const [reprocessDays, setReprocessDays] = useState("30")
  const [reprocessLimit, setReprocessLimit] = useState("25")
  const [isReprocessing, setIsReprocessing] = useState(false)
  const [touchedEmails, setTouchedEmails] = useState<boolean[]>([])

  const isBusy = isSubmitting || isRotating || isBackfilling || isReprocessing

  // Reset the form whenever the dialog opens or the edited newsletter / prefill changes.
  // Done during render (React's "adjusting state on prop change" pattern)
  // rather than in an effect, which would render a stale frame first.
  const [prevProps, setPrevProps] = useState({ isOpen, newsletter, initialValues })
  if (
    prevProps.isOpen !== isOpen ||
    prevProps.newsletter !== newsletter ||
    prevProps.initialValues !== initialValues
  ) {
    setPrevProps({ isOpen, newsletter, initialValues })
    if (isOpen) {
      setFormData(getInitialState(newsletter, initialValues))
      setIsConfirmingDelete(false)
      setIsConfirmingRotate(false)
      setIsSubmitting(false)
      setIsRotating(false)
      setBackfillDays("7")
      setBackfillLimit("10")
      setIsBackfilling(false)
      setReprocessDays("30")
      setReprocessLimit("25")
      setIsReprocessing(false)
      setTouchedEmails([])
    }
  }

  const handleEmailChange = (index: number, value: string) => {
    setFormData((prev) => ({
      ...prev,
      emails: prev.emails.map((email, i) => (i === index ? value : email)),
    }))
  }

  const handleEmailBlur = (index: number) => {
    setTouchedEmails((prev) => {
      const next = [...prev]
      next[index] = true
      return next
    })
  }

  const handleAddEmail = () => {
    setFormData((prev) => ({
      ...prev,
      emails: [...prev.emails, ""],
    }))
    setTouchedEmails((prev) => [...prev, false])
  }

  const handleRemoveEmail = (index: number) => {
    setFormData((prev) => ({
      ...prev,
      emails: prev.emails.filter((_, i) => i !== index),
    }))
    setTouchedEmails((prev) => prev.filter((_, i) => i !== index))
  }

  const handleSubmit = async () => {
    if (!formData.name.trim()) {
      toast.error("Please enter a newsletter name.")
      return
    }

    const trimmedEntries = formData.emails.map((email) => email.trim())
    const nonEmptyEmails = trimmedEntries.filter((email) => email.length > 0)

    if (nonEmptyEmails.length === 0) {
      toast.error("Please enter at least one valid email address.")
      return
    }

    const invalidEmails = nonEmptyEmails.filter((email) => !isValidEmail(email))
    if (invalidEmails.length > 0) {
      setTouchedEmails(trimmedEntries.map((email) => email.length > 0 && !isValidEmail(email)))
      toast.error(`Please enter valid email address(es): ${invalidEmails.join(", ")}`)
      return
    }

    const seenEmails = new Set<string>()
    const uniqueEmails: string[] = []
    for (const email of nonEmptyEmails) {
      const normalized = email.toLowerCase()
      if (!seenEmails.has(normalized)) {
        seenEmails.add(normalized)
        uniqueEmails.push(email)
      }
    }

    const trimmedIconUrl = formData.icon_url.trim()
    if (trimmedIconUrl && (trimmedIconUrl.length > 500 || !isValidHttpUrl(trimmedIconUrl))) {
      toast.error("Feed Icon URL must be a valid http:// or https:// URL (max 500 characters).")
      return
    }

    const markAsReadValue =
      formData.mark_as_read === "true"
        ? true
        : formData.mark_as_read === "false"
          ? false
          : null

    const payload = {
      name: formData.name.trim(),
      slug: formData.slug.trim() || null,
      is_active: formData.is_active,
      sender_emails: uniqueEmails,
      search_folder: formData.search_folder || null,
      move_to_folder: formData.keep_in_folder ? null : formData.move_to_folder || null,
      mark_as_read: markAsReadValue,
      keep_in_folder: formData.keep_in_folder,
      extract_content: formData.extract_content,
      tags: normalizeTags(formData.tags.split(",")),
      subject_filter: formData.subject_filter.trim() || null,
      list_id_filter: formData.list_id_filter.trim() || null,
      icon_url: trimmedIconUrl || null,
      strip_after_text: formData.strip_after_text.trim() || null,
      subject_strip_prefix: formData.subject_strip_prefix.trim() || null,
    }

    setIsSubmitting(true)
    try {
      if (isEditMode) {
        await updateNewsletter(newsletter.id, payload)
      } else {
        await createNewsletter(payload)
      }
      onOpenChange(false)
      onSuccess()
    } catch (error) {
      console.error(`Failed to ${isEditMode ? "update" : "create"} newsletter:`, error)
    } finally {
      setIsSubmitting(false)
    }
  }

  const handleDelete = async () => {
    if (!isEditMode) return
    setIsSubmitting(true)
    try {
      await deleteNewsletter(newsletter.id)
      onOpenChange(false)
      onSuccess()
    } catch (error) {
      console.error("Failed to delete newsletter:", error)
    } finally {
      setIsSubmitting(false)
    }
  }

  const handleBackfill = async () => {
    if (!isEditMode) return
    const parsedDays = backfillDays.trim() === "" ? Number.NaN : Number(backfillDays)
    const parsedLimit = backfillLimit.trim() === "" ? Number.NaN : Number(backfillLimit)
    if (!Number.isInteger(parsedDays) || parsedDays < 1 || parsedDays > 90) {
      toast.error("Days must be a whole number between 1 and 90.")
      return
    }
    if (!Number.isInteger(parsedLimit) || parsedLimit < 1 || parsedLimit > 50) {
      toast.error("Max emails must be a whole number between 1 and 50.")
      return
    }

    setIsBackfilling(true)
    try {
      const result = await backfillNewsletter(newsletter.id, {
        days: parsedDays,
        limit: parsedLimit,
      })
      toast.success(
        `Backfill complete: checked ${result.checked}, ingested ${result.ingested}, skipped ${result.skipped_existing} existing.`
      )
      if (onBackfillSuccess) {
        onBackfillSuccess()
      } else {
        onSuccess()
      }
    } catch (error) {
      console.error("Failed to backfill newsletter emails:", error)
      if (!isToastedError(error)) {
        toast.error(error instanceof Error ? error.message : "Failed to backfill emails.")
      }
    } finally {
      setIsBackfilling(false)
    }
  }

  const handleReprocess = async () => {
    if (!isEditMode) return
    const parsedDays = reprocessDays.trim() === "" ? Number.NaN : Number(reprocessDays)
    const parsedLimit = reprocessLimit.trim() === "" ? Number.NaN : Number(reprocessLimit)
    if (!Number.isInteger(parsedDays) || parsedDays < 1 || parsedDays > 90) {
      toast.error("Reprocess days must be a whole number between 1 and 90.")
      return
    }
    if (!Number.isInteger(parsedLimit) || parsedLimit < 1 || parsedLimit > 100) {
      toast.error("Reprocess max emails must be a whole number between 1 and 100.")
      return
    }

    setIsReprocessing(true)
    try {
      const result = await reprocessNewsletter(newsletter.id, {
        days: parsedDays,
        limit: parsedLimit,
      })
      toast.success(
        `Reprocess complete: updated ${result.updated}, added ${result.ingested} (checked ${result.checked}).`
      )
      if (onReprocessSuccess) {
        onReprocessSuccess()
      } else if (onBackfillSuccess) {
        onBackfillSuccess()
      } else {
        onSuccess()
      }
    } catch (error) {
      console.error("Failed to reprocess newsletter feed:", error)
      if (!isToastedError(error)) {
        toast.error(error instanceof Error ? error.message : "Failed to reprocess feed.")
      }
    } finally {
      setIsReprocessing(false)
    }
  }

  const handleRotateFeedUrl = async () => {
    if (!isEditMode) return
    setIsRotating(true)
    try {
      await rotateNewsletterId(newsletter.id)
      toast.success("Feed URL rotated!")
      setIsConfirmingRotate(false)
      onOpenChange(false)
      onSuccess()
    } catch (error) {
      console.error("Failed to rotate newsletter feed URL:", error)
      if (!isToastedError(error)) {
        toast.error(error instanceof Error ? error.message : "Failed to rotate feed URL.")
      }
    } finally {
      setIsRotating(false)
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
      <DialogContent className="sm:max-w-[460px] max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{isEditMode ? "Edit" : "Register New"} Newsletter</DialogTitle>
          <DialogDescription>
            {isEditMode ? `Update the details for ${newsletter.name}.` : "Add a new newsletter."}
          </DialogDescription>
        </DialogHeader>
        <div className="grid gap-4 py-4">
          <div className="space-y-2">
            <Label htmlFor="name">Newsletter Name</Label>
            <Input
              id="name"
              value={formData.name}
              onChange={(e) => setFormData((prev) => ({ ...prev, name: e.target.value }))}
              placeholder="Enter newsletter name"
              disabled={isBusy}
            />
          </div>

          <div className="space-y-2">
            <Label htmlFor="slug">Custom URL</Label>
            <Input
              id="slug"
              value={formData.slug}
              onChange={(e) => setFormData((prev) => ({ ...prev, slug: e.target.value }))}
              placeholder="my-custom-url"
              aria-describedby={isAuthEnabled ? "slug-auth-note" : undefined}
              disabled={isBusy}
            />
            {isAuthEnabled && (
              <p id="slug-auth-note" className="text-xs text-muted-foreground">
                Custom slug URLs are disabled when authentication is enabled; feed links use the newsletter ID.
              </p>
            )}
          </div>

          <div className="space-y-2">
            <Label htmlFor="tags">Tags (comma-separated)</Label>
            <Input
              id="tags"
              value={formData.tags}
              onChange={(e) => setFormData((prev) => ({ ...prev, tags: e.target.value }))}
              placeholder="tech, weekly"
              disabled={isBusy}
            />
          </div>

          <div className="space-y-2">
            <Label htmlFor="search_folder">Folder to Search</Label>
            <Select
              value={formData.search_folder || "None"}
              onValueChange={(value) =>
                setFormData((prev) => ({ ...prev, search_folder: value === "None" ? "" : value }))
              }
              disabled={isBusy}
            >
              <SelectTrigger id="search_folder">
                <SelectValue placeholder="Select folder or leave empty" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="None">Default (use global setting)</SelectItem>
                {folderOptions.map((folder) => (
                  <SelectItem key={folder} value={folder}>
                    {folder}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <div className="space-y-2">
            <Label htmlFor="move_to_folder">Move To Folder</Label>
            <Select
              value={formData.move_to_folder || "None"}
              onValueChange={(value) =>
                setFormData((prev) => ({ ...prev, move_to_folder: value === "None" ? "" : value }))
              }
              disabled={isBusy || formData.keep_in_folder}
            >
              <SelectTrigger id="move_to_folder">
                <SelectValue placeholder="Select folder or leave empty" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="None">Default (use global setting)</SelectItem>
                {folderOptions.map((folder) => (
                  <SelectItem key={folder} value={folder}>
                    {folder}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <div className="flex items-center space-x-2">
            <Checkbox
              id="keep-in-folder"
              checked={formData.keep_in_folder}
              onCheckedChange={(checked) =>
                setFormData((prev) => ({ ...prev, keep_in_folder: !!checked }))
              }
              disabled={isBusy}
            />
            <Label htmlFor="keep-in-folder">
              Keep in search folder (do not archive/move)
            </Label>
          </div>

          <div className="space-y-2">
            <Label htmlFor="mark_as_read">Mark as Read</Label>
            <Select
              value={formData.mark_as_read}
              onValueChange={(value) => {
                if (value === "default" || value === "true" || value === "false") {
                  setFormData((prev) => ({ ...prev, mark_as_read: value }))
                }
              }}
              disabled={isBusy}
            >
              <SelectTrigger id="mark_as_read">
                <SelectValue placeholder="Default (use global setting)" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="default">Default (use global setting)</SelectItem>
                <SelectItem value="true">Always mark as read</SelectItem>
                <SelectItem value="false">Leave unread</SelectItem>
              </SelectContent>
            </Select>
          </div>

          <div className="space-y-2">
            <Label>Email Addresses</Label>
            {formData.emails.map((email, index) => {
              const trimmed = email.trim()
              const showEmailError =
                Boolean(touchedEmails[index]) && trimmed.length > 0 && !isValidEmail(trimmed)
              const errorId = `newsletter-email-error-${index}`
              return (
                <div key={index} className="space-y-1">
                  <div className="flex gap-2">
                    <Input
                      value={email}
                      onChange={(e) => handleEmailChange(index, e.target.value)}
                      onBlur={() => handleEmailBlur(index)}
                      placeholder="newsletter@example.com or *@example.com"
                      type="text"
                      aria-invalid={showEmailError}
                      aria-describedby={showEmailError ? errorId : undefined}
                      disabled={isBusy}
                    />
                    {formData.emails.length > 1 && (
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        onClick={() => handleRemoveEmail(index)}
                        disabled={isBusy}
                      >
                        Remove
                      </Button>
                    )}
                  </div>
                  {showEmailError && (
                    <p id={errorId} className="text-xs text-destructive">
                      Enter a valid email address or wildcard pattern (for example, newsletter@example.com or *@example.com).
                    </p>
                  )}
                </div>
              )
            })}
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={handleAddEmail}
              className="w-full bg-transparent"
              disabled={isBusy}
            >
              <Plus className="w-4 h-4 mr-2" />
              Add Another Email
            </Button>
          </div>

          <div className="space-y-2">
            <Label htmlFor="subject_filter">Subject Filter (optional)</Label>
            <Input
              id="subject_filter"
              value={formData.subject_filter}
              onChange={(e) => setFormData((prev) => ({ ...prev, subject_filter: e.target.value }))}
              placeholder="e.g. Weekly Digest"
              disabled={isBusy}
            />
          </div>

          <div className="space-y-2">
            <Label htmlFor="list_id_filter">List-ID Filter (optional)</Label>
            <Input
              id="list_id_filter"
              value={formData.list_id_filter}
              onChange={(e) => setFormData((prev) => ({ ...prev, list_id_filter: e.target.value }))}
              placeholder="e.g. news.example.com"
              disabled={isBusy}
            />
          </div>

          <div className="space-y-2">
            <Label htmlFor="icon_url">Feed Icon URL (optional)</Label>
            <Input
              id="icon_url"
              type="url"
              value={formData.icon_url}
              onChange={(e) => setFormData((prev) => ({ ...prev, icon_url: e.target.value }))}
              placeholder="https://example.com/favicon.ico"
              maxLength={500}
              disabled={isBusy}
            />
          </div>

          <div className="space-y-2">
            <Label htmlFor="strip_after_text">Footer Cutoff Text (optional)</Label>
            <Input
              id="strip_after_text"
              value={formData.strip_after_text}
              onChange={(e) => setFormData((prev) => ({ ...prev, strip_after_text: e.target.value }))}
              placeholder="e.g. Forwarded this email?"
              maxLength={200}
              aria-describedby="strip-after-text-hint"
              disabled={isBusy}
            />
            <p id="strip-after-text-hint" className="text-xs text-muted-foreground">
              Content from this phrase onward is stripped from each entry.
            </p>
          </div>

          <div className="space-y-2">
            <Label htmlFor="subject_strip_prefix">Subject Prefix to Strip (optional)</Label>
            <Input
              id="subject_strip_prefix"
              value={formData.subject_strip_prefix}
              onChange={(e) => setFormData((prev) => ({ ...prev, subject_strip_prefix: e.target.value }))}
              placeholder="e.g. [Weekly Digest]"
              maxLength={120}
              aria-describedby="subject-strip-prefix-hint"
              disabled={isBusy}
            />
            <p id="subject-strip-prefix-hint" className="text-xs text-muted-foreground">
              Leading prefix is trimmed from entry titles.
            </p>
          </div>

          <div className="flex items-center space-x-2">
            <Checkbox
              id="is-active"
              checked={formData.is_active}
              onCheckedChange={(checked) =>
                setFormData((prev) => ({ ...prev, is_active: !!checked }))
              }
              disabled={isBusy}
            />
            <Label htmlFor="is-active">Active (check for new emails)</Label>
          </div>

          <div className="flex items-center space-x-2">
            <Checkbox
              id="extract-content"
              checked={formData.extract_content}
              onCheckedChange={(checked) =>
                setFormData((prev) => ({ ...prev, extract_content: !!checked }))
              }
              disabled={isBusy}
            />
            <Label htmlFor="extract-content">Extract main content from emails</Label>
          </div>

          {isEditMode && (
            <div className="space-y-2 border-t border-border pt-3">
              <div className="space-y-1">
                <h4 className="text-sm font-medium">Backfill Recent Emails</h4>
                <p className="text-xs text-muted-foreground">
                  Re-scan your mailbox to import recent missed issues for this newsletter.
                </p>
              </div>
              <div className="flex flex-wrap items-end gap-2">
                <div className="space-y-1 w-24">
                  <Label htmlFor="backfill-days" className="text-xs">
                    Days
                  </Label>
                  <Input
                    id="backfill-days"
                    type="number"
                    min={1}
                    max={90}
                    value={backfillDays}
                    onChange={(e) => setBackfillDays(e.target.value)}
                    disabled={isBusy}
                    className="h-8 text-xs"
                  />
                </div>
                <div className="space-y-1 w-28">
                  <Label htmlFor="backfill-limit" className="text-xs">
                    Max Emails
                  </Label>
                  <Input
                    id="backfill-limit"
                    type="number"
                    min={1}
                    max={50}
                    value={backfillLimit}
                    onChange={(e) => setBackfillLimit(e.target.value)}
                    disabled={isBusy}
                    className="h-8 text-xs"
                  />
                </div>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={handleBackfill}
                  disabled={isBusy}
                  className="h-8 text-xs ml-auto"
                >
                  {isBackfilling ? "Backfilling..." : "Backfill Recent Emails"}
                </Button>
              </div>
            </div>
          )}

          {isEditMode && (
            <div className="space-y-2 border-t border-border pt-3">
              <div className="space-y-1">
                <h4 className="text-sm font-medium">Reprocess Feed from IMAP</h4>
                <p className="text-xs text-muted-foreground">
                  Re-fetch recent emails from your search and archive folders to rebuild existing entries with current settings and import missing ones.
                </p>
              </div>
              <div className="flex flex-wrap items-end gap-2">
                <div className="space-y-1 w-28">
                  <Label htmlFor="reprocess-days" className="text-xs">
                    Reprocess Days
                  </Label>
                  <Input
                    id="reprocess-days"
                    type="number"
                    min={1}
                    max={90}
                    value={reprocessDays}
                    onChange={(e) => setReprocessDays(e.target.value)}
                    disabled={isBusy}
                    className="h-8 text-xs"
                  />
                </div>
                <div className="space-y-1 w-32">
                  <Label htmlFor="reprocess-limit" className="text-xs">
                    Reprocess Max Emails
                  </Label>
                  <Input
                    id="reprocess-limit"
                    type="number"
                    min={1}
                    max={100}
                    value={reprocessLimit}
                    onChange={(e) => setReprocessLimit(e.target.value)}
                    disabled={isBusy}
                    className="h-8 text-xs"
                  />
                </div>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={handleReprocess}
                  disabled={isBusy}
                  className="h-8 text-xs ml-auto"
                >
                  <RefreshCw className="w-3.5 h-3.5 mr-1.5" />
                  {isReprocessing ? "Reprocessing..." : "Reprocess Feed"}
                </Button>
              </div>
            </div>
          )}

          {isEditMode && (
            <div className="space-y-2 border-t border-border pt-3">
              {isConfirmingRotate ? (
                <div className="flex flex-col gap-2">
                  <span className="text-xs font-medium text-destructive" role="status">
                    Rotate feed URL for &ldquo;{newsletter.name}&rdquo;? The old link will stop working.
                  </span>
                  <div className="flex gap-2">
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={() => setIsConfirmingRotate(false)}
                      disabled={isBusy}
                      autoFocus
                    >
                      Cancel Rotate
                    </Button>
                    <Button
                      type="button"
                      variant="destructive"
                      size="sm"
                      onClick={handleRotateFeedUrl}
                      disabled={isBusy}
                    >
                      {isRotating ? "Rotating..." : "Confirm Rotate"}
                    </Button>
                  </div>
                </div>
              ) : (
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs text-muted-foreground">
                    Regenerate the secret feed URL ID.
                  </span>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={() => setIsConfirmingRotate(true)}
                    disabled={isBusy}
                  >
                    <RefreshCw className="w-3.5 h-3.5 mr-1.5" />
                    Rotate Feed URL
                  </Button>
                </div>
              )}
            </div>
          )}
        </div>
        <DialogFooter className={isEditMode ? "sm:justify-between" : ""}>
          {isEditMode && !isConfirmingDelete && (
            <Button
              type="button"
              variant="destructive"
              onClick={() => setIsConfirmingDelete(true)}
              disabled={isBusy}
            >
              Delete Newsletter
            </Button>
          )}
          {isEditMode && isConfirmingDelete ? (
            <div className="flex w-full flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
              <span className="text-sm text-destructive font-medium" role="status">
                Delete &ldquo;{newsletter.name}&rdquo;?
              </span>
              <div className="flex gap-2">
                <Button
                  type="button"
                  variant="outline"
                  onClick={() => setIsConfirmingDelete(false)}
                  disabled={isBusy}
                  autoFocus
                >
                  Cancel Confirm
                </Button>
                <Button
                  type="button"
                  variant="destructive"
                  onClick={handleDelete}
                  disabled={isBusy}
                >
                  {isSubmitting ? "Deleting..." : "Confirm Delete"}
                </Button>
              </div>
            </div>
          ) : (
            <div className="flex gap-2">
              <Button
                type="button"
                variant="outline"
                onClick={() => onOpenChange(false)}
                disabled={isBusy}
              >
                Cancel
              </Button>
              <Button type="button" onClick={handleSubmit} disabled={isBusy}>
                {isSubmitting
                  ? isEditMode
                    ? "Saving..."
                    : "Registering..."
                  : isEditMode
                    ? "Save Changes"
                    : "Register Newsletter"}
              </Button>
            </div>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
