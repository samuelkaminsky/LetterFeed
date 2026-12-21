import { getFeedUrl, type FeedFormat, type Newsletter } from "@/lib/api"
import { toAbsoluteUrl } from "@/hooks/useOrigin"
import { normalizeTags } from "@/lib/utils"

const escapeXml = (value: string) =>
  value
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&apos;")

const formatNewsletterOutline = (
  newsletter: Newsletter,
  origin: string,
  isAuthEnabled: boolean,
  indent: string,
  format: FeedFormat
): string => {
  const name = escapeXml(newsletter.name)
  const xmlUrl = escapeXml(toAbsoluteUrl(getFeedUrl(newsletter, isAuthEnabled, format), origin))
  return `${indent}<outline type="rss" text="${name}" title="${name}" xmlUrl="${xmlUrl}" />`
}

/**
 * Build an OPML 2.0 subscription list with one outline per newsletter feed.
 * Uses auth-aware feed URLs (newsletter ID when auth is enabled, slug when disabled
 * and set) and groups newsletters into alphabetically sorted tag folders when any
 * newsletter has tags.
 */
export function buildOpml(
  newsletters: Newsletter[],
  origin: string,
  isAuthEnabled: boolean = true,
  format: FeedFormat = "atom"
): string {
  const tagMap = new Map<string, { label: string; items: Newsletter[] }>()
  const untagged: Newsletter[] = []

  for (const newsletter of newsletters) {
    const tags = normalizeTags(newsletter.tags)
    if (tags.length === 0) {
      untagged.push(newsletter)
      continue
    }
    for (const tag of tags) {
      const key = tag.toLowerCase()
      const existing = tagMap.get(key)
      if (existing) {
        existing.items.push(newsletter)
      } else {
        tagMap.set(key, { label: tag, items: [newsletter] })
      }
    }
  }

  let bodyOutlines: string
  if (tagMap.size === 0) {
    bodyOutlines = newsletters
      .map((newsletter) => formatNewsletterOutline(newsletter, origin, isAuthEnabled, "      ", format))
      .join("\n")
  } else {
    const sortedGroups = Array.from(tagMap.values()).sort((a, b) =>
      a.label.localeCompare(b.label)
    )
    const folderOutlines = sortedGroups.map(({ label, items }) => {
      const escapedTag = escapeXml(label)
      const childLines = items
        .map((newsletter) => formatNewsletterOutline(newsletter, origin, isAuthEnabled, "        ", format))
        .join("\n")
      return [
        `      <outline text="${escapedTag}" title="${escapedTag}">`,
        childLines,
        "      </outline>",
      ].join("\n")
    })
    const untaggedOutlines = untagged.map((newsletter) =>
      formatNewsletterOutline(newsletter, origin, isAuthEnabled, "      ", format)
    )
    bodyOutlines = [...folderOutlines, ...untaggedOutlines].join("\n")
  }

  return [
    '<?xml version="1.0" encoding="UTF-8"?>',
    '<opml version="2.0">',
    "  <head>",
    "    <title>LetterFeed Newsletters</title>",
    `    <dateCreated>${new Date().toUTCString()}</dateCreated>`,
    "  </head>",
    "  <body>",
    '    <outline text="LetterFeed" title="LetterFeed">',
    bodyOutlines,
    "    </outline>",
    "  </body>",
    "</opml>",
    "",
  ].join("\n")
}

/** Trigger a browser download of the OPML subscription list. */
export function downloadOpml(
  newsletters: Newsletter[],
  origin: string,
  isAuthEnabled: boolean = true,
  format: FeedFormat = "atom"
): void {
  const blob = new Blob([buildOpml(newsletters, origin, isAuthEnabled, format)], { type: "text/x-opml" })
  const url = URL.createObjectURL(blob)
  const link = document.createElement("a")
  link.href = url
  link.download = "letterfeed.opml"
  document.body.appendChild(link)
  link.click()
  link.remove()
  URL.revokeObjectURL(url)
}
