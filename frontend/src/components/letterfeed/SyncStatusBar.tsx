import { AlertCircle, CheckCircle2, Clock, Loader2 } from "lucide-react"
import type { SyncStatus } from "@/lib/api"
import { formatDateTime } from "@/lib/utils"

interface SyncStatusBarProps {
  status: SyncStatus | null
}

export function SyncStatusBar({ status }: SyncStatusBarProps) {
  if (!status) {
    return null
  }

  const isError = status.last_status === "error"
  const isRunning = status.is_running

  return (
    <section aria-label="Email sync status" className="mb-6 space-y-2">
      <div className="flex flex-wrap items-center gap-x-6 gap-y-2 rounded-lg border border-border bg-card px-4 py-2.5 text-xs text-muted-foreground">
        <div className="flex items-center gap-1.5 font-medium text-foreground">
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
    </section>
  )
}
