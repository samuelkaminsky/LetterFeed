"use client"

import { useState } from "react"
import { Check, CheckSquare, Copy, Pause, Play, Search, Trash2 } from "lucide-react"
import { getTagFeedUrl, type FeedFormat, type Newsletter } from "@/lib/api"
import { isNewsletterStale, normalizeTags } from "@/lib/utils"
import { toAbsoluteUrl, useOrigin } from "@/hooks/useOrigin"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { NewsletterCard } from "./NewsletterCard"
import { toast } from "sonner"

type StatusFilter = "all" | "active" | "paused" | "stale"
type SortOption = "name" | "recent" | "entries"

const STATUS_FILTERS: { value: StatusFilter; label: string }[] = [
  { value: "all", label: "All" },
  { value: "active", label: "Active" },
  { value: "paused", label: "Paused" },
  { value: "stale", label: "Stale" },
]

const FEED_FORMATS: { value: FeedFormat; label: string }[] = [
  { value: "atom", label: "Atom" },
  { value: "rss", label: "RSS" },
  { value: "json", label: "JSON" },
]

interface NewsletterListProps {
  newsletters: Newsletter[]
  onEditNewsletter: (newsletter: Newsletter) => void
  onToggleActive?: (newsletter: Newsletter) => void
  onViewEntries?: (newsletter: Newsletter) => void
  onReprocess?: (newsletter: Newsletter) => void
  onBulkToggleActive?: (newsletters: Newsletter[], active: boolean) => Promise<void> | void
  onBulkDelete?: (newsletters: Newsletter[]) => Promise<void> | void
  reprocessingNewsletterId?: string | null
  isAuthEnabled?: boolean
  masterFeedToken?: string | null
}

function getAllTags(newsletters: Newsletter[]): string[] {
  const seen = new Map<string, string>()
  for (const newsletter of newsletters) {
    for (const tag of normalizeTags(newsletter.tags)) {
      const key = tag.toLowerCase()
      if (!seen.has(key)) {
        seen.set(key, tag)
      }
    }
  }
  return Array.from(seen.values()).sort((a, b) => a.localeCompare(b))
}

function matchesSearch(newsletter: Newsletter, query: string): boolean {
  if (!query) return true
  if (newsletter.name.toLowerCase().includes(query)) return true
  if (newsletter.senders.some((sender) => sender.email.toLowerCase().includes(query))) {
    return true
  }
  if (normalizeTags(newsletter.tags).some((tag) => tag.toLowerCase().includes(query))) {
    return true
  }
  return false
}

function getTimestamp(value?: string | null): number {
  if (!value) return -Infinity
  const parsed = Date.parse(value)
  return Number.isNaN(parsed) ? -Infinity : parsed
}

export function NewsletterList({
  newsletters,
  onEditNewsletter,
  onToggleActive,
  onViewEntries,
  onReprocess,
  onBulkToggleActive,
  onBulkDelete,
  reprocessingNewsletterId,
  isAuthEnabled = true,
  masterFeedToken,
}: NewsletterListProps) {
  const origin = useOrigin()
  const [searchQuery, setSearchQuery] = useState("")
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all")
  const [sortBy, setSortBy] = useState<SortOption>("name")
  const [selectedTag, setSelectedTag] = useState<string | null>(null)
  const [tagFormat, setTagFormat] = useState<FeedFormat>("atom")
  const [copiedTag, setCopiedTag] = useState(false)
  const [isSelectionMode, setIsSelectionMode] = useState(false)
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [isConfirmingBulkDelete, setIsConfirmingBulkDelete] = useState(false)
  const [isBulkActionRunning, setIsBulkActionRunning] = useState(false)

  if (newsletters.length === 0) {
    return <div className="grid gap-4 sm:grid-cols-1 md:grid-cols-2 lg:grid-cols-3" />
  }

  const allTags = getAllTags(newsletters)
  const effectiveSelectedTag =
    selectedTag && allTags.some((tag) => tag.toLowerCase() === selectedTag.toLowerCase())
      ? selectedTag
      : null

  const normalizedQuery = searchQuery.trim().toLowerCase()
  const filteredNewsletters = newsletters
    .filter((newsletter) => {
      if (statusFilter === "active" && !newsletter.is_active) return false
      if (statusFilter === "paused" && newsletter.is_active) return false
      if (statusFilter === "stale" && !isNewsletterStale(newsletter)) return false
      if (effectiveSelectedTag) {
        const lowerSelected = effectiveSelectedTag.toLowerCase()
        const hasTag = normalizeTags(newsletter.tags).some(
          (tag) => tag.toLowerCase() === lowerSelected
        )
        if (!hasTag) return false
      }
      return matchesSearch(newsletter, normalizedQuery)
    })
    .sort((a, b) => {
      if (sortBy === "entries") {
        const diff = b.entries_count - a.entries_count
        return diff !== 0 ? diff : a.name.localeCompare(b.name)
      }
      if (sortBy === "recent") {
        const diff = getTimestamp(b.last_received_at) - getTimestamp(a.last_received_at)
        return diff !== 0 ? diff : a.name.localeCompare(b.name)
      }
      return a.name.localeCompare(b.name)
    })

  const newsletterIdSet = new Set(newsletters.map((item) => item.id))
  const effectiveSelectedIds = selectedIds.filter((id) => newsletterIdSet.has(id))
  const selectedIdSet = new Set(effectiveSelectedIds)
  const selectedNewsletters = newsletters.filter((item) => selectedIdSet.has(item.id))
  const selectedCount = selectedNewsletters.length
  const allVisibleSelected =
    filteredNewsletters.length > 0 &&
    filteredNewsletters.every((item) => selectedIdSet.has(item.id))

  const handleToggleSelectionMode = () => {
    if (isSelectionMode) {
      setIsSelectionMode(false)
      setSelectedIds([])
      setIsConfirmingBulkDelete(false)
    } else {
      setIsSelectionMode(true)
    }
  }

  const handleToggleSelectNewsletter = (newsletter: Newsletter) => {
    setSelectedIds((prev) => {
      const validPrev = prev.filter((id) => newsletterIdSet.has(id))
      return validPrev.includes(newsletter.id)
        ? validPrev.filter((id) => id !== newsletter.id)
        : [...validPrev, newsletter.id]
    })
    setIsConfirmingBulkDelete(false)
  }

  const handleSelectAllVisible = () => {
    const visibleIds = filteredNewsletters.map((item) => item.id)
    setSelectedIds((prev) =>
      Array.from(new Set([...prev.filter((id) => newsletterIdSet.has(id)), ...visibleIds]))
    )
    setIsConfirmingBulkDelete(false)
  }

  const handleClearSelection = () => {
    setSelectedIds([])
    setIsConfirmingBulkDelete(false)
  }

  const handleBulkToggleActive = async (active: boolean) => {
    if (!onBulkToggleActive || selectedNewsletters.length === 0 || isBulkActionRunning) return
    setIsBulkActionRunning(true)
    setIsConfirmingBulkDelete(false)
    try {
      await onBulkToggleActive(selectedNewsletters, active)
      setSelectedIds([])
    } finally {
      setIsBulkActionRunning(false)
    }
  }

  const handleBulkDelete = async () => {
    if (!onBulkDelete || selectedNewsletters.length === 0 || isBulkActionRunning) return
    setIsBulkActionRunning(true)
    try {
      await onBulkDelete(selectedNewsletters)
      setSelectedIds([])
      setIsConfirmingBulkDelete(false)
    } finally {
      setIsBulkActionRunning(false)
    }
  }

  const handleCopyTagFeedUrl = async () => {
    if (!effectiveSelectedTag) return
    const url = toAbsoluteUrl(
      getTagFeedUrl(effectiveSelectedTag, masterFeedToken, tagFormat, isAuthEnabled),
      origin
    )
    try {
      await navigator.clipboard.writeText(url)
      setCopiedTag(true)
      toast.success(`Feed link for tag "${effectiveSelectedTag}" copied!`)
      setTimeout(() => setCopiedTag(false), 2000)
    } catch (err) {
      console.error("Failed to copy tag feed URL:", err)
      toast.error("Failed to copy tag feed link.")
    }
  }

  const handleClearFilters = () => {
    setSearchQuery("")
    setStatusFilter("all")
    setSelectedTag(null)
  }

  return (
    <div className="space-y-4">
      <div className="space-y-3 rounded-lg border border-border bg-card p-3">
        <div className="flex flex-col sm:flex-row gap-2 sm:items-center">
          <div className="relative flex-grow">
            <Search className="w-4 h-4 text-muted-foreground absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none" />
            <Input
              type="search"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search name, sender, or tag..."
              aria-label="Search newsletters"
              className="pl-8 h-9"
            />
          </div>

          <div
            role="group"
            aria-label="Filter by status"
            className="inline-flex rounded-md border border-border overflow-hidden shrink-0 self-start sm:self-auto"
          >
            {STATUS_FILTERS.map(({ value, label }, index) => {
              const isSelected = statusFilter === value
              return (
                <button
                  key={value}
                  type="button"
                  onClick={() => setStatusFilter(value)}
                  aria-pressed={isSelected}
                  className={`px-3 py-1.5 text-xs font-medium transition-colors ${
                    index > 0 ? "border-l border-border" : ""
                  } ${
                    isSelected
                      ? "bg-primary text-primary-foreground"
                      : "bg-background text-muted-foreground hover:bg-muted"
                  }`}
                >
                  {label}
                </button>
              )
            })}
          </div>

          <div className="flex items-center gap-2 shrink-0 self-start sm:self-auto">
            <label htmlFor="newsletter-sort" className="text-xs text-muted-foreground whitespace-nowrap">
              Sort
            </label>
            <select
              id="newsletter-sort"
              value={sortBy}
              onChange={(e) => {
                const value = e.target.value
                if (value === "name" || value === "recent" || value === "entries") {
                  setSortBy(value)
                }
              }}
              aria-label="Sort newsletters"
              className="h-9 rounded-md border border-input bg-background px-2.5 text-xs text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              <option value="name">Name</option>
              <option value="recent">Most Recent</option>
              <option value="entries">Most Entries</option>
            </select>
            <Button
              type="button"
              variant={isSelectionMode ? "default" : "outline"}
              size="sm"
              aria-pressed={isSelectionMode}
              onClick={handleToggleSelectionMode}
              disabled={isBulkActionRunning}
              className="h-9 text-xs shrink-0"
            >
              <CheckSquare className="w-3.5 h-3.5 mr-1.5" />
              Select
            </Button>
          </div>
        </div>

        {isSelectionMode && (
          <div
            role="region"
            aria-label="Bulk actions"
            className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-border/60"
          >
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs font-medium text-foreground" data-testid="bulk-selected-count">
                {selectedCount} selected
              </span>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={handleSelectAllVisible}
                disabled={filteredNewsletters.length === 0 || allVisibleSelected || isBulkActionRunning}
                className="h-7 text-xs"
              >
                Select all visible
              </Button>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={handleClearSelection}
                disabled={selectedCount === 0 || isBulkActionRunning}
                className="h-7 text-xs"
              >
                Clear selection
              </Button>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => void handleBulkToggleActive(false)}
                disabled={selectedCount === 0 || isBulkActionRunning || !onBulkToggleActive}
                className="h-7 text-xs"
              >
                <Pause className="w-3.5 h-3.5 mr-1" />
                Pause
              </Button>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => void handleBulkToggleActive(true)}
                disabled={selectedCount === 0 || isBulkActionRunning || !onBulkToggleActive}
                className="h-7 text-xs"
              >
                <Play className="w-3.5 h-3.5 mr-1" />
                Resume
              </Button>

              {isConfirmingBulkDelete && selectedCount > 0 ? (
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-xs text-destructive font-medium" role="status">
                    Delete {selectedCount} newsletter{selectedCount !== 1 ? "s" : ""}?
                  </span>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={() => setIsConfirmingBulkDelete(false)}
                    disabled={isBulkActionRunning}
                    autoFocus
                    className="h-7 text-xs"
                  >
                    Cancel
                  </Button>
                  <Button
                    type="button"
                    variant="destructive"
                    size="sm"
                    onClick={() => void handleBulkDelete()}
                    disabled={isBulkActionRunning}
                    className="h-7 text-xs"
                  >
                    {isBulkActionRunning ? "Deleting..." : "Confirm Delete"}
                  </Button>
                </div>
              ) : (
                <Button
                  type="button"
                  variant="destructive"
                  size="sm"
                  onClick={() => setIsConfirmingBulkDelete(true)}
                  disabled={selectedCount === 0 || isBulkActionRunning || !onBulkDelete}
                  className="h-7 text-xs"
                >
                  <Trash2 className="w-3.5 h-3.5 mr-1" />
                  Delete
                </Button>
              )}
            </div>
          </div>
        )}

        {allTags.length > 0 && (
          <div className="flex flex-wrap items-center justify-between gap-2 pt-1 border-t border-border/60">
            <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="Filter by tag">
              {allTags.map((tag) => {
                const isSelected =
                  effectiveSelectedTag !== null &&
                  effectiveSelectedTag.toLowerCase() === tag.toLowerCase()
                return (
                  <Button
                    key={tag}
                    type="button"
                    variant={isSelected ? "default" : "outline"}
                    size="sm"
                    aria-pressed={isSelected}
                    onClick={() => setSelectedTag(isSelected ? null : tag)}
                    className="h-7 px-2.5 text-xs"
                  >
                    {tag}
                  </Button>
                )
              })}
            </div>
            {effectiveSelectedTag && (
              <div className="flex items-center gap-1.5 shrink-0">
                <select
                  aria-label="Tag feed format"
                  value={tagFormat}
                  onChange={(e) => {
                    const value = e.target.value
                    if (value === "atom" || value === "rss" || value === "json") {
                      setTagFormat(value)
                    }
                  }}
                  className="h-7 rounded-md border border-input bg-background px-2 text-xs text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                >
                  {FEED_FORMATS.map(({ value, label }) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </select>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={handleCopyTagFeedUrl}
                  className="h-7 text-xs shrink-0"
                >
                  {copiedTag ? (
                    <Check className="w-3.5 h-3.5 text-green-500 mr-1.5" />
                  ) : (
                    <Copy className="w-3.5 h-3.5 mr-1.5" />
                  )}
                  Copy Tag Feed URL
                </Button>
              </div>
            )}
          </div>
        )}
      </div>

      {filteredNewsletters.length === 0 ? (
        <div className="rounded-lg border border-dashed border-border py-10 text-center space-y-3">
          <p className="text-sm text-muted-foreground">
            No newsletters match your current filters.
          </p>
          <Button type="button" variant="outline" size="sm" onClick={handleClearFilters}>
            Clear filters
          </Button>
        </div>
      ) : (
        <div className="grid gap-4 sm:grid-cols-1 md:grid-cols-2 lg:grid-cols-3">
          {filteredNewsletters.map((newsletter) => (
            <NewsletterCard
              key={newsletter.id}
              newsletter={newsletter}
              onEdit={onEditNewsletter}
              onToggleActive={onToggleActive}
              onViewEntries={onViewEntries}
              onReprocess={onReprocess}
              isReprocessing={reprocessingNewsletterId === newsletter.id}
              isAuthEnabled={isAuthEnabled}
              isSelectionMode={isSelectionMode}
              isSelected={selectedIdSet.has(newsletter.id)}
              onToggleSelect={handleToggleSelectNewsletter}
            />
          ))}
        </div>
      )}
    </div>
  )
}
