import { useEffect, useRef, useState } from "react"
import { Loader2, RefreshCw } from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import {
  getNewsletterJob,
  startAsyncBackfill,
  startAsyncReprocess,
  type NewsletterJobStatus,
} from "@/lib/api"
import { isToastedError } from "@/lib/utils"
import { formatJobProgress, type BusyAction } from "./types"

const JOB_POLL_INTERVAL_MS = 1500
const MAX_POLL_ATTEMPTS = 400
const MAX_CONSECUTIVE_POLL_ERRORS = 3

export interface NewsletterImapActionsSectionProps {
  newsletterId: string
  busyAction: BusyAction
  onBusyChange: (action: BusyAction) => void
  onSuccess: () => void
  onBackfillSuccess?: () => void
  onReprocessSuccess?: () => void
}

export function NewsletterImapActionsSection({
  newsletterId,
  busyAction,
  onBusyChange,
  onSuccess,
  onBackfillSuccess,
  onReprocessSuccess,
}: NewsletterImapActionsSectionProps) {
  const [backfillDays, setBackfillDays] = useState("7")
  const [backfillLimit, setBackfillLimit] = useState("10")
  const [reprocessDays, setReprocessDays] = useState("30")
  const [reprocessLimit, setReprocessLimit] = useState("25")
  const [activeJob, setActiveJob] = useState<NewsletterJobStatus | null>(null)
  const pollTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const isMountedRef = useRef(true)

  useEffect(() => {
    isMountedRef.current = true
    return () => {
      isMountedRef.current = false
      if (pollTimeoutRef.current !== null) {
        clearTimeout(pollTimeoutRef.current)
        pollTimeoutRef.current = null
      }
    }
  }, [])

  const isBusy = busyAction !== null
  const isBackfilling = busyAction === "backfill"
  const isReprocessing = busyAction === "reprocess"

  const clearPollTimer = () => {
    if (pollTimeoutRef.current !== null) {
      clearTimeout(pollTimeoutRef.current)
      pollTimeoutRef.current = null
    }
  }

  const finishJob = (job: NewsletterJobStatus) => {
    if (!isMountedRef.current) return
    clearPollTimer()
    setActiveJob(null)
    onBusyChange(null)

    if (job.status === "failed") {
      toast.error(
        job.error ||
          (job.kind === "backfill"
            ? "Failed to backfill emails."
            : "Failed to reprocess feed.")
      )
      return
    }

    if (job.kind === "backfill") {
      toast.success(
        `Backfill complete: checked ${job.checked}, ingested ${job.ingested}, skipped ${job.skipped_existing} existing.`
      )
      if (onBackfillSuccess) {
        onBackfillSuccess()
      } else {
        onSuccess()
      }
    } else {
      toast.success(
        `Reprocess complete: updated ${job.updated}, added ${job.ingested} (checked ${job.checked}).`
      )
      if (onReprocessSuccess) {
        onReprocessSuccess()
      } else if (onBackfillSuccess) {
        onBackfillSuccess()
      } else {
        onSuccess()
      }
    }
  }

  const pollJob = (
    jobId: string,
    kind: "backfill" | "reprocess",
    attemptsRemaining: number,
    consecutiveErrors: number
  ) => {
    pollTimeoutRef.current = setTimeout(async () => {
      pollTimeoutRef.current = null
      if (!isMountedRef.current) return

      try {
        const latest = await getNewsletterJob(jobId)
        if (!isMountedRef.current) return

        if (latest.status !== "running") {
          finishJob(latest)
          return
        }

        setActiveJob(latest)
        if (attemptsRemaining <= 1) {
          setActiveJob(null)
          onBusyChange(null)
          toast.success(
            kind === "backfill"
              ? "Backfill is still running in the background."
              : "Reprocess is still running in the background."
          )
          return
        }

        pollJob(jobId, kind, attemptsRemaining - 1, 0)
      } catch (error) {
        if (!isMountedRef.current) return
        const nextErrors = consecutiveErrors + 1
        if (isToastedError(error) || nextErrors >= MAX_CONSECUTIVE_POLL_ERRORS) {
          setActiveJob(null)
          onBusyChange(null)
          if (!isToastedError(error)) {
            toast.error(
              error instanceof Error
                ? error.message
                : kind === "backfill"
                  ? "Failed to check backfill progress."
                  : "Failed to check reprocess progress."
            )
          }
          return
        }
        pollJob(jobId, kind, attemptsRemaining - 1, nextErrors)
      }
    }, JOB_POLL_INTERVAL_MS)
  }

  const handleBackfill = async () => {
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

    clearPollTimer()
    onBusyChange("backfill")
    try {
      const job = await startAsyncBackfill(newsletterId, {
        days: parsedDays,
        limit: parsedLimit,
      })
      if (!isMountedRef.current) return

      if (job.status !== "running") {
        finishJob(job)
        return
      }

      setActiveJob(job)
      pollJob(job.job_id, "backfill", MAX_POLL_ATTEMPTS, 0)
    } catch (error) {
      console.error("Failed to backfill newsletter emails:", error)
      if (!isToastedError(error)) {
        toast.error(error instanceof Error ? error.message : "Failed to backfill emails.")
      }
      if (isMountedRef.current) {
        setActiveJob(null)
        onBusyChange(null)
      }
    }
  }

  const handleReprocess = async () => {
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

    clearPollTimer()
    onBusyChange("reprocess")
    try {
      const job = await startAsyncReprocess(newsletterId, {
        days: parsedDays,
        limit: parsedLimit,
      })
      if (!isMountedRef.current) return

      if (job.status !== "running") {
        finishJob(job)
        return
      }

      setActiveJob(job)
      pollJob(job.job_id, "reprocess", MAX_POLL_ATTEMPTS, 0)
    } catch (error) {
      console.error("Failed to reprocess newsletter feed:", error)
      if (!isToastedError(error)) {
        toast.error(error instanceof Error ? error.message : "Failed to reprocess feed.")
      }
      if (isMountedRef.current) {
        setActiveJob(null)
        onBusyChange(null)
      }
    }
  }

  return (
    <>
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
        {isBackfilling && activeJob?.kind === "backfill" && (
          <p
            role="status"
            aria-live="polite"
            className="text-xs text-muted-foreground flex items-center gap-1.5"
          >
            <Loader2 className="w-3 h-3 motion-safe:animate-spin shrink-0" />
            <span>{formatJobProgress(activeJob)}</span>
          </p>
        )}
      </div>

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
        {isReprocessing && activeJob?.kind === "reprocess" && (
          <p
            role="status"
            aria-live="polite"
            className="text-xs text-muted-foreground flex items-center gap-1.5"
          >
            <Loader2 className="w-3 h-3 motion-safe:animate-spin shrink-0" />
            <span>{formatJobProgress(activeJob)}</span>
          </p>
        )}
      </div>
    </>
  )
}
