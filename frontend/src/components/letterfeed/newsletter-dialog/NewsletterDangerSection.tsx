import { useState } from "react"
import { RefreshCw } from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { deleteNewsletter, rotateNewsletterId } from "@/lib/api"
import { isToastedError } from "@/lib/utils"
import type { BusyAction } from "./types"

export interface NewsletterDangerSectionProps {
  newsletterId: string
  newsletterName: string
  busyAction: BusyAction
  onBusyChange: (action: BusyAction) => void
  onClose: () => void
  onSuccess: () => void
}

export function NewsletterDangerSection({
  newsletterId,
  newsletterName,
  busyAction,
  onBusyChange,
  onClose,
  onSuccess,
}: NewsletterDangerSectionProps) {
  const [isConfirmingRotate, setIsConfirmingRotate] = useState(false)

  const isBusy = busyAction !== null
  const isRotating = busyAction === "rotate"

  const handleRotateFeedUrl = async () => {
    onBusyChange("rotate")
    try {
      await rotateNewsletterId(newsletterId)
      toast.success("Feed URL rotated!")
      setIsConfirmingRotate(false)
      onClose()
      onSuccess()
    } catch (error) {
      console.error("Failed to rotate newsletter feed URL:", error)
      if (!isToastedError(error)) {
        toast.error(error instanceof Error ? error.message : "Failed to rotate feed URL.")
      }
    } finally {
      onBusyChange(null)
    }
  }

  return (
    <div className="space-y-2 border-t border-border pt-3">
      {isConfirmingRotate ? (
        <div className="flex flex-col gap-2">
          <span className="text-xs font-medium text-destructive" role="status">
            Rotate feed URL for &ldquo;{newsletterName}&rdquo;? The old link will stop working.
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
  )
}

export interface NewsletterDeleteFooterProps {
  newsletterId: string
  newsletterName: string
  busyAction: BusyAction
  isConfirmingDelete: boolean
  onConfirmingDeleteChange: (confirming: boolean) => void
  onBusyChange: (action: BusyAction) => void
  onClose: () => void
  onSuccess: () => void
}

export function NewsletterDeleteFooter({
  newsletterId,
  newsletterName,
  busyAction,
  isConfirmingDelete,
  onConfirmingDeleteChange,
  onBusyChange,
  onClose,
  onSuccess,
}: NewsletterDeleteFooterProps) {
  const isBusy = busyAction !== null
  const isDeleting = busyAction === "delete"

  const handleDelete = async () => {
    onBusyChange("delete")
    try {
      await deleteNewsletter(newsletterId)
      onClose()
      onSuccess()
    } catch (error) {
      console.error("Failed to delete newsletter:", error)
    } finally {
      onBusyChange(null)
    }
  }

  if (!isConfirmingDelete) {
    return (
      <Button
        type="button"
        variant="destructive"
        onClick={() => onConfirmingDeleteChange(true)}
        disabled={isBusy}
      >
        Delete Newsletter
      </Button>
    )
  }

  return (
    <div className="flex w-full flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
      <span className="text-sm text-destructive font-medium" role="status">
        Delete &ldquo;{newsletterName}&rdquo;?
      </span>
      <div className="flex gap-2">
        <Button
          type="button"
          variant="outline"
          onClick={() => onConfirmingDeleteChange(false)}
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
          {isDeleting ? "Deleting..." : "Confirm Delete"}
        </Button>
      </div>
    </div>
  )
}
