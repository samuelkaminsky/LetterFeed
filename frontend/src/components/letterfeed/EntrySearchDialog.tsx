"use client"

import { useEffect, useRef, useState, type FormEvent } from "react"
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
  Search,
} from "lucide-react"
import {
  searchEntries,
  type EntrySearchResult,
  type Newsletter,
} from "@/lib/api"
import { formatDateTime, isValidHttpUrl } from "@/lib/utils"

const PAGE_SIZE = 20
const BLOCKED_IMAGES_CSP =
  "default-src 'none'; img-src data:; style-src 'unsafe-inline';"
const ALLOWED_IMAGES_CSP =
  "default-src 'none'; img-src https: http: data:; style-src 'unsafe-inline';"
const REMOTE_IMAGE_RE = /<img\b[^>]*\bsrc\s*=\s*(?:["']\s*https?:\/\/|https?:\/\/)/i

function hasRemoteImages(html: string): boolean {
  return REMOTE_IMAGE_RE.test(html)
}

function buildSandboxedSrcDoc(html: string, loadRemoteImages: boolean): string {
  const csp = loadRemoteImages ? ALLOWED_IMAGES_CSP : BLOCKED_IMAGES_CSP
  return `<!DOCTYPE html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="${csp}"></head><body>${html}</body></html>`
}

interface EntrySearchDialogProps {
  isOpen: boolean
  onOpenChange: (isOpen: boolean) => void
  newsletters: Newsletter[]
}

export function EntrySearchDialog({
  isOpen,
  onOpenChange,
  newsletters,
}: EntrySearchDialogProps) {
  const [query, setQuery] = useState("")
  const [selectedNewsletterId, setSelectedNewsletterId] = useState("")
  const [submittedQuery, setSubmittedQuery] = useState("")
  const [submittedNewsletterId, setSubmittedNewsletterId] = useState("")
  const [results, setResults] = useState<EntrySearchResult[]>([])
  const [total, setTotal] = useState(0)
  const [hasSearched, setHasSearched] = useState(false)
  const [isSearching, setIsSearching] = useState(false)
  const [isLoadingMore, setIsLoadingMore] = useState(false)
  const [searchError, setSearchError] = useState<string | null>(null)
  const [selectedHitId, setSelectedHitId] = useState<string | null>(null)
  const [loadRemoteImages, setLoadRemoteImages] = useState(false)
  const requestIdRef = useRef(0)

  const [prevIsOpen, setPrevIsOpen] = useState(isOpen)
  if (prevIsOpen !== isOpen) {
    setPrevIsOpen(isOpen)
    setIsSearching(false)
    setIsLoadingMore(false)
    if (isOpen) {
      setSearchError(null)
      setLoadRemoteImages(false)
    }
  }

  useEffect(() => {
    if (!isOpen) {
      requestIdRef.current += 1
    }
    return () => {
      requestIdRef.current += 1
    }
  }, [isOpen])

  const selectedHit =
    results.find((hit) => hit.id === selectedHitId) ?? results[0] ?? null
  const hasMore = results.length < total
  const sandboxedSrcDoc = selectedHit
    ? buildSandboxedSrcDoc(selectedHit.body, loadRemoteImages)
    : ""
  const showRemoteImageToggle = Boolean(
    selectedHit && (loadRemoteImages || hasRemoteImages(selectedHit.body))
  )

  const runSearch = async (rawQuery: string, newsletterFilterId: string) => {
    const trimmed = rawQuery.trim()
    if (!trimmed) {
      return
    }
    const requestId = ++requestIdRef.current
    setIsSearching(true)
    setIsLoadingMore(false)
    setSearchError(null)
    setLoadRemoteImages(false)
    setSubmittedQuery(trimmed)
    setSubmittedNewsletterId(newsletterFilterId)

    try {
      const response = await searchEntries(trimmed, {
        newsletterId: newsletterFilterId || undefined,
        limit: PAGE_SIZE,
        offset: 0,
      })
      if (requestIdRef.current !== requestId) return
      setResults(response.results)
      setTotal(response.total)
      setHasSearched(true)
      setSelectedHitId(response.results[0]?.id ?? null)
    } catch (error) {
      if (requestIdRef.current !== requestId) return
      console.error("Failed to search entries:", error)
      setResults([])
      setTotal(0)
      setHasSearched(true)
      setSelectedHitId(null)
      setSearchError(
        error instanceof Error ? error.message : "Failed to search entries."
      )
    } finally {
      if (requestIdRef.current === requestId) {
        setIsSearching(false)
      }
    }
  }

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    void runSearch(query, selectedNewsletterId)
  }

  const handleNewsletterFilterChange = (nextNewsletterId: string) => {
    setSelectedNewsletterId(nextNewsletterId)
    if (submittedQuery && !isSearching) {
      void runSearch(submittedQuery, nextNewsletterId)
    }
  }

  const handleSelectHit = (hitId: string) => {
    if (hitId !== selectedHit?.id) {
      setLoadRemoteImages(false)
    }
    setSelectedHitId(hitId)
  }

  const handleLoadMore = async () => {
    if (!submittedQuery || isLoadingMore || isSearching || !hasMore) return
    const requestId = ++requestIdRef.current
    setIsLoadingMore(true)
    try {
      const response = await searchEntries(submittedQuery, {
        newsletterId: submittedNewsletterId || undefined,
        limit: PAGE_SIZE,
        offset: results.length,
      })
      if (requestIdRef.current !== requestId) return
      setResults((prev) => {
        const existingIds = new Set(prev.map((item) => item.id))
        const deduped = response.results.filter((item) => !existingIds.has(item.id))
        return [...prev, ...deduped]
      })
      setTotal(response.total)
    } catch (error) {
      if (requestIdRef.current !== requestId) return
      console.error("Failed to load more search results:", error)
      setSearchError(
        error instanceof Error ? error.message : "Failed to load more results."
      )
    } finally {
      if (requestIdRef.current === requestId) {
        setIsLoadingMore(false)
      }
    }
  }

  return (
    <Dialog open={isOpen} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-[920px] max-h-[90vh] flex flex-col overflow-hidden">
        <DialogHeader>
          <DialogTitle>Search Entries</DialogTitle>
          <DialogDescription>
            Full-text search across stored newsletter issues. Remote images remain blocked in previews until you opt in.
          </DialogDescription>
        </DialogHeader>

        <form onSubmit={handleSubmit} className="flex flex-col sm:flex-row gap-2">
          <Input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search subjects and content..."
            aria-label="Search entries"
            maxLength={200}
            className="flex-1"
            autoFocus
          />
          <select
            aria-label="Filter by newsletter"
            value={selectedNewsletterId}
            onChange={(e) => handleNewsletterFilterChange(e.target.value)}
            disabled={isSearching}
            className="h-9 rounded-md border border-input bg-background px-3 py-1 text-sm shadow-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring sm:w-52"
          >
            <option value="">All newsletters</option>
            {newsletters.map((newsletter) => (
              <option key={newsletter.id} value={newsletter.id}>
                {newsletter.name}
              </option>
            ))}
          </select>
          <Button type="submit" disabled={isSearching || !query.trim()}>
            {isSearching ? (
              <Loader2 className="w-4 h-4 mr-2 motion-safe:animate-spin" />
            ) : (
              <Search className="w-4 h-4 mr-2" />
            )}
            {isSearching ? "Searching..." : "Search"}
          </Button>
        </form>

        {hasSearched && !isSearching && !searchError && (
          <div className="flex items-center justify-between text-xs text-muted-foreground">
            <span role="status">
              {total === 0
                ? `No matches found for "${submittedQuery}".`
                : `Showing ${results.length} of ${total} ${total === 1 ? "match" : "matches"} for "${submittedQuery}"`}
            </span>
          </div>
        )}

        {isSearching ? (
          <div className="flex items-center justify-center py-12 text-sm text-muted-foreground gap-2">
            <Loader2 className="w-4 h-4 motion-safe:animate-spin" />
            <span>Searching entries...</span>
          </div>
        ) : searchError ? (
          <div role="alert" className="py-8 text-center text-sm text-destructive">
            {searchError}
          </div>
        ) : !hasSearched ? (
          <div className="py-10 text-center text-sm text-muted-foreground">
            Enter keywords and press Enter to search across your saved newsletter entries.
          </div>
        ) : results.length === 0 ? (
          <div className="py-10 text-center text-sm text-muted-foreground">
            Try different keywords or clear the newsletter filter.
          </div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-[300px_1fr] gap-4 min-h-0 flex-1 overflow-hidden">
            <div className="flex flex-col border border-border rounded-md overflow-y-auto max-h-[240px] md:max-h-[56vh]">
              {results.map((hit) => {
                const isSelected = selectedHit?.id === hit.id
                return (
                  <button
                    key={hit.id}
                    type="button"
                    onClick={() => handleSelectHit(hit.id)}
                    className={`w-full text-left px-3 py-2.5 border-b border-border last:border-b-0 transition-colors ${
                      isSelected
                        ? "bg-accent text-accent-foreground"
                        : "hover:bg-muted/60 text-foreground"
                    }`}
                  >
                    <p className="text-sm font-medium line-clamp-2">
                      {hit.subject || "(No subject)"}
                    </p>
                    <div className="flex flex-wrap items-center gap-1.5 mt-1">
                      <Badge variant="secondary" className="text-[10px] max-w-full truncate">
                        {hit.newsletter_name}
                      </Badge>
                      <span className="text-[11px] text-muted-foreground">
                        {formatDateTime(hit.received_at)}
                      </span>
                    </div>
                    {hit.snippet && (
                      <p className="text-xs text-muted-foreground mt-1.5 line-clamp-3 break-words">
                        {hit.snippet}
                      </p>
                    )}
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

            {selectedHit && (
              <div className="flex flex-col gap-3 min-w-0 min-h-0">
                <div className="space-y-2 border-b border-border pb-3">
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="min-w-0">
                      <h4 className="text-sm font-semibold break-words">
                        {selectedHit.subject || "(No subject)"}
                      </h4>
                      <div className="flex flex-wrap items-center gap-2 mt-1">
                        <Badge variant="secondary" className="text-xs">
                          {selectedHit.newsletter_name}
                        </Badge>
                        <p className="text-xs text-muted-foreground">
                          {formatDateTime(selectedHit.received_at)}
                        </p>
                        {isValidHttpUrl(selectedHit.url) && selectedHit.url && (
                          <a
                            href={selectedHit.url.trim()}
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
                  </div>
                </div>

                <iframe
                  sandbox=""
                  srcDoc={sandboxedSrcDoc}
                  title={`Preview of ${selectedHit.subject || "entry"}`}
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
