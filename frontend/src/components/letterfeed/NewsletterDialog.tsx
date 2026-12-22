import { useState } from "react"
import { ExternalLink } from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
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
import {
  type Newsletter,
  type NewsletterCreate,
  createNewsletter,
  updateNewsletter,
} from "@/lib/api"
import { NewsletterCleanupSection } from "./newsletter-dialog/NewsletterCleanupSection"
import {
  NewsletterDangerSection,
  NewsletterDeleteFooter,
} from "./newsletter-dialog/NewsletterDangerSection"
import { NewsletterFolderOverrides } from "./newsletter-dialog/NewsletterFolderOverrides"
import { NewsletterImapActionsSection } from "./newsletter-dialog/NewsletterImapActionsSection"
import { NewsletterSendersField } from "./newsletter-dialog/NewsletterSendersField"
import {
  type BusyAction,
  type NewsletterFormData,
  getInitialFormState,
  isSafeUnsubscribeUrl,
  validateAndBuildNewsletterPayload,
} from "./newsletter-dialog/types"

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
  const isEditMode = Boolean(newsletter)
  const [sessionId, setSessionId] = useState(0)
  const [formData, setFormData] = useState<NewsletterFormData>(() =>
    getInitialFormState(newsletter, initialValues)
  )
  const [busyAction, setBusyAction] = useState<BusyAction>(null)
  const [isConfirmingDelete, setIsConfirmingDelete] = useState(false)
  const [touchedEmails, setTouchedEmails] = useState<boolean[]>([])

  const isBusy = busyAction !== null
  const isSubmitting = busyAction === "submit"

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
      setSessionId((prev) => prev + 1)
      setFormData(getInitialFormState(newsletter, initialValues))
      setIsConfirmingDelete(false)
      setBusyAction(null)
      setTouchedEmails([])
    }
  }

  const updateFormData = (patch: Partial<NewsletterFormData>) => {
    setFormData((prev) => ({ ...prev, ...patch }))
  }

  const handleEmailChange = (index: number, value: string) => {
    setFormData((prev) => ({
      ...prev,
      emails: prev.emails.map((email, i) => (i === index ? value : email)),
    }))
  }

  const handleEmailBlur = (index: number) => {
    setTouchedEmails((prev) =>
      Array.from({ length: Math.max(prev.length, index + 1) }, (_, i) =>
        i === index ? true : Boolean(prev[i])
      )
    )
  }

  const handleAddEmail = () => {
    setFormData((prev) => ({ ...prev, emails: [...prev.emails, ""] }))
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
    const result = validateAndBuildNewsletterPayload(formData)
    if (!result.ok) {
      if (result.invalidEmailMask) {
        setTouchedEmails(result.invalidEmailMask)
      }
      toast.error(result.error)
      return
    }

    setBusyAction("submit")
    try {
      if (newsletter) {
        await updateNewsletter(newsletter.id, result.payload)
      } else {
        await createNewsletter(result.payload)
      }
      onOpenChange(false)
      onSuccess()
    } catch (error) {
      console.error(`Failed to ${newsletter ? "update" : "create"} newsletter:`, error)
    } finally {
      setBusyAction(null)
    }
  }

  const unsubscribeUrl = isSafeUnsubscribeUrl(newsletter?.unsubscribe_url)
    ? newsletter.unsubscribe_url.trim()
    : null
  const isMailtoUnsubscribe = Boolean(
    unsubscribeUrl && unsubscribeUrl.toLowerCase().startsWith("mailto:")
  )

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
            {newsletter ? `Update the details for ${newsletter.name}.` : "Add a new newsletter."}
          </DialogDescription>
        </DialogHeader>
        <div className="grid gap-4 py-4">
          <div className="space-y-2">
            <Label htmlFor="name">Newsletter Name</Label>
            <Input
              id="name"
              value={formData.name}
              onChange={(e) => updateFormData({ name: e.target.value })}
              placeholder="Enter newsletter name"
              disabled={isBusy}
            />
          </div>

          <div className="space-y-2">
            <Label htmlFor="slug">Custom URL</Label>
            <Input
              id="slug"
              value={formData.slug}
              onChange={(e) => updateFormData({ slug: e.target.value })}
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

          <NewsletterFolderOverrides
            formData={formData}
            folderOptions={folderOptions}
            disabled={isBusy}
            onUpdate={updateFormData}
          />

          <NewsletterSendersField
            emails={formData.emails}
            touchedEmails={touchedEmails}
            disabled={isBusy}
            onEmailChange={handleEmailChange}
            onEmailBlur={handleEmailBlur}
            onAddEmail={handleAddEmail}
            onRemoveEmail={handleRemoveEmail}
          />

          <NewsletterCleanupSection
            formData={formData}
            disabled={isBusy}
            onUpdate={updateFormData}
          />

          <div className="flex items-center space-x-2">
            <Checkbox
              id="is-active"
              checked={formData.is_active}
              onCheckedChange={(checked) => updateFormData({ is_active: Boolean(checked) })}
              disabled={isBusy}
            />
            <Label htmlFor="is-active">Active (check for new emails)</Label>
          </div>

          {newsletter && (
            <>
              {unsubscribeUrl && (
                <div className="flex items-center justify-between gap-3 border-t border-border pt-3">
                  <div className="space-y-0.5 min-w-0">
                    <h4 className="text-sm font-medium">Unsubscribe</h4>
                    <p className="text-xs text-muted-foreground">
                      Detected from this newsletter&apos;s List-Unsubscribe header.
                    </p>
                  </div>
                  <Button variant="outline" size="sm" asChild className="h-8 text-xs shrink-0">
                    <a
                      href={unsubscribeUrl}
                      {...(isMailtoUnsubscribe
                        ? {}
                        : { target: "_blank", rel: "noopener noreferrer" })}
                    >
                      <ExternalLink className="w-3.5 h-3.5 mr-1.5" />
                      Unsubscribe
                    </a>
                  </Button>
                </div>
              )}

              <NewsletterImapActionsSection
                key={`imap-${sessionId}`}
                newsletterId={newsletter.id}
                busyAction={busyAction}
                onBusyChange={setBusyAction}
                onSuccess={onSuccess}
                onBackfillSuccess={onBackfillSuccess}
                onReprocessSuccess={onReprocessSuccess}
              />

              <NewsletterDangerSection
                key={`danger-${sessionId}`}
                newsletterId={newsletter.id}
                newsletterName={newsletter.name}
                busyAction={busyAction}
                onBusyChange={setBusyAction}
                onClose={() => onOpenChange(false)}
                onSuccess={onSuccess}
              />
            </>
          )}
        </div>
        <DialogFooter className={isEditMode ? "sm:justify-between" : ""}>
          {newsletter && (
            <NewsletterDeleteFooter
              newsletterId={newsletter.id}
              newsletterName={newsletter.name}
              busyAction={busyAction}
              isConfirmingDelete={isConfirmingDelete}
              onConfirmingDeleteChange={setIsConfirmingDelete}
              onBusyChange={setBusyAction}
              onClose={() => onOpenChange(false)}
              onSuccess={onSuccess}
            />
          )}
          {!isConfirmingDelete && (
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
