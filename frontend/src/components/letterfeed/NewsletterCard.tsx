"use client"

import { useState } from "react"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import { Button } from "@/components/ui/button"
import { Badge } from "@/components/ui/badge"
import { Checkbox } from "@/components/ui/checkbox"
import {
  Rss,
  Mail,
  MailX,
  ExternalLink,
  Edit,
  Copy,
  Check,
  Pause,
  Play,
  FileText,
  RefreshCw,
  Loader2,
} from "lucide-react"
import { Newsletter, getFeedUrl, type FeedFormat } from "@/lib/api"
import { formatDateTime, isNewsletterStale, isValidHttpUrl, normalizeTags } from "@/lib/utils"
import { isSafeUnsubscribeUrl } from "./newsletter-dialog/types"
import { toast } from "sonner"
import { toAbsoluteUrl, useOrigin } from "@/hooks/useOrigin"

const FEED_FORMATS: { value: FeedFormat; label: string }[] = [
  { value: "atom", label: "Atom" },
  { value: "rss", label: "RSS" },
  { value: "json", label: "JSON" },
]

interface NewsletterCardProps {
  newsletter: Newsletter
  onEdit: (newsletter: Newsletter) => void
  onToggleActive?: (newsletter: Newsletter) => void
  onViewEntries?: (newsletter: Newsletter) => void
  onReprocess?: (newsletter: Newsletter) => void
  isReprocessing?: boolean
  isAuthEnabled?: boolean
  isSelectionMode?: boolean
  isSelected?: boolean
  onToggleSelect?: (newsletter: Newsletter) => void
}

export function NewsletterCard({
  newsletter,
  onEdit,
  onToggleActive,
  onViewEntries,
  onReprocess,
  isReprocessing = false,
  isAuthEnabled = true,
  isSelectionMode = false,
  isSelected = false,
  onToggleSelect,
}: NewsletterCardProps) {
  const [format, setFormat] = useState<FeedFormat>("atom")
  const feedUrl = getFeedUrl(newsletter, isAuthEnabled, format)
  const absoluteUrl = toAbsoluteUrl(feedUrl, useOrigin())
  const [copied, setCopied] = useState(false)
  const [failedIconUrl, setFailedIconUrl] = useState<string | null>(null)
  const tags = normalizeTags(newsletter.tags)
  const iconUrl = newsletter.icon_url?.trim() || null
  const showIconImage = Boolean(
    iconUrl && isValidHttpUrl(iconUrl) && failedIconUrl !== iconUrl
  )
  const isStale = isNewsletterStale(newsletter)
  const unsubscribeUrl = isSafeUnsubscribeUrl(newsletter.unsubscribe_url)
    ? newsletter.unsubscribe_url.trim()
    : null
  const isMailtoUnsubscribe = Boolean(
    unsubscribeUrl && unsubscribeUrl.toLowerCase().startsWith("mailto:")
  )

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(absoluteUrl)
      setCopied(true)
      toast.success(`Feed link for ${newsletter.name} copied!`)
      setTimeout(() => setCopied(false), 2000)
    } catch (err) {
      console.error("Failed to copy feed URL:", err)
      toast.error("Failed to copy link.")
    }
  }

  return (
    <Card
      className={`hover:shadow-md transition-shadow flex flex-col ${
        isSelectionMode && isSelected ? "ring-2 ring-primary border-primary" : ""
      }`}
    >
      <CardHeader>
        <div className="flex justify-between items-start gap-2">
          <div className="flex items-start gap-2.5 min-w-0">
            {isSelectionMode && (
              <Checkbox
                checked={isSelected}
                onCheckedChange={() => onToggleSelect?.(newsletter)}
                aria-label={`Select ${newsletter.name}`}
                className="mt-1 shrink-0"
              />
            )}
            <div className="min-w-0">
              <CardTitle className="flex flex-wrap items-center gap-2">
                {showIconImage && iconUrl ? (
                  // Arbitrary user-supplied favicon URLs cannot use next/image domain allowlists
                  // eslint-disable-next-line @next/next/no-img-element
                  <img
                    src={iconUrl}
                    alt=""
                    className="w-5 h-5 rounded shrink-0 object-cover"
                    referrerPolicy="no-referrer"
                    onError={() => setFailedIconUrl(iconUrl)}
                  />
                ) : (
                  <Rss className="w-5 h-5 text-orange-500 shrink-0" />
                )}
                <span className="break-words">{newsletter.name}</span>
                {!newsletter.is_active && (
                  <Badge variant="outline" className="text-muted-foreground">
                    Paused
                  </Badge>
                )}
                {isStale && (
                  <Badge
                    variant="outline"
                    className="text-amber-700 dark:text-amber-400 border-amber-500/40"
                    title="No new issues received in over 30 days"
                  >
                    Stale
                  </Badge>
                )}
              </CardTitle>
              <CardDescription>
                {newsletter.entries_count} entr{newsletter.entries_count !== 1 ? "ies" : "y"}
                {newsletter.last_received_at && (
                  <> &middot; Last: {formatDateTime(newsletter.last_received_at)}</>
                )}
              </CardDescription>
            </div>
          </div>
          <div className="flex items-center gap-1 shrink-0">
            {onToggleActive && (
              <Button
                variant="ghost"
                size="icon"
                onClick={() => onToggleActive(newsletter)}
                aria-label={newsletter.is_active ? "Pause Newsletter" : "Resume Newsletter"}
                title={newsletter.is_active ? "Pause Newsletter" : "Resume Newsletter"}
              >
                {newsletter.is_active ? (
                  <Pause className="w-4 h-4" />
                ) : (
                  <Play className="w-4 h-4" />
                )}
              </Button>
            )}
            <Button variant="ghost" size="icon" onClick={() => onEdit(newsletter)} aria-label="Edit Newsletter">
              <Edit className="w-4 h-4" />
            </Button>
          </div>
        </div>
      </CardHeader>
      <CardContent className="space-y-4 flex-grow flex flex-col">
        {tags.length > 0 && (
          <div className="flex flex-wrap gap-1" aria-label="Tags">
            {tags.map((tag) => (
              <Badge key={tag} variant="outline" className="text-[11px]">
                {tag}
              </Badge>
            ))}
          </div>
        )}

        <div>
          <h4 className="text-sm font-medium text-foreground mb-2 flex items-center gap-1">
            <Mail className="w-4 h-4" />
            Email Addresses
          </h4>
          <div className="flex flex-wrap gap-1">
            {newsletter.senders.map((sender) => (
              <Badge key={sender.id} variant="secondary" className="text-xs">
                {sender.email}
              </Badge>
            ))}
          </div>
        </div>

        <div className="space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h4 className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
              RSS Feed URL
            </h4>
            <div
              role="group"
              aria-label="Feed format"
              className="inline-flex rounded-md border border-border overflow-hidden"
            >
              {FEED_FORMATS.map(({ value, label }, index) => {
                const isSelected = format === value
                return (
                  <button
                    key={value}
                    type="button"
                    onClick={() => setFormat(value)}
                    aria-pressed={isSelected}
                    className={`px-2 py-0.5 text-[10px] font-medium transition-colors ${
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
          </div>
          <div className="flex items-center gap-1.5 bg-neutral-50 dark:bg-neutral-800/50 p-1.5 rounded-md border border-neutral-200 dark:border-neutral-800">
            <span className="font-mono text-[10px] text-neutral-600 dark:text-neutral-400 break-all select-all flex-grow px-1 py-0.5 min-w-0">
              {absoluteUrl}
            </span>
            <div className="flex items-center gap-1 shrink-0">
              <Button
                variant="outline"
                size="icon"
                onClick={handleCopy}
                className="h-7 w-7 text-xs flex items-center justify-center hover:bg-neutral-100 dark:hover:bg-neutral-800 transition-colors"
                title="Copy RSS URL"
              >
                {copied ? (
                  <Check className="w-3.5 h-3.5 text-green-500 motion-safe:animate-in motion-safe:zoom-in-75 duration-150" />
                ) : (
                  <Copy className="w-3.5 h-3.5 text-neutral-500" />
                )}
              </Button>
              <a
                href={absoluteUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="h-7 w-7 inline-flex items-center justify-center rounded-md border border-neutral-200 dark:border-neutral-800 text-xs font-medium hover:bg-neutral-100 dark:hover:bg-neutral-800 text-neutral-700 dark:text-neutral-300 transition-colors"
                title="Open feed in browser"
              >
                <ExternalLink className="w-3.5 h-3.5" />
              </a>
            </div>
          </div>
        </div>

        {(onReprocess || onViewEntries || unsubscribeUrl) && (
          <div className="mt-auto pt-1 flex flex-wrap items-center justify-end gap-2">
            {unsubscribeUrl && (
              <a
                href={unsubscribeUrl}
                {...(isMailtoUnsubscribe
                  ? {}
                  : { target: "_blank", rel: "noopener noreferrer" })}
                aria-label={`Unsubscribe from ${newsletter.name}`}
                title="Unsubscribe from this newsletter"
                className="mr-auto inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground transition-colors"
              >
                <MailX className="w-3.5 h-3.5" />
                <span>Unsubscribe</span>
              </a>
            )}
            {onReprocess && (
              <Button
                variant="outline"
                size="sm"
                onClick={() => onReprocess(newsletter)}
                disabled={isReprocessing}
                className="h-8 text-xs"
                title="Re-fetch recent emails from IMAP and rebuild entries with current settings"
              >
                {isReprocessing ? (
                  <Loader2 className="w-3.5 h-3.5 mr-1.5 motion-safe:animate-spin" />
                ) : (
                  <RefreshCw className="w-3.5 h-3.5 mr-1.5" />
                )}
                {isReprocessing ? "Reprocessing..." : "Reprocess"}
              </Button>
            )}
            {onViewEntries && (
              <Button
                variant="outline"
                size="sm"
                onClick={() => onViewEntries(newsletter)}
                className="h-8 text-xs"
              >
                <FileText className="w-3.5 h-3.5 mr-1.5" />
                Entries
              </Button>
            )}
          </div>
        )}
      </CardContent>
    </Card>
  )
}
