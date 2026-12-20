"use client"

import { useEffect, useRef, useState } from "react"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Button } from "@/components/ui/button"
import { Badge } from "@/components/ui/badge"
import { Label } from "@/components/ui/label"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Loader2, Plus, Search } from "lucide-react"
import {
  discoverInboxSenders,
  type DiscoveredSender,
  type DiscoverSendersResponse,
} from "@/lib/api"
import { formatDateTime } from "@/lib/utils"

const DEFAULT_FOLDER_VALUE = "__global_default__"
const LOOKBACK_OPTIONS = ["7", "30", "60"] as const

interface DiscoverDialogProps {
  isOpen: boolean
  folderOptions: string[]
  defaultFolder?: string | null
  onOpenChange: (isOpen: boolean) => void
  onAddCandidate: (candidate: DiscoveredSender, folder: string | null) => void
}

export function DiscoverDialog({
  isOpen,
  folderOptions,
  defaultFolder,
  onOpenChange,
  onAddCandidate,
}: DiscoverDialogProps) {
  const [days, setDays] = useState<string>("30")
  const [selectedFolder, setSelectedFolder] = useState<string>(DEFAULT_FOLDER_VALUE)
  const [isScanning, setIsScanning] = useState(false)
  const [scanError, setScanError] = useState<string | null>(null)
  const [result, setResult] = useState<DiscoverSendersResponse | null>(null)
  const scanRequestIdRef = useRef(0)

  const [prevIsOpen, setPrevIsOpen] = useState(isOpen)
  if (prevIsOpen !== isOpen) {
    setPrevIsOpen(isOpen)
    if (isOpen) {
      setDays("30")
      setSelectedFolder(DEFAULT_FOLDER_VALUE)
      setIsScanning(false)
      setScanError(null)
      setResult(null)
    }
  }

  useEffect(() => {
    if (!isOpen) return
    return () => {
      scanRequestIdRef.current += 1
    }
  }, [isOpen])

  const handleScan = async () => {
    const requestId = ++scanRequestIdRef.current
    setIsScanning(true)
    setScanError(null)
    try {
      const folderParam =
        selectedFolder === DEFAULT_FOLDER_VALUE ? null : selectedFolder
      const response = await discoverInboxSenders({
        days: Number(days),
        folder: folderParam,
        limit: 50,
      })
      if (scanRequestIdRef.current !== requestId) return
      setResult(response)
    } catch (error: unknown) {
      if (scanRequestIdRef.current !== requestId) return
      setScanError(
        error instanceof Error ? error.message : "Failed to scan inbox."
      )
    } finally {
      if (scanRequestIdRef.current === requestId) {
        setIsScanning(false)
      }
    }
  }

  const defaultFolderLabel = defaultFolder
    ? `Default (${defaultFolder})`
    : "Default (global search folder)"

  return (
    <Dialog open={isOpen} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-[680px] max-h-[90vh] flex flex-col overflow-hidden">
        <DialogHeader>
          <DialogTitle>Discover Newsletters</DialogTitle>
          <DialogDescription>
            Scan recent emails in your IMAP folder to find recurring newsletter senders and add them in one click.
          </DialogDescription>
        </DialogHeader>

        <div className="flex flex-wrap items-end gap-3 border-b border-border pb-4">
          <div className="space-y-1.5 w-36">
            <Label htmlFor="discover-days">Lookback</Label>
            <Select value={days} onValueChange={setDays} disabled={isScanning}>
              <SelectTrigger id="discover-days">
                <SelectValue placeholder="Lookback days" />
              </SelectTrigger>
              <SelectContent>
                {LOOKBACK_OPTIONS.map((option) => (
                  <SelectItem key={option} value={option}>
                    Last {option} days
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <div className="space-y-1.5 flex-1 min-w-[180px]">
            <Label htmlFor="discover-folder">Folder</Label>
            <Select
              value={selectedFolder}
              onValueChange={setSelectedFolder}
              disabled={isScanning}
            >
              <SelectTrigger id="discover-folder">
                <SelectValue placeholder={defaultFolderLabel} />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={DEFAULT_FOLDER_VALUE}>
                  {defaultFolderLabel}
                </SelectItem>
                {folderOptions.map((folder) => (
                  <SelectItem key={folder} value={folder}>
                    {folder}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <Button
            type="button"
            onClick={handleScan}
            disabled={isScanning}
            className="shrink-0"
          >
            {isScanning ? (
              <Loader2 className="w-4 h-4 motion-safe:animate-spin" />
            ) : (
              <Search className="w-4 h-4" />
            )}
            <span>{isScanning ? "Scanning..." : "Scan Inbox"}</span>
          </Button>
        </div>

        <div className="flex-1 min-h-0 overflow-y-auto space-y-3 py-1">
          {scanError && (
            <div role="alert" className="py-6 text-center text-sm text-destructive">
              {scanError}
            </div>
          )}

          {!isScanning && !scanError && !result && (
            <div className="py-10 text-center text-sm text-muted-foreground">
              Choose a lookback window and folder, then click Scan Inbox to find candidate senders.
            </div>
          )}

          {isScanning && (
            <div className="flex items-center justify-center gap-2 py-10 text-sm text-muted-foreground">
              <Loader2 className="w-4 h-4 motion-safe:animate-spin" />
              <span>Scanning recent messages...</span>
            </div>
          )}

          {!isScanning && result && (
            <>
              <p className="text-xs text-muted-foreground" role="status">
                Scanned {result.scanned_messages}{" "}
                {result.scanned_messages === 1 ? "message" : "messages"} in{" "}
                <span className="font-medium text-foreground">{result.folder}</span>. Found{" "}
                {result.candidates.length}{" "}
                {result.candidates.length === 1 ? "candidate" : "candidates"}.
              </p>

              {result.candidates.length === 0 ? (
                <div className="rounded-md border border-dashed border-border py-8 text-center text-sm text-muted-foreground">
                  No new newsletter candidates found for this period.
                </div>
              ) : (
                <ul className="divide-y divide-border rounded-md border border-border">
                  {result.candidates.map((candidate) => {
                    const isLikelyNewsletter =
                      candidate.has_unsubscribe || Boolean(candidate.list_id)
                    return (
                      <li
                        key={`${candidate.email}-${candidate.list_id ?? ""}`}
                        className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 p-3"
                      >
                        <div className="min-w-0 space-y-1">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="font-medium text-sm text-foreground break-words">
                              {candidate.name || candidate.email}
                            </span>
                            {isLikelyNewsletter && (
                              <Badge variant="secondary">Newsletter</Badge>
                            )}
                            <span className="text-xs text-muted-foreground">
                              {candidate.count}{" "}
                              {candidate.count === 1 ? "email" : "emails"}
                            </span>
                          </div>
                          <p className="text-xs font-mono text-muted-foreground break-all">
                            {candidate.email}
                          </p>
                          <p className="text-xs text-muted-foreground break-words">
                            Latest: {candidate.latest_subject || "(No subject)"}
                            {candidate.latest_date
                              ? ` · ${formatDateTime(candidate.latest_date)}`
                              : ""}
                          </p>
                          {candidate.list_id && (
                            <p className="text-xs text-muted-foreground break-all">
                              List-ID: {candidate.list_id}
                            </p>
                          )}
                        </div>
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          onClick={() => onAddCandidate(candidate, result.folder)}
                          className="shrink-0 self-start sm:self-center"
                        >
                          <Plus className="w-3.5 h-3.5" />
                          <span>Add</span>
                        </Button>
                      </li>
                    )
                  })}
                </ul>
              )}
            </>
          )}
        </div>
      </DialogContent>
    </Dialog>
  )
}
