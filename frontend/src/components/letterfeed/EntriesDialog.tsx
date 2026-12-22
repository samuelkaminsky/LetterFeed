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
import { Input } from "@/components/ui/input"
import {
  ExternalLink,
  Image as ImageIcon,
  ImageOff,
  Loader2,
  RefreshCw,
  Sparkles,
  Trash2,
} from "lucide-react"
import {
  deleteNewsletterEntry,
  getNewsletterEntries,
  previewExtractHtml,
  reextractNewsletterEntries,
  type Entry,
  type Newsletter,
  type PreviewExtractResponse,
} from "@/lib/api"
import { formatDateTime, isToastedError } from "@/lib/utils"
import { toast } from "sonner"

const PAGE_SIZE = 20
const BLOCKED_IMAGES_CSP =
  "default-src 'none'; img-src data:; style-src 'unsafe-inline';"
const ALLOWED_IMAGES_CSP =
  "default-src 'none'; img-src https: http: data:; style-src 'unsafe-inline';"
const REMOTE_IMAGE_RE = /<img\b[^>]*\bsrc\s*=\s*(?:["']\s*https?:\/\/|https?:\/\/)/i

type PreviewMode = "raw_sanitized" | "extracted"

interface CachedPreview {
  result: PreviewExtractResponse
  stripAfterText: string
  stripBeforeText: string
}

function hasRemoteImages(html: string): boolean {
  return REMOTE_IMAGE_RE.test(html)
}

function buildSandboxedSrcDoc(html: string, loadRemoteImages: boolean): string {
  const csp = loadRemoteImages ? ALLOWED_IMAGES_CSP : BLOCKED_IMAGES_CSP
  return `<!DOCTYPE html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="${csp}"></head><body>${html}</body></html>`
}

function isSafeHttpUrl(url?: string | null): url is string {
  if (!url || (!url.startsWith("http://") && !url.startsWith("https://"))) {
    return false
  }
  try {
    const parsed = new URL(url)
    return parsed.protocol === "http:" || parsed.protocol === "https:"
  } catch {
    return false
  }
}

interface EntriesDialogProps {
  newsletter: Newsletter | null
  isOpen: boolean
  onOpenChange: (isOpen: boolean) => void
  onEntryDeleted?: () => void
}

export function EntriesDialog({
  newsletter,
  isOpen,
  onOpenChange,
  onEntryDeleted,
}: EntriesDialogProps) {
  const [entries, setEntries] = useState<Entry[]>([])
  const [isLoading, setIsLoading] = useState(false)
  const [isLoadingMore, setIsLoadingMore] = useState(false)
  const [hasMore, setHasMore] = useState(false)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [selectedEntryId, setSelectedEntryId] = useState<string | null>(null)
  const [previewCache, setPreviewCache] = useState<Record<string, CachedPreview>>({})
  const [previewMode, setPreviewMode] = useState<PreviewMode>("extracted")
  const [isExtracting, setIsExtracting] = useState(false)
  const [loadRemoteImages, setLoadRemoteImages] = useState(false)
  const [testStripBeforeText, setTestStripBeforeText] = useState(
    newsletter?.strip_before_text ?? ""
  )
  const [testStripAfterText, setTestStripAfterText] = useState(
    newsletter?.strip_after_text ?? ""
  )
  const [isConfirmingDelete, setIsConfirmingDelete] = useState(false)
  const [isDeleting, setIsDeleting] = useState(false)
  const [isConfirmingReextract, setIsConfirmingReextract] = useState(false)
  const [isReextracting, setIsReextracting] = useState(false)
  const extractRequestIdRef = useRef(0)
  const loadMoreRequestIdRef = useRef(0)
  const reextractRequestIdRef = useRef(0)

  const newsletterId = newsletter?.id ?? null
  const newsletterStripBeforeText = newsletter?.strip_before_text ?? ""
  const newsletterStripAfterText = newsletter?.strip_after_text ?? ""

  // Reset dialog state when opening or switching newsletters (adjusting state on prop change).
  const [prevProps, setPrevProps] = useState({ isOpen, newsletterId })
  if (prevProps.isOpen !== isOpen || prevProps.newsletterId !== newsletterId) {
    setPrevProps({ isOpen, newsletterId })
    if (isOpen && newsletterId) {
      setEntries([])
      setIsLoading(true)
      setIsLoadingMore(false)
      setHasMore(false)
      setLoadError(null)
      setSelectedEntryId(null)
      setPreviewCache({})
      setPreviewMode("extracted")
      setIsExtracting(false)
      setLoadRemoteImages(false)
      setTestStripBeforeText(newsletterStripBeforeText)
      setTestStripAfterText(newsletterStripAfterText)
      setIsConfirmingDelete(false)
      setIsDeleting(false)
      setIsConfirmingReextract(false)
      setIsReextracting(false)
    }
  }

  useEffect(() => {
    if (!isOpen || !newsletterId) {
      return
    }
    let active = true
    getNewsletterEntries(newsletterId, 0, PAGE_SIZE)
      .then((data) => {
        if (!active) return
        setEntries(data)
        setHasMore(data.length === PAGE_SIZE)
        setSelectedEntryId(data[0]?.id ?? null)
      })
      .catch((error: unknown) => {
        if (!active) return
        setLoadError(error instanceof Error ? error.message : "Failed to load entries.")
      })
      .finally(() => {
        if (active) {
          setIsLoading(false)
        }
      })
    return () => {
      active = false
      extractRequestIdRef.current += 1
      loadMoreRequestIdRef.current += 1
      reextractRequestIdRef.current += 1
    }
  }, [isOpen, newsletterId])

  const selectedEntry = entries.find((entry) => entry.id === selectedEntryId) ?? entries[0] ?? null
  const currentCachedPreview = selectedEntry ? previewCache[selectedEntry.id] : undefined
  const currentPreview = currentCachedPreview?.result
  const normalizedBeforeCutoff = testStripBeforeText.trim()
  const normalizedCutoff = testStripAfterText.trim()
  const isCutoffDirty = Boolean(
    currentCachedPreview &&
      (currentCachedPreview.stripAfterText !== normalizedCutoff ||
        currentCachedPreview.stripBeforeText !== normalizedBeforeCutoff)
  )

  const previewHtml = selectedEntry
    ? currentPreview
      ? previewMode === "extracted"
        ? currentPreview.extracted
        : currentPreview.raw_sanitized
      : selectedEntry.body
    : ""

  const sandboxedSrcDoc = buildSandboxedSrcDoc(previewHtml, loadRemoteImages)
  const showRemoteImageToggle = loadRemoteImages || hasRemoteImages(previewHtml)

  const previewModeLabel = currentPreview
    ? previewMode === "extracted"
      ? "Extracted (Readability)"
      : "Raw (Sanitized)"
    : "Original HTML"

  const handleSelectEntry = (entryId: string) => {
    if (entryId !== selectedEntry?.id) {
      extractRequestIdRef.current += 1
      setIsExtracting(false)
      setLoadRemoteImages(false)
    }
    setSelectedEntryId(entryId)
    setIsConfirmingDelete(false)
    setIsConfirmingReextract(false)
  }

  const handleLoadMore = async () => {
    if (!newsletterId || isLoadingMore) return
    const requestId = ++loadMoreRequestIdRef.current
    setIsLoadingMore(true)
    try {
      const more = await getNewsletterEntries(newsletterId, entries.length, PAGE_SIZE)
      if (loadMoreRequestIdRef.current !== requestId) return
      setEntries((prev) => {
        const existingIds = new Set(prev.map((item) => item.id))
        const deduped = more.filter((item) => !existingIds.has(item.id))
        return [...prev, ...deduped]
      })
      setHasMore(more.length === PAGE_SIZE)
    } catch (error) {
      if (loadMoreRequestIdRef.current !== requestId) return
      console.error("Failed to load more entries:", error)
    } finally {
      if (loadMoreRequestIdRef.current === requestId) {
        setIsLoadingMore(false)
      }
    }
  }

  const handleTestReadability = async () => {
    if (!selectedEntry) return
    const cached = previewCache[selectedEntry.id]
    if (
      cached &&
      cached.stripAfterText === normalizedCutoff &&
      cached.stripBeforeText === normalizedBeforeCutoff
    ) {
      setPreviewMode((prev) => (prev === "extracted" ? "raw_sanitized" : "extracted"))
      return
    }
    const requestId = ++extractRequestIdRef.current
    const afterCutoffForRequest = normalizedCutoff
    const beforeCutoffForRequest = normalizedBeforeCutoff
    setIsExtracting(true)
    try {
      const result =
        afterCutoffForRequest || beforeCutoffForRequest
          ? await previewExtractHtml(selectedEntry.body, {
              stripAfterText: afterCutoffForRequest || null,
              stripBeforeText: beforeCutoffForRequest || null,
            })
          : await previewExtractHtml(selectedEntry.body)
      if (extractRequestIdRef.current !== requestId) return
      setPreviewCache((prev) => ({
        ...prev,
        [selectedEntry.id]: {
          result,
          stripAfterText: afterCutoffForRequest,
          stripBeforeText: beforeCutoffForRequest,
        },
      }))
      if (!cached) {
        setPreviewMode("extracted")
      }
    } catch (error) {
      if (extractRequestIdRef.current !== requestId) return
      console.error("Failed to preview readability extraction:", error)
      if (!isToastedError(error)) {
        toast.error(error instanceof Error ? error.message : "Failed to preview extraction.")
      }
    } finally {
      if (extractRequestIdRef.current === requestId) {
        setIsExtracting(false)
      }
    }
  }

  const handleReextractAll = async () => {
    if (!newsletterId || isReextracting) return
    const requestId = ++reextractRequestIdRef.current
    extractRequestIdRef.current += 1
    loadMoreRequestIdRef.current += 1
    setIsReextracting(true)
    setIsExtracting(false)
    setIsLoadingMore(false)
    try {
      const result = await reextractNewsletterEntries(newsletterId)
      if (reextractRequestIdRef.current !== requestId) return

      const failureNote = result.failed > 0 ? `, ${result.failed} failed` : ""
      const summary = `Re-extracted ${result.updated} of ${result.processed} entries${failureNote}.`
      if (result.failed > 0) {
        toast.error(summary)
      } else {
        toast.success(summary)
      }

      setPreviewCache({})
      setIsConfirmingReextract(false)
      onEntryDeleted?.()

      const refreshed = await getNewsletterEntries(newsletterId, 0, PAGE_SIZE)
      if (reextractRequestIdRef.current !== requestId) return
      setEntries(refreshed)
      setHasMore(refreshed.length === PAGE_SIZE)
      setSelectedEntryId((prev) =>
        prev && refreshed.some((item) => item.id === prev)
          ? prev
          : (refreshed[0]?.id ?? null)
      )
    } catch (error) {
      if (reextractRequestIdRef.current !== requestId) return
      console.error("Failed to re-extract entries:", error)
      if (!isToastedError(error)) {
        toast.error(
          error instanceof Error ? error.message : "Failed to re-extract entries."
        )
      }
    } finally {
      if (reextractRequestIdRef.current === requestId) {
        setIsReextracting(false)
      }
    }
  }

  const handleDeleteEntry = async () => {
    if (!newsletterId || !selectedEntry) return
    setIsDeleting(true)
    try {
      await deleteNewsletterEntry(newsletterId, selectedEntry.id)
      const remaining = entries.filter((entry) => entry.id !== selectedEntry.id)
      setEntries(remaining)
      setSelectedEntryId(remaining[0]?.id ?? null)
      setLoadRemoteImages(false)
      setIsConfirmingDelete(false)
      toast.success("Entry deleted.")
      onEntryDeleted?.()
    } catch (error) {
      console.error("Failed to delete entry:", error)
      if (!isToastedError(error)) {
        toast.error(error instanceof Error ? error.message : "Failed to delete entry.")
      }
    } finally {
      setIsDeleting(false)
    }
  }

  return (
    <Dialog open={isOpen} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-[900px] max-h-[90vh] flex flex-col overflow-hidden">
        <DialogHeader>
          <DialogTitle>{newsletter ? `${newsletter.name} Entries` : "Entries"}</DialogTitle>
          <DialogDescription>
            Preview stored entries in a sandboxed frame, compare readability extraction, or delete individual entries.
          </DialogDescription>
        </DialogHeader>

        {isLoading ? (
          <div className="flex items-center justify-center py-12 text-sm text-muted-foreground gap-2">
            <Loader2 className="w-4 h-4 motion-safe:animate-spin" />
            <span>Loading entries...</span>
          </div>
        ) : loadError ? (
          <div role="alert" className="py-8 text-center text-sm text-destructive">
            {loadError}
          </div>
        ) : entries.length === 0 ? (
          <div className="py-10 text-center text-sm text-muted-foreground">
            No entries have been collected for this newsletter yet.
          </div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-[260px_1fr] gap-4 min-h-0 flex-1 overflow-hidden">
            <div className="flex flex-col border border-border rounded-md overflow-y-auto max-h-[240px] md:max-h-[60vh]">
              {entries.map((entry) => {
                const isSelected = selectedEntry?.id === entry.id
                return (
                  <button
                    key={entry.id}
                    type="button"
                    onClick={() => handleSelectEntry(entry.id)}
                    className={`w-full text-left px-3 py-2.5 border-b border-border last:border-b-0 transition-colors ${
                      isSelected
                        ? "bg-accent text-accent-foreground"
                        : "hover:bg-muted/60 text-foreground"
                    }`}
                  >
                    <p className="text-sm font-medium line-clamp-2">
                      {entry.subject || "(No subject)"}
                    </p>
                    <p className="text-xs text-muted-foreground mt-1">
                      {formatDateTime(entry.received_at)}
                    </p>
                  </button>
                )
              })}
              {hasMore && (
                <div className="p-2 border-t border-border">
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={handleLoadMore}
                    disabled={isLoadingMore}
                    className="w-full text-xs"
                  >
                    {isLoadingMore ? "Loading..." : "Load More"}
                  </Button>
                </div>
              )}
            </div>

            {selectedEntry && (
              <div className="flex flex-col gap-3 min-w-0 min-h-0">
                <div className="space-y-2 border-b border-border pb-3">
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="min-w-0">
                      <h4 className="text-sm font-semibold break-words">
                        {selectedEntry.subject || "(No subject)"}
                      </h4>
                      <div className="flex flex-wrap items-center gap-3 mt-0.5">
                        <p className="text-xs text-muted-foreground">
                          {formatDateTime(selectedEntry.received_at)}
                        </p>
                        {isSafeHttpUrl(selectedEntry.url) && (
                          <a
                            href={selectedEntry.url}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="inline-flex items-center gap-1 text-xs font-medium text-primary hover:underline"
                          >
                            <ExternalLink className="w-3 h-3" />
                            <span>Open original</span>
                          </a>
                        )}
                      </div>
                    </div>
                    <Badge variant="secondary" data-testid="preview-mode-badge">
                      {previewModeLabel}
                    </Badge>
                  </div>

                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        onClick={handleTestReadability}
                        disabled={isExtracting || isDeleting || isReextracting}
                      >
                        {isExtracting ? (
                          <Loader2 className="w-3.5 h-3.5 motion-safe:animate-spin" />
                        ) : (
                          <Sparkles className="w-3.5 h-3.5" />
                        )}
                        <span>
                          {currentPreview
                            ? isCutoffDirty
                              ? "Apply Preview"
                              : previewMode === "extracted"
                                ? "Show Raw Sanitized"
                                : "Show Extracted"
                            : "Test Readability Extraction"}
                        </span>
                      </Button>

                      {currentPreview && (
                        <div className="inline-flex rounded-md border border-border overflow-hidden" role="group" aria-label="Preview mode">
                          <button
                            type="button"
                            onClick={() => setPreviewMode("raw_sanitized")}
                            aria-pressed={previewMode === "raw_sanitized"}
                            className={`px-2.5 py-1 text-xs font-medium transition-colors ${
                              previewMode === "raw_sanitized"
                                ? "bg-primary text-primary-foreground"
                                : "bg-background text-muted-foreground hover:bg-muted"
                            }`}
                          >
                            Raw Sanitized
                          </button>
                          <button
                            type="button"
                            onClick={() => setPreviewMode("extracted")}
                            aria-pressed={previewMode === "extracted"}
                            className={`px-2.5 py-1 text-xs font-medium border-l border-border transition-colors ${
                              previewMode === "extracted"
                                ? "bg-primary text-primary-foreground"
                                : "bg-background text-muted-foreground hover:bg-muted"
                            }`}
                          >
                            Extracted
                          </button>
                        </div>
                      )}

                      {showRemoteImageToggle && (
                        <Button
                          type="button"
                          variant={loadRemoteImages ? "secondary" : "outline"}
                          size="sm"
                          aria-pressed={loadRemoteImages}
                          onClick={() => setLoadRemoteImages((prev) => !prev)}
                          title={
                            loadRemoteImages
                              ? "Block remote images in preview"
                              : "Remote images are blocked by default to protect privacy"
                          }
                        >
                          {loadRemoteImages ? (
                            <ImageOff className="w-3.5 h-3.5" />
                          ) : (
                            <ImageIcon className="w-3.5 h-3.5" />
                          )}
                          <span>
                            {loadRemoteImages ? "Hide Remote Images" : "Load Remote Images"}
                          </span>
                        </Button>
                      )}

                      {isConfirmingReextract ? (
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-xs font-medium" role="status">
                            Re-extract all entries?
                          </span>
                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            onClick={() => setIsConfirmingReextract(false)}
                            disabled={isReextracting}
                            autoFocus
                          >
                            Cancel
                          </Button>
                          <Button
                            type="button"
                            size="sm"
                            onClick={handleReextractAll}
                            disabled={isReextracting}
                          >
                            {isReextracting ? "Re-extracting..." : "Confirm Re-extract"}
                          </Button>
                        </div>
                      ) : (
                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          onClick={() => {
                            setIsConfirmingDelete(false)
                            setIsConfirmingReextract(true)
                          }}
                          disabled={isExtracting || isDeleting || isReextracting}
                        >
                          <RefreshCw className="w-3.5 h-3.5" />
                          <span>Apply Extraction to All Entries</span>
                        </Button>
                      )}
                    </div>

                    {isConfirmingDelete ? (
                      <div className="flex items-center gap-2">
                        <span className="text-xs text-destructive font-medium" role="status">
                          Delete entry?
                        </span>
                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          onClick={() => setIsConfirmingDelete(false)}
                          disabled={isDeleting}
                          autoFocus
                        >
                          Cancel
                        </Button>
                        <Button
                          type="button"
                          variant="destructive"
                          size="sm"
                          onClick={handleDeleteEntry}
                          disabled={isDeleting}
                        >
                          {isDeleting ? "Deleting..." : "Confirm Delete"}
                        </Button>
                      </div>
                    ) : (
                      <Button
                        type="button"
                        variant="destructive"
                        size="sm"
                        onClick={() => {
                          setIsConfirmingReextract(false)
                          setIsConfirmingDelete(true)
                        }}
                        disabled={isDeleting || isReextracting}
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                        <span>Delete Entry</span>
                      </Button>
                    )}
                  </div>

                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                    <div className="flex items-center gap-2 min-w-0">
                      <label
                        htmlFor="entries-test-strip-before"
                        className="text-xs text-muted-foreground whitespace-nowrap"
                      >
                        Test header cutoff
                      </label>
                      <Input
                        id="entries-test-strip-before"
                        type="text"
                        value={testStripBeforeText}
                        onChange={(e) => setTestStripBeforeText(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter" && (!currentCachedPreview || isCutoffDirty)) {
                            e.preventDefault()
                            void handleTestReadability()
                          }
                        }}
                        placeholder="Optional text to strip before..."
                        disabled={isExtracting || isDeleting || isReextracting}
                        className="h-7 text-xs flex-1 min-w-0"
                      />
                    </div>
                    <div className="flex items-center gap-2 min-w-0">
                      <label
                        htmlFor="entries-test-strip-after"
                        className="text-xs text-muted-foreground whitespace-nowrap"
                      >
                        Test footer cutoff
                      </label>
                      <Input
                        id="entries-test-strip-after"
                        type="text"
                        value={testStripAfterText}
                        onChange={(e) => setTestStripAfterText(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter" && (!currentCachedPreview || isCutoffDirty)) {
                            e.preventDefault()
                            void handleTestReadability()
                          }
                        }}
                        placeholder="Optional text to strip after..."
                        disabled={isExtracting || isDeleting || isReextracting}
                        className="h-7 text-xs flex-1 min-w-0"
                      />
                    </div>
                  </div>
                </div>

                <iframe
                  sandbox=""
                  srcDoc={sandboxedSrcDoc}
                  title={`Preview of ${selectedEntry.subject || "entry"}`}
                  className="w-full h-[360px] rounded-md border border-border bg-white"
                />
              </div>
            )}
          </div>
        )}
      </DialogContent>
    </Dialog>
  )
}
