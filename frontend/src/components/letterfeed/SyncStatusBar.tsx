"use client"

import { useState } from "react"
import {
  AlertCircle,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  History,
  Loader2,
  Radio,
} from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import type { SyncStatus } from "@/lib/api"
import { formatDateTime, formatDuration } from "@/lib/utils"

interface SyncStatusBarProps {
  status: SyncStatus | null
}

export function SyncStatusBar({ status }: SyncStatusBarProps) {
  const [showHistory, setShowHistory] = useState(false)

  if (!status) {
    return null
  }

  const isError = status.last_status === "error"
  const isRunning = status.is_running
  const recentRuns = status.recent_runs ?? []
  const hasHistory = recentRuns.length > 0
  const consecutiveFailures = status.consecutive_failures ?? 0

  return (
    <section aria-label="Email sync status" className="mb-6 space-y-2">
      <div className="flex flex-wrap items-center gap-x-6 gap-y-2 rounded-lg border border-border bg-card px-4 py-2.5 text-xs text-muted-foreground">
        <div className="flex flex-wrap items-center gap-2 font-medium text-foreground">
          <div className="flex items-center gap-1.5">
            {isRunning ? (
              <>
                <Loader2 className="w-3.5 h-3.5 text-orange-500 motion-safe:animate-spin" />
                <span>Syncing...</span>
              </>
            ) : isError ? (
              <>
                <AlertCircle className="w-3.5 h-3.5 text-destructive" />
                <span className="text-destructive">Last sync failed</span>
              </>
            ) : status.last_status === "success" ? (
              <>
                <CheckCircle2 className="w-3.5 h-3.5 text-green-600 dark:text-green-400" />
                <span>Sync healthy</span>
              </>
            ) : (
              <>
                <Clock className="w-3.5 h-3.5 text-muted-foreground" />
                <span>Idle</span>
              </>
            )}
          </div>

          {status.imap_idle_active && (
            <Badge
              variant="outline"
              className="border-green-500/40 bg-green-500/10 text-green-700 dark:text-green-400"
            >
              <Radio className="w-3 h-3" aria-hidden="true" />
              <span>IMAP IDLE live</span>
            </Badge>
          )}

          {consecutiveFailures > 1 && (
            <Badge variant="destructive">
              {consecutiveFailures} consecutive failures
            </Badge>
          )}
        </div>

        <span>
          Last run:{" "}
          <span className="text-foreground font-medium">
            {formatDateTime(status.last_run_at)}
          </span>
        </span>

        <span>
          Emails processed:{" "}
          <span className="text-foreground font-medium">
            {status.last_emails_processed}
          </span>
        </span>

        {status.next_run_at && (
          <span>
            Next check:{" "}
            <span className="text-foreground font-medium">
              {formatDateTime(status.next_run_at)}
            </span>
          </span>
        )}

        {hasHistory && (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => setShowHistory((prev) => !prev)}
            aria-expanded={showHistory}
            aria-controls="sync-run-history"
            className="ml-auto h-7 px-2 text-xs text-muted-foreground hover:text-foreground"
          >
            <History className="w-3.5 h-3.5" />
            <span>History</span>
            {showHistory ? (
              <ChevronUp className="w-3.5 h-3.5" />
            ) : (
              <ChevronDown className="w-3.5 h-3.5" />
            )}
          </Button>
        )}
      </div>

      {isError && status.last_error && (
        <div
          role="alert"
          className="flex items-start gap-2 rounded-lg border border-destructive/30 bg-destructive/10 px-4 py-2.5 text-xs text-destructive"
        >
          <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" />
          <span className="break-words">{status.last_error}</span>
        </div>
      )}

      {hasHistory && showHistory && (
        <div
          id="sync-run-history"
          className="rounded-lg border border-border bg-card divide-y divide-border text-xs"
        >
          {recentRuns.map((run, index) => {
            const runFailed = run.status === "error"
            const duration = formatDuration(run.started_at, run.finished_at)
            return (
              <div
                key={run.id ?? `${run.started_at}-${index}`}
                className="flex flex-col gap-1 px-4 py-2"
              >
                <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-muted-foreground">
                  <span className="inline-flex items-center gap-1.5 font-medium text-foreground">
                    {runFailed ? (
                      <>
                        <AlertCircle className="w-3.5 h-3.5 text-destructive shrink-0" />
                        <span className="text-destructive">Error</span>
                      </>
                    ) : (
                      <>
                        <CheckCircle2 className="w-3.5 h-3.5 text-green-600 dark:text-green-400 shrink-0" />
                        <span>Success</span>
                      </>
                    )}
                  </span>
                  <span>{formatDateTime(run.started_at)}</span>
                  {duration && (
                    <span className="font-mono text-[11px]">{duration}</span>
                  )}
                  <span>
                    {run.emails_processed} email{run.emails_processed === 1 ? "" : "s"} processed
                  </span>
                </div>
                {runFailed && run.error && (
                  <p className="text-destructive break-words pl-5">{run.error}</p>
                )}
              </div>
            )
          })}
        </div>
      )}
    </section>
  )
}
